# Search2RAG

Search2RAG is a Streamlit research app that turns public web pages into source-cited answers. It searches Google through Serper, ranks and scrapes relevant pages with Crawl4AI, stores Markdown and 768-dimensional embeddings in Supabase, and answers questions with OpenAI GPT-6 Luna.

The project is built as a working AI engineering portfolio piece: a public demo that recruiters can open without credentials, and a password-protected live pipeline that uses real search, crawl, indexing, and retrieval.

**Live Demo:** [Open Search2RAG on Streamlit Community Cloud](https://your-app-name.streamlit.app)  
*Placeholder. Replace this URL after you publish the app.*

---

## What this project does

A visitor can use two modes:

| Mode | Who it is for | What happens |
| --- | --- | --- |
| **Public Demo** | Recruiters and anyone browsing the portfolio | Replays saved sample documents and curated answers. No password, no paid APIs, no Chromium, no database. |
| **Live Research** | The owner, after signing in | Runs the full pipeline: search, source ranking, crawl, Markdown extraction, embeddings, vector storage, retrieval, and cited answers. |

Public Demo is the default. Live Research stays locked unless a real `APP_PASSWORD` is configured and `DEMO_ONLY` is not `true`.

### Live Research pipeline

```text
Query
  → one Serper request (up to 15 organic candidates)
  → topic classification and heuristic ranking
  → Crawl4AI extraction of up to 5 distinct domains
  → Markdown saved in a private Supabase Storage bucket
  → text chunks + OpenAI embeddings
  → pgvector retrieval limited to the current search run
  → GPT-6 Luna answer with numbered citations
```

The app keeps each browser session’s documents and chat history separate. Global search quotas live in Supabase, so they still apply across sessions and restarts.

---

## Features

### Public Demo

- Opens without a password or API keys.
- Shows attributed summaries collected from the Python 3.11 `pathlib` documentation and PEP 428.
- Lets a visitor choose one of three sample questions, inspect citations, and download the sample Markdown.
- Clearly labels answers as saved examples, not live model output.
- Never starts Chromium, never calls Serper or OpenAI, and never touches Supabase.

### Live Research

- Password gate with constant-time comparison.
- One Serper request per submitted search.
- Topic-aware source ranking before any page is scraped.
- Crawl of public HTTP/HTTPS pages only, with robots.txt checks and SSRF protections.
- Markdown preview, download, source domain, selection reason, and indexed chunk counts.
- Chat over the current search run, limited to 10 questions.
- Sign-out that clears the session’s live research state.

### Source selection

The app does not scrape Google’s first results blindly.

1. Classify the query with keywords. Supported topics include general knowledge, food, nutrition, health, science, programming, AI, education, government, and product research.
2. Rank the actual URLs returned by Serper. Preferred domains are hints, not guarantees of truth or permission to scrape.
3. Score candidates with a transparent heuristic:
   - source authority: 35%
   - query relevance: 30%
   - content and evidence cues: 20%
   - commercial neutrality: 10%
   - freshness, when the query is time-sensitive and a date is known: 5%
4. Use Google position only as a tie-breaker.
5. After crawling, reject thin, blocked, off-topic, or near-duplicate pages.
6. Stop at five accepted pages from distinct registrable domains. Return fewer than five if suitable sources are unavailable.

Examples of intended ranking behavior:

- `pizza` prefers informational pages over restaurant ordering pages.
- `Pizza Hut menu` can treat Pizza Hut’s own site as relevant.
- `OpenAI Responses API documentation` prefers official OpenAI docs.
- `Is pani puri the highest-protein food?` is treated as a nutrition question. A recipe or SEO claim is not treated as proof.

These scores are ranking signals, not scientifically validated credibility ratings.

### Retrieval and answers

- Embeddings: `text-embedding-3-small`, 768 dimensions.
- Answers: `gpt-6-luna` through the OpenAI Responses API, `reasoning.effort = none`, `max_output_tokens = 1200`.
- Retrieval is limited to the current `run_id`.
- Passages from different domains are preferred before a second passage from the same domain.
- Near-duplicate chunks are filtered.
- If evidence is insufficient, or the model cites a passage that was not retrieved, the app returns an insufficient-evidence response.
- Scraped text is treated as untrusted input. The model is instructed not to treat search rank, marketing copy, or unsupported claims as facts.

### Limits

| Limit | Value |
| --- | --- |
| Serper requests per submitted search | 1 |
| Organic candidates requested | up to 15 |
| Page attempts, including redirects | at most 15 |
| Accepted documents per search | at most 5, from distinct domains |
| Questions per search run | at most 10 |
| Global Serper attempts | 5 per rolling 60 seconds, 2,500 total |

---

## Architecture

The Python application stays in three files:

| File | Responsibility |
| --- | --- |
| `app.py` | Streamlit UI, Public Demo, Live Research gate, session state, and workflow |
| `scraper.py` | Serper search, URL validation, source ranking, robots checks, and Crawl4AI scraping |
| `rag.py` | Markdown storage, chunking, embeddings, pgvector retrieval, and answer generation |

Supporting files:

| Path | Purpose |
| --- | --- |
| `demo/pathlib.json` | Bundled Public Demo documents and saved example answers |
| `requirements.txt` | Pinned Python dependencies |
| `packages.txt` | Linux libraries Chromium needs on a server |
| `supabase_setup.sql` | Additive database, function, RLS, and storage setup |
| `.streamlit/secrets.toml.example` | Template for Live Research secrets |
| `tests/test_search2rag.py` | Regression tests that do not spend API credits |
| `.gitignore` | Keeps `.streamlit/secrets.toml` and local virtualenv files out of Git |

External services used by Live Research:

- **Serper** — Google organic search results
- **Crawl4AI + Playwright Chromium** — page fetch and Markdown conversion
- **OpenAI** — embeddings and answers
- **Supabase** — pgvector storage, private Markdown bucket, and global rate limiting

---

## Requirements

- Python 3.11
- For Public Demo: the Python packages in `requirements.txt`
- For Live Research:
  - Playwright Chromium
  - A Serper API key
  - An OpenAI API key with access to `gpt-6-luna` and `text-embedding-3-small`
  - A Supabase project with the `vector` extension

---

## Local setup

Clone the repository and enter the project directory, then create a virtual environment:

```bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

### Run the Public Demo

Demo Mode needs no secrets and no Chromium install:

```bash
python -m streamlit run app.py
```

Open [http://localhost:8501](http://localhost:8501). The app starts in **Public Demo**.

### Enable Live Research locally

Install Chromium:

```bash
python -m playwright install chromium
```

Create a secrets file only if you do not already have one:

```bash
cp -n .streamlit/secrets.toml.example .streamlit/secrets.toml
```

Edit `.streamlit/secrets.toml` with real values. Never commit that file.

For a new Supabase project, open the SQL Editor and run `supabase_setup.sql`. Confirm that the `markdown` storage bucket exists and is private. An existing working project does not need a new migration for the current app.

Restart Streamlit, choose **Live Research**, and sign in with `APP_PASSWORD`.

---

## Secrets

Live Research reads secrets from `.streamlit/secrets.toml` locally, or from Streamlit Community Cloud **Advanced settings → Secrets** after deployment.

| Name | Purpose |
| --- | --- |
| `DEMO_ONLY` | Optional. Set to `true` to disable Live Research even if other settings are present |
| `APP_PASSWORD` | Password for Live Research. Empty, missing, or the example placeholder disables Live Research |
| `SERPER_API_KEY` | Google search through Serper |
| `OPENAI_API_KEY` | Embeddings and answers |
| `OPENAI_MODEL` | Optional. Defaults to `gpt-6-luna` |
| `SUPABASE_URL` | Supabase project URL. A `/rest/v1/` suffix is accepted and stripped |
| `SUPABASE_SECRET_KEY` | Server-side database and storage access |
| `SUPABASE_SERVICE_ROLE_KEY` | Alternate name for the same server-side key |
| `SUPABASE_KEY` | Alternate name for the same server-side key |

Use a server-side Supabase key only in Streamlit secrets. Do not put it in frontend code.

Before pushing to GitHub:

```bash
git check-ignore -v .streamlit/secrets.toml
git ls-files -- .streamlit/secrets.toml
```

The first command should show the ignore rule. The second should print nothing. An ignore rule does not remove a secret that was already committed in Git history.

---

## Database

`supabase_setup.sql` is additive. It does not drop tables or delete rows. It creates or updates:

- the `vector` extension
- `document_chunks` with `vector(768)` embeddings
- `search_attempts` for global rate limiting
- `match_documents(query_embedding, match_count, p_run_id)`
- `reserve_search()` for the 5-per-minute and 2,500 lifetime limits
- row-level security and service-role grants
- the private `markdown` storage bucket

The Python code calls `match_documents` with `p_run_id`. Source-quality metadata used during ranking stays in the Streamlit session; it is not stored as extra database columns.

---

## Tests

Run the local regression suite from the project root with the virtual environment active:

```bash
python -m unittest discover -s tests -v
```

The suite covers URL validation, Serper limits, source ranking, crawl backfill, Markdown extraction, chunking, embedding dimensions, retrieval filters, the Public Demo, the Live Research password gate, session isolation, and quota or browser-install failures. These tests do not call paid APIs.

---

## Publish the portfolio demo

Use a public Streamlit Community Cloud app for recruiters. Keep Live Research off that public deployment.

1. Push the repository to GitHub, including:
   - `app.py`, `scraper.py`, `rag.py`
   - `demo/pathlib.json`
   - `requirements.txt`
   - `packages.txt`
   - `README.md`
2. Do **not** push `.streamlit/secrets.toml`.
3. Open [Streamlit Community Cloud](https://share.streamlit.io/) and create an app from the repository and branch.
4. Set the main file to `app.py`.
5. In **Advanced settings → Python version**, select **3.11**.
6. In **Advanced settings → Secrets**, set:

   ```toml
   DEMO_ONLY = true
   ```

   Do not paste Serper, OpenAI, or Supabase keys into the public app.
7. Deploy, then open the app in a private browser window.
8. Confirm that:
   - Public Demo loads without a password
   - all three sample questions show citations
   - a sample Markdown file downloads
   - Live Research reports that it is not enabled
9. Replace the Live Demo placeholder at the top of this README with the deployed URL.

The public demo does not need Chromium. `packages.txt` is still useful if you later enable Live Research on a Linux host.

---

## Private Live Research deployment

Keep the full pipeline on a separate private deployment.

1. Use the same code.
2. Put the Live Research secrets in Cloud Secrets, or in `.streamlit/secrets.toml` locally.
3. Omit `DEMO_ONLY`, or set it to `false`.
4. Use a strong, unique `APP_PASSWORD`.
5. Restrict platform-level access. The app password is a simple gate, not a full authentication system.

On the first authorized search, the app installs Playwright Chromium if it is missing.

Playwright 1.66 does not officially support Debian 11. Community Cloud’s dependency docs still reference Debian packages. If a private Cloud deployment cannot launch Chromium, keep the public portfolio app demo-only and run Live Research on a supported host such as Debian 12 or local macOS. Do not downgrade Playwright below Crawl4AI’s minimum just to force compatibility.

---

## Safety and limitations

- Only public `http` and `https` URLs on ports 80 and 443 are scraped. Private, loopback, and link-local addresses are blocked.
- Redirect destinations are checked before navigation. `robots.txt` is checked for each destination.
- The crawler does not execute page JavaScript or fetch document subresources. Pages that require JavaScript may be skipped.
- URL and DNS checks are defense in depth, not a network security boundary. Before anonymous public crawling, isolate the crawler and enforce public-only egress.
- Keyword classification can miss synonyms or multilingual pages.
- Preferred domains, evidence cues, and freshness signals are not fact-checks.
- Citation checks confirm that numbered references point to retrieved passages. They do not prove that every generated sentence is correct.
- Public Demo answers are curated examples based on collected source summaries. They are not live RAG output.

---

## License and attribution

Public Demo source summaries are derived from:

- [Python 3.11 `pathlib` documentation](https://docs.python.org/3.11/library/pathlib.html)
- [PEP 428 — The pathlib module](https://peps.python.org/pep-0428/)

Respect the original licenses and site terms when using Live Research to crawl third-party pages.
