import asyncio
import ipaddress
import re
import socket
from collections import Counter
from datetime import date
from urllib.parse import parse_qsl, unquote, urljoin, urlsplit, urlunsplit

import requests
import tldextract
from crawl4ai import (
    AsyncWebCrawler,
    BrowserConfig,
    CrawlerRunConfig,
    CacheMode
)
from crawl4ai.content_filter_strategy_lxml import PruningContentFilterLXML
from crawl4ai.markdown_generation_strategy import DefaultMarkdownGenerator
from crawl4ai.utils import RobotFileParser


MAX_CANDIDATES = 15
MAX_DOCUMENTS = 5
MAX_MARKDOWN = 100_000
SERPER_ENDPOINT = "https://google.serper.dev/search"
DOMAIN_EXTRACT = tldextract.TLDExtract(suffix_list_urls=(), cache_dir=None)
USER_AGENT = "Search2RAG/1.0"

PREFERRED_DOMAINS = {
    "General knowledge": ("wikipedia.org", "britannica.com"),
    "Food and recipes": ("seriouseats.com", "bbcgoodfood.com", "allrecipes.com"),
    "Nutrition": ("usda.gov", "nutrition.gov", "fssai.gov.in"),
    "Health and medicine": ("who.int", "nih.gov", "medlineplus.gov"),
    "Science and research": ("pubmed.ncbi.nlm.nih.gov", "arxiv.org", "nature.com"),
    "Programming and technology": ("developer.mozilla.org", "docs.python.org", "docs.microsoft.com",
                                   "learn.microsoft.com", "postgresql.org"),
    "Artificial intelligence": ("developers.openai.com", "platform.openai.com",
                                "docs.anthropic.com", "huggingface.co"),
    "Education": ("khanacademy.org", "openstax.org", "ocw.mit.edu"),
    "Government and public information": ("usa.gov", "gov.uk", "india.gov.in"),
    "Product and commercial research": (),
}
# First matching topic wins. Nutrition precedes food; AI precedes generic API terms.
TOPIC_PATTERNS = (
    ("Nutrition", r"protein|nutrition\w*|calories|nutrients?|food composition|macronutrients?"),
    ("Health and medicine", r"symptoms?|diagnos\w*|treatments?|medical|medicine|diseases?|vaccines?|health"),
    ("Artificial intelligence", r"openai|anthropic|llms?|large language models?|artificial intelligence|gpt|hugging\s?face|ai"),
    ("Product and commercial research", r"menu|pricing|prices?|buy|compare products|product reviews?|specifications?|delivery"),
    ("Programming and technology", r"api|python|javascript|programming|developer|documentation|software|coding|linux"),
    ("Science and research", r"research|science|scientific|studies|peer.reviewed|physics|chemistry|biology"),
    ("Education", r"education|curriculum|learn|lessons?|courses?|scholarships?"),
    ("Government and public information", r"government|public records|regulations?|permits?|legislation|official statistics"),
    ("Food and recipes", r"recipes?|ingredients|cook\w*|pizza|pani puri|golgappa|street food"),
)
EXCLUDED_DOMAINS = ("facebook.com", "instagram.com", "tiktok.com", "pinterest.com")
UTILITY_PATH = re.compile(
    r"(?:^|/)(?:cart|checkout|login|log-in|signin|sign-in|signup|sign-up|register|search|"
    r"coupons?|promo-codes?|account|wp-login\.php)(?:/|$)", re.I
)
ORDER_PATH = re.compile(r"(?:^|/)(?:order|delivery|deals|menu)(?:/|$)", re.I)
PROMOTION = re.compile(r"\b(?:buy now|limited.time offer|affiliate links?|promo code|"
                       r"exclusive deal|sponsored content|add to cart|order now)\b", re.I)
EXAGGERATION = re.compile(r"\b(?:highest[- ]protein|miracle cure|guaranteed results|"
                          r"scientifically proven|number one)\b", re.I)
EVIDENCE = re.compile(r"\b(?:references|bibliography|methodology|data sources?|nutrition facts|"
                      r"fooddata central|api reference|parameters|doi)\b", re.I)
STOPWORDS = set("a an and are as at be by can do does for food from how i in is it of on or "
                "s that the this to was what when where which who why with would highest best "
                "official documentation docs about".split())
TRACKING = {"fbclid", "gclid", "dclid", "msclkid", "mc_cid", "mc_eid", "igshid"}


class SearchError(Exception):
    """Raised when Google Search via Serper cannot be completed."""


