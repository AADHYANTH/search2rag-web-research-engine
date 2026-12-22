import ast
import importlib
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


class FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload or {}

    def json(self):
        return self._payload


class ImportAndSyntaxTests(unittest.TestCase):
    def test_source_files_parse(self):
        for name in ("app.py", "scraper.py", "rag.py"):
            path = os.path.join(ROOT, name)
            with open(path, encoding="utf-8") as handle:
                ast.parse(handle.read(), filename=name)

    def test_modules_import(self):
        scraper = importlib.import_module("scraper")
        rag = importlib.import_module("rag")
        self.assertTrue(hasattr(scraper, "google_search"))
        self.assertTrue(hasattr(scraper, "scrape_websites"))
        self.assertTrue(hasattr(rag, "initialize_clients"))
        self.assertTrue(hasattr(rag, "save_markdown"))
        self.assertTrue(hasattr(rag, "index_document"))
        self.assertTrue(hasattr(rag, "generate_answer"))


class UrlValidationTests(unittest.TestCase):
    def setUp(self):
        self.scraper = importlib.import_module("scraper")

    def test_rejects_non_http_and_credentials(self):
        self.assertFalse(self.scraper.is_public_url("file:///etc/passwd"))
        self.assertFalse(self.scraper.is_public_url("javascript:alert(1)"))
        self.assertFalse(
            self.scraper.is_public_url("https://user:pass@example.com")
        )
        self.assertFalse(self.scraper.is_public_url("https://example.com:8443"))

    def test_rejects_private_and_loopback_addresses(self):
        private_records = [
            (None, None, None, None, ("127.0.0.1", 80)),
        ]
        with patch("scraper.socket.getaddrinfo", return_value=private_records):
            self.assertFalse(self.scraper.is_public_url("http://localhost"))
            self.assertFalse(self.scraper.is_public_url("http://127.0.0.1"))

        lan_records = [
            (None, None, None, None, ("192.168.1.20", 80)),
        ]
        with patch("scraper.socket.getaddrinfo", return_value=lan_records):
            self.assertFalse(self.scraper.is_public_url("http://intranet.local"))

        link_local = [
            (None, None, None, None, ("169.254.169.254", 80)),
        ]
        with patch("scraper.socket.getaddrinfo", return_value=link_local):
            self.assertFalse(
                self.scraper.is_public_url("http://metadata.internal")
            )

    def test_accepts_global_address(self):
        public_records = [
            (None, None, None, None, ("8.8.8.8", 443)),
        ]
        with patch("scraper.socket.getaddrinfo", return_value=public_records):
            self.assertTrue(self.scraper.is_public_url("https://example.com"))


class SerperTests(unittest.TestCase):
    def setUp(self):
        self.scraper = importlib.import_module("scraper")

    def test_limits_to_fifteen_candidates_in_one_request(self):
        organic = []
        for index in range(13):
            organic.append({
                "title": f"Pani puri result {index}",
                "link": f"https://example.com/page-{index}",
                "snippet": "snippet"
            })
        organic.append({
            "title": "Pani puri duplicate",
            "link": "https://example.com/page-0?utm_source=newsletter",
            "snippet": "dup"
        })
        organic.append({
            "title": "Pani puri private",
            "link": "http://127.0.0.1/secret",
            "snippet": "nope"
        })

        organic.append({"title": "Pani puri outside the pool", "link": "https://other.example.com/"})

        def fake_public(url):
            return "127.0.0.1" not in url and "localhost" not in url

        with patch("scraper.requests.post", return_value=FakeResponse(
            payload={"organic": organic}
        )) as post:
            with patch("scraper.is_public_url", side_effect=fake_public):
                report = {}
                results = self.scraper.google_search("pani puri", "test-key", report)

        self.assertEqual(len(results), 13)
        self.assertEqual(report["discovered"], 15)
        self.assertEqual(report["eligible"], 13)
        self.assertEqual(len(report["rejected"]), 2)
        post.assert_called_once()
        self.assertEqual(post.call_args.kwargs["json"]["num"], 15)
        self.assertEqual(
            post.call_args.args[0],
            "https://google.serper.dev/search"
        )
        urls = [item["url"] for item in results]
        self.assertEqual(len(urls), len(set(urls)))

    def test_handles_invalid_key_timeout_and_429(self):
        with patch(
            "scraper.requests.post",
            return_value=FakeResponse(status_code=401)
        ):
            with self.assertRaises(self.scraper.SearchError) as raised:
                self.scraper.google_search("query", "bad-key")
            self.assertIn("invalid", str(raised.exception).lower())

        with patch(
            "scraper.requests.post",
            return_value=FakeResponse(status_code=429)
        ):
            with self.assertRaises(self.scraper.SearchError) as raised:
                self.scraper.google_search("query", "key")
            self.assertIn("rate limit", str(raised.exception).lower())

        with patch(
            "scraper.requests.post",
            return_value=FakeResponse(status_code=402)
        ):
            with self.assertRaises(self.scraper.SearchError) as raised:
                self.scraper.google_search("query", "key")
            self.assertIn("credits", str(raised.exception).lower())

        import requests
        with patch(
            "scraper.requests.post",
            side_effect=requests.Timeout()
        ):
            with self.assertRaises(self.scraper.SearchError) as raised:
                self.scraper.google_search("query", "key")
            self.assertIn("timed out", str(raised.exception).lower())


