# Search2RAG

Search2RAG is a Streamlit app that searches Google through Serper, selects and scrapes relevant public pages with Crawl4AI, stores Markdown and embeddings in Supabase, and answers questions with OpenAI.

The Python code lives in three files:

- `app.py` — Streamlit interface, password gate, and workflow
- `scraper.py` — Serper search, URL safety checks, and Crawl4AI scraping
- `rag.py` — Markdown storage, chunking, embeddings, retrieval, and answers

## Requirements

- Python 3.11
- A Serper API key
- An OpenAI API key with access to `gpt-6-luna` and `text-embedding-3-small`
- A Supabase project with pgvector

## Local setup on macOS

```bash
cd /Users/aadhyanthrao/Projects/search2rag
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m playwright install chromium
```

Copy the example secrets file and fill in real values:

```bash
cp .streamlit/secrets.toml.example .streamlit/secrets.toml
```

Never commit `.streamlit/secrets.toml`.

In the Supabase SQL editor, run the contents of `supabase_setup.sql`. Then create a private Storage bucket named `markdown` if the SQL insert did not already create it.

Start the app:

```bash
streamlit run app.py
```

Open [http://localhost:8501](http://localhost:8501).

## Secrets

| Name | Purpose |
| --- | --- |
| `APP_PASSWORD` | Password required to open the app |
| `SERPER_API_KEY` | Google search through Serper |
| `OPENAI_API_KEY` | Embeddings and answers |
| `OPENAI_MODEL` | Optional. Defaults to `gpt-6-luna` |
| `SUPABASE_URL` | Supabase project URL |
| `SUPABASE_SECRET_KEY` | Server-side database and storage access |
| `SUPABASE_SERVICE_ROLE_KEY` | Alternate name for the same server-side key |
| `SUPABASE_KEY` | Alternate name for the same server-side key |

Use a server-side Supabase key only in Streamlit secrets. Do not put it in frontend code. The app accepts `SUPABASE_SECRET_KEY`, `SUPABASE_SERVICE_ROLE_KEY`, or `SUPABASE_KEY`.

## Models and limits

- Answer model: `gpt-6-luna` through the OpenAI Responses API
- Reasoning effort: `none`
- Maximum output tokens: `1200`
- Embedding model: `text-embedding-3-small`
- Embedding dimensions: `768`
- One Serper request per submitted search, requesting up to 15 organic candidates. The provider may return fewer.
- Inspect no more than 15 candidates, with at most 15 page attempts including followed redirects. Stop at five accepted pages from distinct registrable domains. Failed or unsuitable pages are passed over. A run can save and index fewer than five pages.
- Questions per search run: at most 10
- Global Serper attempts: 5 per rolling 60 seconds, 2,500 total

Rate limits are stored in the `search_attempts` table, so they survive app restarts and concurrent sessions.

## Source selection and answers

The app classifies the query by keywords and ranks the actual URLs returned by Serper. Edit `TOPIC_PATTERNS`, `PREFERRED_DOMAINS`, or `EXCLUDED_DOMAINS` in `scraper.py` to tune it. The ranking weights are: 35% topic-specific domain preference, 30% query relevance, 20% content and evidence cues, 10% commercial neutrality, and 5% freshness for time-sensitive queries with a known date. Missing signals do not earn a bonus. Google position only breaks ties.

For example, `pizza` favors an article over an ordering page, `Pizza Hut menu` can use Pizza Hut as the primary source for its own menu, and `OpenAI Responses API documentation` favors official documentation. A `pani puri` protein claim is a nutrition query: a recipe or a repeated claim is not evidence that it is the highest-protein food.

The crawler rechecks the article’s relevance after extraction and skips thin, blocked, and near-duplicate pages. It retains the original URL, records redirects, and includes author and publication date only when the page provides them. The interface shows accepted pages, indexed chunks, and why candidates were skipped. A storage or embedding failure is reported separately from a scrape failure.

Retrieval filters on the current run in Supabase, then blends cosine similarity with a small source-quality bonus from that session. It prefers a first passage from each independent domain before adding a second, filters repetitive passages, and limits the answer to eight passages. The initial cosine cutoffs are 0.30 per passage and 0.35 for the best match. A small calibration check (five representative queries against hand-written relevant passages and one unrelated passage) found relevant scores of 0.43–0.80 and unrelated scores of −0.02–0.07. Real corpora and harder negatives can behave differently. Evidence can disagree or be insufficient. Citation validation checks that numbered references point to actual retrieved passages, not that every generated statement is correct.

This update does not require a database migration. It uses the existing vector schema and `match_documents()` call; source-quality metadata lives in the current Streamlit session. Keyword matching can miss synonyms or multilingual pages, and shared ownership or paraphrasing can defeat independence checks. Preferred domains, evidence cues, promotional signals, and freshness are not fact-checks or permission to scrape.

## Streamlit Community Cloud

1. Push the repository to GitHub without `secrets.toml`.
2. Create a new Streamlit Community Cloud app with `app.py` as the entry point.
3. Select Python 3.11.
4. Paste the same secrets into the app's Secrets manager.
5. Confirm that `requirements.txt` and `packages.txt` are in the repository root.

`packages.txt` installs the Linux libraries Chromium needs. On first launch the app runs `playwright install chromium`.

Community Cloud currently uses Debian packages. Crawl4AI 0.9.6 requires Playwright 1.64 or newer. If Chromium fails to start after deploy, check the Cloud logs for missing shared libraries.

## Safety notes

- Initial URLs and HTTP redirect destinations are checked before navigation. The crawler checks `robots.txt` for each destination, does not execute page JavaScript or fetch document subresources, and skips pages it cannot access normally. This can exclude pages that require JavaScript. Respect site terms and content rights independently of robots rules.
- URL and DNS checks are defense in depth, not a network security boundary. Before anonymous deployment, isolate the crawler from the app and credentials and enforce public-only HTTP(S) egress at connection time, including on redirects and robots requests. Deny access to loopback, private, link-local, metadata and internal service networks over IPv4 and IPv6. Do not rely on Community Cloud configuration alone for this isolation.
- Scraped pages are treated as untrusted input. Prompt instructions and citation checks reduce risk but do not guarantee factual accuracy or prevent all prompt injection.
- The app password is a simple gate. Keep it private until you have suitable authentication and abuse controls.