def normalize_url(url):
    if not isinstance(url, str):
        return ""
    url = url.strip()
    if "\\" in url or any(ord(char) <= 32 or ord(char) == 127 for char in url):
        return ""
    try:
        parsed = urlsplit(url)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname
                or parsed.username is not None or parsed.password is not None):
            return ""
        default_port = 443 if parsed.scheme == "https" else 80
        if parsed.port not in (None, default_port):
            return ""
        host = parsed.hostname.rstrip(".").encode("idna").decode("ascii").lower()
        if not host or "%" in host:
            return ""
        netloc = f"[{host}]" if ":" in host else host
        # Preserve non-tracking values and their encoding/order.
        query = "&".join(part for part in parsed.query.split("&") if part and
                         not (part.split("=", 1)[0].lower().startswith("utm_")
                              or part.split("=", 1)[0].lower() in TRACKING))
        return urlunsplit((parsed.scheme, netloc, parsed.path or "/", query, ""))
    except (ValueError, UnicodeError):
        return ""


def hostname(url):
    return urlsplit(normalize_url(url)).hostname or ""


def source_domain(url):
    host = hostname(url)
    return DOMAIN_EXTRACT(host).top_domain_under_public_suffix or host


def matches_domain(host, domain):
    return host == domain or host.endswith("." + domain)


def is_public_url(url):
    try:
        parsed = urlsplit(normalize_url(url))
        if not parsed.hostname:
            return False

        host = parsed.hostname
        if host in {"localhost", "localhost.localdomain"} or host.endswith((".localhost", ".local")):
            return False

        addresses = socket.getaddrinfo(
            parsed.hostname,
            parsed.port or (
                443 if parsed.scheme == "https"
                else 80
            )
        )

        return bool(addresses) and all(
            _public_address(address[4][0])
            for address in addresses
        )

    except (ValueError, OSError):
        return False


def _public_address(value):
    address = ipaddress.ip_address(value)
    address = getattr(address, "ipv4_mapped", None) or address
    return address.is_global and not (address.is_multicast or address.is_reserved
                                      or getattr(address, "is_site_local", False))


def terms(text):
    return {word for word in re.findall(r"[^\W_]+", text.casefold())
            if len(word) > 1 and word not in STOPWORDS}


def classify_query(query):
    for topic, pattern in TOPIC_PATTERNS:
        if re.search(rf"\b(?:{pattern})\b", query, re.I):
            return topic
    return "General knowledge"


def freshness_signal(value, query):
    if not isinstance(value, str) or not re.search(r"\b(latest|current|recent|today|newest)\b", query, re.I):
        return None
    try:
        age = (date.today() - date.fromisoformat(value[:10])).days
    except ValueError:
        return None
    return max(0, 1 - age / 730) if age >= 0 else None


def score_source(query, category, url, title, text, published=None, extracted=False):
    host = hostname(url)
    preferred = any(matches_domain(host, domain) for domain in PREFERRED_DOMAINS[category])
    query_terms = terms(query)
    title_match = len(query_terms & terms(title)) / max(1, len(query_terms))
    body_match = len(query_terms & terms(text)) / max(1, len(query_terms))
    relevance = 0.4 * title_match + 0.6 * body_match if extracted else max(title_match, body_match)
    promotional = len(PROMOTION.findall(text + " " + title))
    ordering = bool(ORDER_PATH.search(urlsplit(url).path))
    commercial = category == "Product and commercial research"
    exaggerated = bool(EXAGGERATION.search(title + " " + text)) and not EVIDENCE.search(text)
    words = re.findall(r"\w+", text.casefold())
    counts = Counter(words)
    stuffing = bool(len(words) >= 20 and query_terms
                    and max(counts[term] for term in query_terms) / len(words) > 0.19)
    quality = None if not words else 0.35 + (0.25 if EVIDENCE.search(text) else 0)
    if quality is not None:
        if extracted and len(counts) >= 60:
            quality += 0.25
        if exaggerated or stuffing:
            quality *= 0.35
    neutrality = max(0, 1 - 0.25 * promotional - (0.65 if ordering and not commercial else 0))
    signals = {
        "authority": (0.35, 1.0 if preferred else None),
        "relevance": (0.30, relevance),
        "quality": (0.20, quality),
        "neutrality": (0.10, neutrality),
        "freshness": (0.05, freshness_signal(published, query)),
    }
    # Missing signals earn no bonus; they are not represented as measured zeroes.
    score = sum(weight * signal for weight, signal in signals.values() if signal is not None)
    reasons = ["Preferred domain for this topic" if preferred else "Query match"]
    if EVIDENCE.search(text):
        reasons.append("reference or data cues")
    if promotional or ordering:
        reasons.append("commercial material" if commercial else "promotional signals")
    if exaggerated or stuffing:
        reasons.append("claim or repetition needs verification")
    return score, "; ".join(reasons), relevance