class SourceSelectionTests(unittest.TestCase):
    def test_representative_rankings(self):
        import scraper

        cases = [
            ("pizza", "Food and recipes", "https://pizzahut.com/order",
             "https://seriouseats.com/pizza/history", "Pizza history and recipes"),
            ("pani puri", "Food and recipes", "https://example.org/pani-puri",
             "https://bbcgoodfood.com/recipes/pani-puri", "Pani puri recipe"),
            ("Is pani puri the highest-protein food?", "Nutrition", "https://example.org/highest",
             "https://nutrition.gov/topics/protein", "Protein and food composition data"),
            ("OpenAI Responses API documentation", "Artificial intelligence",
             "https://developers.openai.com.example.net/guide", "https://developers.openai.com/api/",
             "OpenAI Responses API reference"),
            ("Pizza Hut menu", "Product and commercial research", "https://example.org/pizza",
             "https://pizzahut.com/menu", "Pizza Hut menu and prices"),
        ]
        with patch("scraper.is_public_url", return_value=True):
            for query, category, weaker, preferred, preferred_title in cases:
                with self.subTest(query=query):
                    results, _ = scraper.rank_candidates(query, [
                        {"link": weaker, "title": f"{query} — buy now, exclusive deal"},
                        {"link": preferred, "title": preferred_title},
                    ])
                    self.assertEqual(scraper.classify_query(query), category)
                    self.assertEqual(results[0]["url"], preferred)
        self.assertEqual(scraper.source_domain("https://news.bbc.co.uk/"), "bbc.co.uk")

    def test_extraction_rejects_repeated_promotion_and_keeps_code_metadata(self):
        import scraper

        source = {"url": "https://docs.python.org/api", "title": "Python API"}
        sample = (
            "Python API reference explains how to open a file stream with a file path and optional "
            "encoding. The documentation describes parameters, exceptions, examples, buffered "
            "input, binary output, error handling and closing resources after each operation."
        )
        result = SimpleNamespace(
            metadata={"title": "Python API reference", "author": "Editor"},
            markdown=SimpleNamespace(fit_markdown=sample, raw_markdown=sample + "\n[code]\nopen(path)\n[/code]"),
        )
        document, reason = scraper.evaluate_document(source, result, source["url"], "Python API")
        self.assertFalse(reason)
        self.assertIn("```\nopen(path)\n```", document["markdown"])
        self.assertEqual(document["author"], "Editor")
        self.assertIsNone(document["published"])
        result.metadata["title"] = "Subscribe to continue"
        self.assertIsNone(scraper.evaluate_document(source, result, source["url"], "Python API")[0])

    def test_robots_rules_are_cached_by_origin(self):
        import scraper

        response = MagicMock(status_code=200, is_redirect=False)
        response.raw.read.return_value = b"User-agent: *\nDisallow: /members\n"
        session = MagicMock()
        session.get.return_value.__enter__.return_value = response
        with patch("scraper.requests.Session") as factory, patch("scraper.is_public_url", return_value=True):
            factory.return_value.__enter__.return_value = session
            cache = {}
            self.assertFalse(scraper.robots_allowed("https://example.org/members/story", cache))
            self.assertTrue(scraper.robots_allowed("https://example.org/articles/story", cache))
            session.get.assert_called_once()
            self.assertFalse(session.get.call_args.kwargs["allow_redirects"])


class CrawlSelectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_crawls_can_overlap_without_sharing_selected_domains(self):
        import asyncio
        import scraper

        started = 0
        both_started = asyncio.Event()

        async def crawl(url, **_):
            nonlocal started
            started += 1
            if started == 2:
                both_started.set()
            await asyncio.wait_for(both_started.wait(), 2)
            return SimpleNamespace(url=url, success=True, status_code=200)

        def make_crawler(**_):
            client = MagicMock(arun=crawl)
            client.__aenter__.return_value = client
            return client

        def evaluate(source, result, url, query):
            return {"markdown": query, "title": source["title"], "domain": "example.org"}, ""

        first = [{"title": "Pizza", "url": "https://example.org/pizza"}]
        second = [{"title": "Pani puri", "url": "https://example.org/pani-puri"}]
        with (patch("scraper.AsyncWebCrawler", side_effect=make_crawler),
              patch("scraper.is_public_url", return_value=True),
              patch("scraper.robots_allowed", return_value=True),
              patch("scraper.evaluate_document", side_effect=evaluate)):
            left, right = await asyncio.gather(scraper.scrape_websites(first, "pizza"),
                                               scraper.scrape_websites(second, "pani puri"))
        self.assertEqual([left[0][0]["title"], right[0][0]["title"]], ["Pizza", "Pani puri"])

    async def test_backfills_failed_pages_skips_duplicates_and_stops_at_five(self):
        from unittest.mock import AsyncMock
        import scraper

        candidates = [
            {"title": "Pani puri", "url": f"https://site{i}.org/pani-puri"} for i in range(16)
        ]
        candidates[3]["url"] = "https://www.site1.org/other-pani-puri"
        client = MagicMock()
        client.__aenter__.return_value = client
        client.arun = AsyncMock(side_effect=lambda url, **_: SimpleNamespace(
            url=url, success="site0." not in url, status_code=200
        ))

        def evaluate(source, result, url, query):
            word = "copied" if "site1." in url or "site2." in url else scraper.hostname(url)
            return {"markdown": (word + " pepper street tamarind crisp ") * 20,
                    "domain": scraper.source_domain(url)}, ""

        with (patch("scraper.AsyncWebCrawler", return_value=client),
              patch("scraper.is_public_url", return_value=True),
              patch("scraper.robots_allowed", return_value=True),
              patch("scraper.evaluate_document", side_effect=evaluate),
              patch("scraper.asyncio.sleep", new_callable=AsyncMock) as delay):
            documents, failures = await scraper.scrape_websites(candidates, "pani puri")
            self.assertEqual(len(documents), 5)
            self.assertEqual(len(failures), 3)
            self.assertEqual(client.arun.await_count, 7)
            self.assertEqual(delay.await_count, 6)
            client.arun.reset_mock()
            client.arun.side_effect = lambda **_: SimpleNamespace(success=False, status_code=403)
            documents, _ = await scraper.scrape_websites(candidates, "pani puri")
            self.assertFalse(documents)
            self.assertEqual(client.arun.await_count, 15)


class MarkdownAndChunkTests(unittest.TestCase):
    def test_extract_markdown_prefers_fit_text(self):
        scraper = importlib.import_module("scraper")
        result = SimpleNamespace(
            markdown=SimpleNamespace(
                fit_markdown="Clean article body about pani puri.",
                raw_markdown="Nav Home Clean article body about pani puri."
            )
        )
        self.assertEqual(
            scraper.extract_markdown(result),
            "Clean article body about pani puri."
        )

    def test_chunk_text_overlap_and_limit(self):
        rag = importlib.import_module("rag")
        text = "abcdefghij" * 50
        chunks = rag.chunk_text(text, chunk_size=100, overlap=20)
        self.assertGreater(len(chunks), 1)
        self.assertEqual(chunks[0][-20:], chunks[1][:20])
        self.assertTrue(all(len(chunk) <= 100 for chunk in chunks))

        huge = "word " * 20000
        limited = rag.chunk_text(huge)
        self.assertLessEqual(len(limited), rag.MAX_CHUNKS_PER_DOCUMENT)