def exclusion_reason(url):
    if not url:
        return "Invalid URL"
    if any(matches_domain(hostname(url), domain) for domain in EXCLUDED_DOMAINS):
        return "Excluded social platform"
    if UTILITY_PATH.search(unquote(urlsplit(url).path)):
        return "Login, shopping cart, search, or coupon page"
    return ""


def url_identity(url):
    parsed = urlsplit(url)
    return ((parsed.hostname or "").removeprefix("www."), parsed.path.rstrip("/"),
            tuple(sorted(parse_qsl(parsed.query, keep_blank_values=True))))


def rank_candidates(query, organic):
    category = classify_query(query)
    candidates, rejected, seen = [], [], set()
    for position, item in enumerate(organic[:MAX_CANDIDATES], 1):
        item = item if isinstance(item, dict) else {}
        url = normalize_url(item.get("link"))
        title = str(item.get("title") or url or f"Result {position}")[:300]
        snippet = str(item.get("snippet") or "")[:2000]
        reason = exclusion_reason(url)
        if not reason and url_identity(url) in seen:
            reason = "Duplicate URL"
        if not reason and not is_public_url(url):
            reason = "Not a resolvable public URL"
        score, selection, relevance = score_source(
            query, category, url, title, snippet, published=item.get("date")
        )
        if not reason and not relevance and terms(query):
            reason = "No query terms in title or snippet"
        if reason:
            rejected.append({"title": title, "reason": reason})
            continue
        seen.add(url_identity(url))
        candidates.append({"title": title, "url": url, "snippet": snippet,
                           "domain": source_domain(url), "position": position,
                           "score": score, "selection_reason": selection,
                           "category": category})
    candidates.sort(key=lambda item: (-item["score"], item["position"]))
    return candidates, rejected


def _serper_error(status_code):
    if status_code in (401, 403):
        return "The Serper API key is invalid."
    if status_code == 402:
        return "Serper credits are exhausted."
    if status_code == 429:
        return "Serper rate limit reached. Wait and try again."
    return "Google search failed."


def google_search(query, api_key, report=None):
    cleaned_query = (query or "").strip()
    if not cleaned_query:
        raise SearchError("Enter a search query.")

    if not api_key:
        raise SearchError("The Serper API key is missing.")

    try:
        response = requests.post(
            SERPER_ENDPOINT,
            headers={
                "X-API-KEY": api_key,
                "Content-Type": "application/json"
            },
            json={
                "q": cleaned_query,
                "num": MAX_CANDIDATES
            },
            timeout=20,
            allow_redirects=False
        )
    except requests.Timeout as error:
        raise SearchError("Google search timed out. Try again.") from error
    except requests.RequestException as error:
        raise SearchError("Could not reach the search service.") from error

    if response.status_code != 200:
        raise SearchError(_serper_error(response.status_code))

    try:
        data = response.json()
    except ValueError as error:
        raise SearchError("Google search returned an invalid response.") from error

    organic = data.get("organic", []) if isinstance(data, dict) else None
    if not isinstance(organic, list):
        raise SearchError("Google search returned an invalid response.")
    results, rejected = rank_candidates(cleaned_query, organic)
    if report is not None:
        report.update(category=classify_query(cleaned_query),
                      discovered=min(len(organic), MAX_CANDIDATES),
                      eligible=len(results), rejected=rejected)
    return results


def extract_markdown(result):
    markdown = getattr(result, "markdown", None)
    if markdown is None:
        return ""

    fit_markdown = getattr(markdown, "fit_markdown", None)
    raw_markdown = getattr(markdown, "raw_markdown", None)
    text = fit_markdown or raw_markdown or str(markdown)
    return (text or "").strip()


def content_shingles(text):
    words = re.findall(r"\w+", text.casefold())
    return set(zip(words, words[1:], words[2:], words[3:], words[4:]))


def near_duplicate(left, right):
    return bool(left and right and len(left & right) / len(left | right) >= 0.72)


def robots_allowed(url, cache):
    parsed = urlsplit(url)
    origin = (parsed.scheme, parsed.netloc)
    if origin not in cache:
        target = urlunsplit((*origin, "/robots.txt", "", ""))
        with requests.Session() as session:
            session.trust_env = False
            for _ in range(4):
                if not is_public_url(target):
                    return False
                with session.get(target, headers={"User-Agent": USER_AGENT},
                                 timeout=(3, 5), allow_redirects=False, stream=True) as response:
                    if response.is_redirect:
                        target = normalize_url(urljoin(target, response.headers["Location"]))
                        continue
                    if response.status_code in (404, 410):
                        cache[origin] = None
                    elif response.status_code == 200:
                        parser = RobotFileParser()
                        data = response.raw.read(512_000, decode_content=True)
                        parser.parse(data.decode("utf-8-sig", "replace").splitlines())
                        cache[origin] = parser
                    else:
                        return False
                    break
            else:
                return False
    rules = cache[origin]
    return rules is None or rules.can_fetch(USER_AGENT, url)


BLOCKED_PAGE = re.compile(
    r"access denied|verify (?:that )?you are human|just a moment|captcha|"
    r"subscribe to (?:continue|read)|sign in to (?:continue|read)|"
    r"enable javascript to continue|articles? for subscribers", re.I
)
MARKED_CODE = re.compile(r"(?ms)^[ \t]*\[code\][ \t]*\n(.*?)^[ \t]*\[/code\][ \t]*$")


def fence_code_blocks(markdown):
    def replace(match):
        body = match[1].rstrip("\n")
        fence = "`" * max(3, 1 + max(map(len, re.findall(r"`+", body)), default=0))
        return f"{fence}\n{body}\n{fence}"

    return MARKED_CODE.sub(replace, markdown)


def evaluate_document(source, result, final_url, query):
    metadata = getattr(result, "metadata", None) or {}
    title = str(metadata.get("title") or source["title"]).strip()[:300]
    markdown = extract_markdown(result)
    raw = getattr(getattr(result, "markdown", None), "raw_markdown", "") or ""
    # Pruning can discard code or strip short but useful introductory sections.
    if raw and (len(terms(markdown)) < 22
                or raw.count("```") + raw.count("[code]") >
                markdown.count("```") + markdown.count("[code]")):
        markdown = raw.strip()
    if BLOCKED_PAGE.search(title) or (len(markdown) < 4000 and BLOCKED_PAGE.search(markdown)):
        return None, "Access or subscription interstitial"
    markdown = fence_code_blocks(markdown)
    truncated = len(markdown) > MAX_MARKDOWN
    markdown = markdown[:MAX_MARKDOWN]
    body_terms = terms(markdown)
    if len(body_terms) < 22:
        return None, "Too little usable content"
    query_terms = terms(query)
    # Require the main subject in the body, not merely a keyword in the result title.
    qualifiers = {"protein", "nutrition", "menu", "recipes", "recipe", "history",
                  "api", "responses", "latest", "current", "recent", "today", "newest"}
    subject = query_terms - qualifiers or query_terms
    if subject and len(subject & body_terms) / len(subject) < 0.5:
        return None, "Extracted text does not cover the query subject"
    author = metadata.get("author") or metadata.get("article:author")
    published = metadata.get("article:published_time") or metadata.get("published_time")
    category = source.get("category") or classify_query(query)
    score, reason, relevance = score_source(
        query, category, final_url, title, markdown, published, extracted=True
    )
    if query_terms and relevance < 0.32:
        return None, "Extracted content has weak query relevance"
    if (category != "Product and commercial research"
            and ORDER_PATH.search(urlsplit(final_url).path)
            and PROMOTION.search(markdown)):
        return None, "Ordering or promotion rather than informational content"
    return {
        "title": title, "url": source["url"], "final_url": final_url,
        "domain": source_domain(final_url), "markdown": markdown, "truncated": truncated,
        "quality": score, "selection_reason": reason, "scraping_status": "Scraped",
        "author": author[:200] if isinstance(author, str) else None,
        "published": published[:100] if isinstance(published, str) else None,
    }, ""