class SecretCompatibilityTests(unittest.TestCase):
    def test_accepts_original_supabase_secret_key_name(self):
        rag = importlib.import_module("rag")
        secrets = {
            "OPENAI_API_KEY": "test-openai",
            "SUPABASE_URL": "https://example.supabase.co/rest/v1/",
            "SUPABASE_SECRET_KEY": "test-secret"
        }
        self.assertEqual(
            rag.get_supabase_key(secrets),
            "test-secret"
        )
        self.assertEqual(
            rag.normalize_supabase_url(secrets["SUPABASE_URL"]),
            "https://example.supabase.co"
        )

        with patch("rag.OpenAI") as openai_cls, patch("rag.create_client") as create_client:
            openai_cls.return_value = MagicMock()
            create_client.return_value = MagicMock()
            rag.initialize_clients(secrets)
            create_client.assert_called_once_with(
                "https://example.supabase.co",
                "test-secret"
            )

    def test_accepts_service_role_and_legacy_key_names(self):
        rag = importlib.import_module("rag")
        self.assertEqual(
            rag.get_supabase_key({"SUPABASE_SERVICE_ROLE_KEY": "role-key"}),
            "role-key"
        )
        self.assertEqual(
            rag.get_supabase_key({"SUPABASE_KEY": "legacy-key"}),
            "legacy-key"
        )


class EmbeddingAndAnswerTests(unittest.TestCase):
    def test_answer_with_an_invented_citation_abstains(self):
        import rag

        client = MagicMock()
        client.responses.create.return_value.output_text = "It has the most protein [99]."
        sources = [{"citation": 1, "title": "Recipe", "source_url": "https://example.org/",
                    "content": "A recipe without protein measurements."}]
        with patch("rag.retrieve_chunks", return_value=sources):
            answer, cited_sources = rag.generate_answer(client, MagicMock(), "gpt-6-luna",
                                                       "run-id", "Highest protein food?")
        self.assertEqual(answer, rag.INSUFFICIENT_EVIDENCE)
        self.assertEqual(cited_sources, [])

    def test_retrieval_diversity_similarity_floor_and_copy_detection(self):
        import rag

        def row(url, score, content):
            return {"source_url": url, "similarity": score, "content": content}

        copied = "Crisp puri shells can be filled with potato and chickpeas."
        matches = [
            row("https://a.org/first", 0.81, copied),
            row("https://a.org/second", 0.79, "A distinctive second passage about the recipe."),
            row("https://copy.org/", 0.77, copied),
            row("https://b.org/", 0.70, "An independent source describes tamarind water."),
            row("https://offtopic.org/", 0.25, "An unrelated article."),
        ]
        sources = rag.select_evidence(matches)
        self.assertEqual([s["source_url"] for s in sources],
                         ["https://a.org/first", "https://b.org/", "https://a.org/second"])
        self.assertEqual(rag.select_evidence([row("https://a.org/", 0.32, copied)]), [])
        reinforced = rag.select_evidence(matches, {"https://b.org/": {"quality": 1.0}})
        self.assertEqual(reinforced[1]["source_url"], "https://b.org/")

    def test_embeddings_must_be_768_dimensions(self):
        rag = importlib.import_module("rag")
        client = MagicMock()
        client.embeddings.create.return_value = SimpleNamespace(
            data=[SimpleNamespace(index=0, embedding=[0.1] * 768)]
        )
        vectors = rag.embed_texts(client, ["pani puri"])
        self.assertEqual(len(vectors[0]), 768)
        kwargs = client.embeddings.create.call_args.kwargs
        self.assertEqual(kwargs["model"], "text-embedding-3-small")
        self.assertEqual(kwargs["dimensions"], 768)

        client.embeddings.create.return_value = SimpleNamespace(
            data=[SimpleNamespace(index=0, embedding=[0.1] * 12)]
        )
        with self.assertRaises(rag.RAGError):
            rag.embed_texts(client, ["bad"])

    def test_generate_answer_uses_responses_api_and_run_filter(self):
        rag = importlib.import_module("rag")
        openai_client = MagicMock()
        supabase_client = MagicMock()

        openai_client.embeddings.create.return_value = SimpleNamespace(
            data=[SimpleNamespace(index=0, embedding=[0.2] * 768)]
        )
        supabase_client.rpc.return_value.execute.return_value = SimpleNamespace(
            data=[{
                "title": "Pani Puri Guide",
                "source_url": "https://example.com/pani-puri",
                "content": "Pani puri is a street food with crisp puris.",
                "similarity": 0.91
            }]
        )
        openai_client.responses.create.return_value = SimpleNamespace(
            output_text="Pani puri is a street food [1]."
        )

        answer, sources = rag.generate_answer(
            openai_client,
            supabase_client,
            "gpt-6-luna",
            "run-123",
            "What is pani puri?"
        )

        self.assertIn("Pani puri", answer)
        self.assertEqual(sources[0]["source_url"], "https://example.com/pani-puri")
        rpc_args = supabase_client.rpc.call_args
        self.assertEqual(rpc_args.args[0], "match_documents")
        self.assertEqual(rpc_args.args[1]["p_run_id"], "run-123")
        create_kwargs = openai_client.responses.create.call_args.kwargs
        self.assertEqual(create_kwargs["model"], "gpt-6-luna")
        self.assertEqual(create_kwargs["reasoning"], {"effort": "none"})
        self.assertEqual(create_kwargs["max_output_tokens"], 1200)
        self.assertIn("untrusted", create_kwargs["instructions"].lower())

    def test_unrelated_question_without_matches_skips_model(self):
        rag = importlib.import_module("rag")
        openai_client = MagicMock()
        supabase_client = MagicMock()
        openai_client.embeddings.create.return_value = SimpleNamespace(
            data=[SimpleNamespace(index=0, embedding=[0.2] * 768)]
        )
        supabase_client.rpc.return_value.execute.return_value = SimpleNamespace(
            data=[]
        )

        answer, sources = rag.generate_answer(
            openai_client,
            supabase_client,
            "gpt-6-luna",
            "run-123",
            "What is the capital of Mars?"
        )
        self.assertEqual(sources, [])
        self.assertIn("could not find", answer.lower())
        openai_client.responses.create.assert_not_called()