async def scrape_websites(results, query="", on_progress=None):
    documents = []
    failures = []
    selected_domains, selected_urls, fingerprints = set(), set(), []
    robots_cache = {}
    page_attempts = 0
    candidates = results[:MAX_CANDIDATES]
    if not candidates:
        return documents, failures

    browser_config = BrowserConfig(
        headless=True,
        text_mode=True,
        java_script_enabled=False,
        user_agent=USER_AGENT,
        verbose=False
    )

    crawler_config = CrawlerRunConfig(
        cache_mode=CacheMode.BYPASS,
        check_robots_txt=False,  # Checked explicitly for every destination before arun.
        word_count_threshold=10,
        excluded_tags=[
            "nav",
            "footer",
            "header",
            "aside",
            "script",
            "style",
            "noscript",
            "form"
        ],
        excluded_selector=("[role=navigation], #cookie-banner, .cookie-banner, "
                           ".cookie-consent, .advertisement, .ad-container"),
        markdown_generator=DefaultMarkdownGenerator(
            content_filter=PruningContentFilterLXML(threshold=0.48),
            options={"mark_code": True, "ignore_images": True}
        ),
        page_timeout=25000,
        wait_until="domcontentloaded",
        process_iframes=False,
        verbose=False
    )

    redirect = None

    async def guard_context(page, context, **kwargs):
        async def guard(route):
            nonlocal redirect
            if (route.request.resource_type != "document"
                    or not route.request.is_navigation_request()
                    or route.request.frame != page.main_frame):
                await route.abort()
                return
            if not await asyncio.to_thread(is_public_url, route.request.url):
                await route.abort()
                return
            try:
                # Do not let the browser follow unvalidated HTTP redirects.
                response = await route.fetch(max_redirects=0, timeout=18000)
                location = response.headers.get("location")
                if 300 <= response.status < 400:
                    if location:
                        redirect = normalize_url(urljoin(route.request.url, location))
                    await route.fulfill(status=403, body="")
                else:
                    await route.fulfill(response=response)
            except Exception:
                await route.abort()

        await page.route("**/*", guard)
        return page

    async with AsyncWebCrawler(
        config=browser_config
    ) as crawler:

        crawler.crawler_strategy.set_hook(
            "on_page_context_created",
            guard_context
        )

        for i, source in enumerate(candidates, 1):
            if page_attempts >= MAX_CANDIDATES:
                break
            if on_progress:
                on_progress(i, len(candidates), source, len(documents))
            reason = ""
            original_domain = source_domain(source["url"])
            if original_domain in selected_domains:
                failures.append({"title": source["title"], "reason": "Domain already represented"})
                continue
            try:
                target = source["url"]
                async with asyncio.timeout(35):
                    for hop in range(4):
                        if page_attempts >= MAX_CANDIDATES:
                            reason = "Page-attempt budget reached"
                            break
                        if hop:
                            await asyncio.sleep(0.5)
                        if (exclusion_reason(target)
                                or not await asyncio.to_thread(is_public_url, target)):
                            reason = "Blocked URL or redirect"
                            break
                        if url_identity(target) in selected_urls:
                            reason = "Redirect duplicates a selected page"
                            break
                        try:
                            allowed = await asyncio.to_thread(robots_allowed, target, robots_cache)
                        except requests.RequestException:
                            allowed = False
                        if not allowed:
                            reason = "Robots rules disallow crawling or could not be verified"
                            break
                        redirect = None
                        page_attempts += 1
                        result = await crawler.arun(url=target, config=crawler_config)
                        if redirect is not None:
                            target = redirect
                            continue
                        status = getattr(result, "status_code", None)
                        if not result.success or (status and status >= 400):
                            reason = "Robots restriction, site block, or request failure"
                            break
                        final_url = normalize_url(getattr(result, "redirected_url", None) or result.url)
                        if (exclusion_reason(final_url)
                                or not await asyncio.to_thread(is_public_url, final_url)):
                            reason = "Blocked final URL"
                            break
                        if source_domain(final_url) in selected_domains or url_identity(final_url) in selected_urls:
                            reason = "Redirect leads to a domain already represented"
                            break
                        document, reason = evaluate_document(source, result, final_url, query)
                        if document:
                            fingerprint = content_shingles(document["markdown"])
                            if any(near_duplicate(fingerprint, prior) for prior in fingerprints):
                                reason = "Near-duplicate of a selected document"
                            else:
                                documents.append(document)
                                fingerprints.append(fingerprint)
                                selected_urls.update((url_identity(source["url"]), url_identity(final_url)))
                                selected_domains.update((original_domain, document["domain"]))
                        break
                    else:
                        reason = "Too many redirects"
            except TimeoutError:
                reason = "Crawl timed out"
            except Exception:
                reason = "Unable to extract the page"
            if reason:
                failures.append({"title": source["title"], "reason": reason})
            if len(documents) >= MAX_DOCUMENTS:
                break
            if i < len(candidates):
                await asyncio.sleep(0.5)

    return documents, failures