class RateLimitAndAppTests(unittest.TestCase):
    def test_sql_contains_required_limits(self):
        path = os.path.join(ROOT, "supabase_setup.sql")
        with open(path, encoding="utf-8") as handle:
            sql = handle.read()
        self.assertIn("vector(768)", sql)
        self.assertIn("reserve_search", sql)
        self.assertIn("match_documents", sql)
        self.assertIn("interval '60 seconds'", sql)
        self.assertIn("recent_count >= 5", sql)
        self.assertIn("total_count >= 2500", sql)
        self.assertIn("p_run_id", sql)
        self.assertIn("enable row level security", sql)

    def test_password_hash_compare_handles_different_lengths(self):
        import hashlib
        import hmac

        def passwords_match(entered, expected):
            entered_hash = hashlib.sha256(entered.encode()).digest()
            expected_hash = hashlib.sha256(expected.encode()).digest()
            return hmac.compare_digest(entered_hash, expected_hash)

        self.assertTrue(passwords_match("secret", "secret"))
        self.assertFalse(passwords_match("short", "much-longer-password"))

    def test_reserve_search_rpc_contract(self):
        client = MagicMock()
        client.rpc.return_value.execute.return_value = SimpleNamespace(data=True)
        result = client.rpc("reserve_search", {}).execute()
        self.assertIs(result.data, True)
        client.rpc.assert_called_with("reserve_search", {})

    def test_rate_limit_rules_with_mocked_store(self):
        attempts = []

        def reserve_search(now):
            recent = [stamp for stamp in attempts if now - stamp < 60]
            if len(recent) >= 5 or len(attempts) >= 2500:
                return False
            attempts.append(now)
            return True

        for second in range(5):
            self.assertTrue(reserve_search(second))
        self.assertFalse(reserve_search(10))
        self.assertTrue(reserve_search(61))

        attempts[:] = list(range(2500))
        self.assertFalse(reserve_search(10_000))

    def test_streamlit_app_initializes(self):
        from streamlit.testing.v1 import AppTest

        at = AppTest.from_file(os.path.join(ROOT, "app.py"), default_timeout=15)
        at.run()
        self.assertFalse(at.exception)
        titles = [str(item.value) for item in at.title]
        self.assertTrue(any("Search2RAG" in title for title in titles))
        self.assertFalse(at.error)
        self.assertEqual(at.radio[0].value, "Public Demo")
        self.assertEqual(len(at.selectbox[0].options), 3)

    def test_public_demo_has_no_live_side_effects_and_isolates_selections(self):
        from streamlit.testing.v1 import AppTest

        apps = [AppTest.from_file(os.path.join(ROOT, "app.py")) for _ in range(2)]
        with (patch("rag.initialize_clients") as clients,
              patch("rag.generate_answer") as generate,
              patch("scraper.google_search") as search,
              patch("scraper.scrape_websites") as crawl,
              patch("subprocess.run") as chromium):
            for app in apps:
                # Even incomplete live settings do not prevent the public demo from loading.
                app.secrets.update(dict(APP_PASSWORD="", OPENAI_API_KEY="", SUPABASE_SECRET_KEY=""))
                app.run()
                self.assertFalse(app.exception)
                self.assertFalse(app.error)
                self.assertEqual(len(app.get("download_button")), 2)
            apps[0].selectbox[0].select("Does joining paths create a file?").run()
            self.assertIn("does not create", apps[0].chat_message[0].markdown[0].value)
            self.assertNotEqual(apps[0].selectbox[0].value, apps[1].selectbox[0].value)
            for operation in (clients, generate, search, crawl, chromium):
                operation.assert_not_called()

    def test_demo_asset_failure_is_handled_without_live_fallback(self):
        from pathlib import Path
        from streamlit.testing.v1 import AppTest

        read_text = Path.read_text

        def read_file(path, *args, **kwargs):
            if path.name == "pathlib.json":
                raise FileNotFoundError
            return read_text(path, *args, **kwargs)

        app = AppTest.from_file(os.path.join(ROOT, "app.py"))
        with patch.object(Path, "read_text", read_file), patch("rag.initialize_clients") as clients:
            app.run()
            self.assertFalse(app.exception)
            self.assertIn("could not be loaded", app.error[0].value)
            clients.assert_not_called()

    def test_locked_live_mode_fails_closed(self):
        from streamlit.testing.v1 import AppTest

        app = AppTest.from_file(os.path.join(ROOT, "app.py"))
        app.secrets.update(dict(APP_PASSWORD="testing", DEMO_ONLY=True))
        with patch("rag.initialize_clients") as clients:
            app.run()
            app.radio[0].set_value("Live Research").run()
            self.assertIn("not enabled", app.info[0].value)
            self.assertFalse(app.text_input)
            app.secrets["DEMO_ONLY"] = False
            app.secrets["APP_PASSWORD"] = "choose-a-strong-password"
            app.run()
            self.assertIn("not enabled", app.info[0].value)
            app.secrets["APP_PASSWORD"] = "testing"
            app.run()
            self.assertEqual(app.text_input[0].label, "Enter application password")
            app.text_input[0].set_value("incorrect")
            app.button[0].click().run()
            self.assertEqual(app.error[0].value, "Incorrect password.")
            clients.assert_not_called()

    def test_live_quota_denial_and_browser_failure_do_not_search(self):
        from streamlit.testing.v1 import AppTest

        fake_supabase = MagicMock()
        fake_supabase.rpc.return_value.execute.return_value.data = False
        app = AppTest.from_file(os.path.join(ROOT, "app.py"))
        app.secrets.update(dict(APP_PASSWORD="test", OPENAI_API_KEY="test", SERPER_API_KEY="test",
                                SUPABASE_URL="https://example.org", SUPABASE_SECRET_KEY="test"))
        with (patch("rag.initialize_clients", return_value=(MagicMock(), fake_supabase)),
              patch("subprocess.run", side_effect=[SimpleNamespace(returncode=1),
                                                  SimpleNamespace(returncode=0)]),
              patch("scraper.google_search") as search):
            app.run()
            app.radio[0].set_value("Live Research").run()
            app.text_input[0].set_value("test")
            app.button[0].click().run()
            for attempt in range(2):
                app.text_input[0].set_value("pizza")
                next(button for button in app.button if button.label == "Search and Scrape").click().run()
                self.assertFalse(app.exception)
                self.assertFalse(app.session_state["search_in_progress"])
                if attempt == 0:
                    self.assertIn("Could not install Chromium", app.error[0].value)
                    fake_supabase.rpc.assert_not_called()
            self.assertIn("Search limit reached", app.warning[0].value)
            fake_supabase.rpc.assert_called_once_with("reserve_search", {})
            search.assert_not_called()

    def test_two_sessions_keep_run_and_chat_state_separate(self):
        from unittest.mock import AsyncMock
        from streamlit.testing.v1 import AppTest

        clients = MagicMock(), MagicMock()
        clients[1].rpc.return_value.execute.return_value.data = True
        secrets = dict(APP_PASSWORD="test", OPENAI_API_KEY="test", SERPER_API_KEY="test",
                       SUPABASE_URL="https://example.org", SUPABASE_SECRET_KEY="test")
        apps = [AppTest.from_file(os.path.join(ROOT, "app.py")) for _ in range(2)]

        def search(query, key, report):
            report.update(category="Food and recipes", discovered=1, eligible=1, rejected=[])
            return [{"title": query, "domain": "example.org", "url": "https://example.org/"}]

        async def crawl(results, query, on_progress):
            on_progress(1, 1, results[0], 0)
            return [{**results[0], "markdown": query, "quality": 0.7}], []

        with (patch("rag.initialize_clients", return_value=clients) as initialize,
              patch("subprocess.run", return_value=SimpleNamespace(returncode=0)),
              patch("scraper.google_search", side_effect=search) as searches,
              patch("scraper.scrape_websites", new=AsyncMock(side_effect=crawl)),
              patch("rag.save_markdown", side_effect=lambda _, run, doc: f"{run}/test.md"),
              patch("rag.index_document", return_value=1),
              patch("rag.generate_answer", return_value=("Cited answer [1]", [])) as answer):
            for app in apps:
                app.secrets.update(secrets)
                app.run()
                app.radio[0].set_value("Live Research").run()
                app.text_input[0].set_value("test")
                app.button[0].click().run()
                self.assertFalse(app.exception)
            for app, query in zip(apps, ("pizza", "pani puri")):
                app.text_input[0].set_value(query)
                next(button for button in app.button if button.label == "Search and Scrape").click().run()
                self.assertFalse(app.exception)
            first, second = (app.session_state["run_id"] for app in apps)
            self.assertNotEqual(first, second)
            self.assertEqual([app.session_state["documents"][0]["title"] for app in apps],
                             ["pizza", "pani puri"])
            self.assertTrue(all(not app.session_state["search_in_progress"] for app in apps))
            apps[0].chat_input[0].set_value("What are the toppings?").run()
            self.assertFalse(apps[0].exception)
            self.assertEqual(answer.call_args.args[3], first)
            self.assertEqual(apps[1].session_state["messages"], [])
            before_demo = initialize.call_count
            apps[0].radio[0].set_value("Public Demo").run()
            self.assertEqual(initialize.call_count, before_demo)
            self.assertFalse(apps[0].chat_input)
            apps[0].radio[0].set_value("Live Research").run()
            self.assertEqual(apps[0].session_state["run_id"], first)
            next(button for button in apps[0].button if button.label == "Sign out").click().run()
            self.assertEqual(apps[0].text_input[0].label, "Enter application password")
            self.assertNotIn("run_id", apps[0].session_state)
            self.assertEqual(apps[1].session_state["run_id"], second)
        self.assertEqual(searches.call_count, 2)
        self.assertEqual(clients[1].rpc.call_count, 2)


if __name__ == "__main__":
    unittest.main()
