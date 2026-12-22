import asyncio
import concurrent.futures
import hashlib
import hmac
import json
import subprocess
import sys
import uuid
from pathlib import Path

import streamlit as st


DEMO_FILE = Path(__file__).with_name("demo") / "pathlib.json"
REQUIRED_SECRETS = (
    "SERPER_API_KEY",
    "OPENAI_API_KEY",
    "SUPABASE_URL"
)
LIVE_DEFAULTS = {
    "run_id": None,
    "documents": [],
    "search_results": [],
    "search_report": {},
    "scraped_count": 0,
    "messages": [],
    "total_chunks": 0,
    "questions": 0,
    "search_in_progress": False,
    "last_question": ""
}


def show_demo():
    st.subheader("Public Demo")
    st.info("This demo replays saved examples. It does not search the web, run an AI model, or use API credits.")
    try:
        sample = json.loads(DEMO_FILE.read_text(encoding="utf-8"))
        topic = sample["topic"]
        documents = sample["documents"]
        examples = {entry["question"]: entry for entry in sample["examples"]}
        if not topic or not documents or not examples:
            raise ValueError("Empty demo")
        if not all(doc["title"] and doc["url"] and doc["markdown"] for doc in documents):
            raise ValueError("Incomplete sample document")
        for entry in examples.values():
            if not entry["answer"] or not entry["citations"] or not all(
                type(citation) is int and 1 <= citation <= len(documents)
                for citation in entry["citations"]
            ):
                raise ValueError("Invalid sample answer")
    except (OSError, ValueError, KeyError, TypeError):
        st.error("The bundled demo could not be loaded. Please try again later.")
        return

    st.markdown(f"**Sample collection:** {topic}")
    st.caption("Collected source summaries and curated example answers show how Search2RAG cites evidence.")
    question = st.selectbox("Choose a sample question", options=list(examples), key="demo_question")
    example = examples[question]
    with st.chat_message("assistant"):
        st.caption("Saved example answer · not generated on this visit")
        st.markdown(example["answer"])
        st.markdown("**Supporting sources**")
        for citation in example["citations"]:
            doc = documents[citation - 1]
            st.markdown(f"[{citation}] [{doc['title']}]({doc['url']})")

    for number, doc in enumerate(documents, start=1):
        with st.expander(f"[{number}] {doc['title']}"):
            st.markdown(f"[Original source]({doc['url']})")
            st.markdown(doc["markdown"])
            st.download_button(
                "Download sample Markdown",
                data=f"# {doc['title']}\n\nSource: {doc['url']}\n\n{doc['markdown']}\n",
                file_name=f"pathlib-source-{number}.md",
                mime="text/markdown",
                key=f"demo_document_{number}",
                on_click="ignore",
            )


def secret_value(name):
    try:
        value = st.secrets[name]
    except Exception:
        return ""
    return str(value).strip() if value else ""


def missing_secrets(supabase_key_names):
    missing = [
        name for name in REQUIRED_SECRETS
        if not secret_value(name)
    ]

    if not any(secret_value(name) for name in supabase_key_names):
        missing.append("SUPABASE_SECRET_KEY")

    return missing


def passwords_match(entered, expected):
    entered_hash = hashlib.sha256(entered.encode()).digest()
    expected_hash = hashlib.sha256(expected.encode()).digest()
    return hmac.compare_digest(entered_hash, expected_hash)


def run_async(coroutine):
    from streamlit.runtime.scriptrunner import add_script_run_ctx, get_script_run_ctx

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coroutine)

    context = get_script_run_ctx()
    with concurrent.futures.ThreadPoolExecutor(
        max_workers=1, initializer=lambda: add_script_run_ctx(ctx=context)
    ) as pool:
        return pool.submit(asyncio.run, coroutine).result()


def reserve_search_slot(supabase_client):
    from rag import RAGError

    try:
        result = supabase_client.rpc("reserve_search", {}).execute()
    except Exception as error:
        raise RAGError(
            "Could not check the search rate limit. "
            "Confirm that reserve_search() exists in Supabase."
        ) from error

    allowed = result.data
    if isinstance(allowed, list) and allowed:
        allowed = allowed[0]
    return allowed is True


st.set_page_config(
    page_title="Search2RAG",
    page_icon="🔎",
    layout="wide"
)

st.title("Search2RAG")
st.caption("From web research to source-cited answers.")
mode = st.radio("Research mode", ("Public Demo", "Live Research"), horizontal=True)
if mode == "Public Demo":
    show_demo()
    st.stop()

st.subheader("Live Research")
st.caption("Search and crawl public sources, index them, and ask questions about the results.")
expected_password = secret_value("APP_PASSWORD")
if (secret_value("DEMO_ONLY").casefold() == "true"
        or expected_password in ("", "choose-a-strong-password")):
    st.info("Live Research is not enabled on this deployment. The Public Demo is still available.")
    st.stop()

password_tag = hashlib.sha256(expected_password.encode()).digest()
if not hmac.compare_digest(st.session_state.get("live_auth", b""), password_tag):
    with st.form("login", clear_on_submit=True):
        password = st.text_input(
            "Enter application password",
            type="password"
        )
        submitted = st.form_submit_button("Continue")

    if submitted:
        if passwords_match(password, expected_password):
            st.session_state.live_auth = password_tag
            st.rerun()
        else:
            st.error("Incorrect password.")

    st.stop()

if st.button("Sign out", key="live_sign_out"):
    for key in (*LIVE_DEFAULTS, "live_auth", "live_query", "live_question"):
        st.session_state.pop(key, None)
    st.rerun()

# The public demo and locked sessions never reach the live dependency imports.
from scraper import MAX_DOCUMENTS, SearchError, google_search, scrape_websites
from rag import (
    DEFAULT_ANSWER_MODEL,
    RAGError,
    SUPABASE_KEY_NAMES,
    generate_answer,
    index_document,
    initialize_clients,
    markdown_body,
    save_markdown
)

missing = missing_secrets(SUPABASE_KEY_NAMES)
if missing:
    st.error("Missing Live Research settings: " + ", ".join(missing) + ".")
    st.stop()

try:
    openai_client, supabase_client = initialize_clients(st.secrets)
except Exception:
    st.error(
        "Unable to initialize API clients. "
        "Check your secret configuration."
    )
    st.stop()


@st.cache_resource
def prepare_browser():
    try:
        completed = subprocess.run(
            [sys.executable, "-m", "playwright", "install", "chromium"],
            check=False,
            capture_output=True,
            timeout=240
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RAGError("Could not install Chromium for Live Research.") from error
    if completed.returncode != 0:
        raise RAGError("Could not install Chromium for Live Research.")
    return True


for key, value in LIVE_DEFAULTS.items():
    if key not in st.session_state:
        st.session_state[key] = value

with st.form("search_form"):
    query = st.text_input(
        "What would you like to research?",
        placeholder="Example: pani puri",
        max_chars=250,
        key="live_query"
    )
    search_clicked = st.form_submit_button(
        "Search and Scrape",
        type="primary"
    )

if search_clicked:
    query = query.strip()

    if not query:
        st.warning("Enter a search query.")
    elif st.session_state.search_in_progress:
        st.warning("A search is already running.")
    else:
        st.session_state.search_in_progress = True
        try:
            with st.spinner("Preparing browser..."):
                prepare_browser()

            if not reserve_search_slot(supabase_client):
                st.warning(
                    "Search limit reached. "
                    "Wait a minute or check "
                    "the total search allowance."
                )
            else:
                report = {}
                with st.spinner("Searching Google..."):
                    results = google_search(
                        query,
                        secret_value("SERPER_API_KEY"),
                        report
                    )

                st.session_state.run_id = str(uuid.uuid4())
                st.session_state.search_results = results
                st.session_state.search_report = report
                st.session_state.scraped_count = 0
                st.session_state.documents = []
                st.session_state.messages = []
                st.session_state.total_chunks = 0
                st.session_state.questions = 0
                st.session_state.last_question = ""

                if not results:
                    st.warning("No usable public search results were found.")
                else:
                    crawl_status = st.empty()

                    def show_crawl_progress(position, total, source, selected):
                        crawl_status.text(
                            f"Checking candidate {position}/{total}: {source['domain']} "
                            f"· {selected}/{MAX_DOCUMENTS} accepted"
                        )

                    try:
                        documents, failures = run_async(
                            scrape_websites(results, query, show_crawl_progress)
                        )
                    finally:
                        crawl_status.empty()
                    report["rejected"].extend(failures)
                    st.session_state.scraped_count = len(documents)

                    if not documents:
                        st.warning("No usable webpages were extracted.")
                    else:
                        progress = st.progress(0)
                        status = st.empty()
                        indexed_documents = 0

                        for i, document in enumerate(documents):
                            status.write(
                                "Processing: " + document["title"]
                            )

                            try:
                                markdown_path = save_markdown(
                                    supabase_client,
                                    st.session_state.run_id,
                                    document
                                )

                                saved_document = {
                                    **document,
                                    "path": markdown_path,
                                    "chunks": 0
                                }
                                st.session_state.documents.append(
                                    saved_document
                                )

                                count = index_document(
                                    openai_client,
                                    supabase_client,
                                    st.session_state.run_id,
                                    document,
                                    markdown_path
                                )

                                saved_document["chunks"] = count
                                st.session_state.total_chunks += count
                                if count:
                                    indexed_documents += 1

                            except Exception:
                                report["rejected"].append({
                                    "title": document["title"],
                                    "reason": "Could not save or index this document",
                                })

                            progress.progress(
                                (i + 1) / len(documents)
                            )

                        status.empty()

                        if indexed_documents:
                            st.success(
                                f"Indexed {indexed_documents}/{len(documents)} scraped websites."
                            )
                        else:
                            st.warning(
                                "Webpages were extracted, but none "
                                "could be indexed. Check OpenAI and "
                                "Supabase configuration."
                            )

        except SearchError as error:
            st.error(str(error))
        except RAGError as error:
            st.error(str(error))
        except Exception:
            st.error(
                "Processing failed. Check your "
                "API keys, quotas, browser installation "
                "and Supabase configuration."
            )
        finally:
            st.session_state.search_in_progress = False

if st.session_state.run_id:
    report = st.session_state.search_report
    if report:
        st.text(f"Search category: {report['category']}")
    col1, col2, col3, col4 = st.columns(4)
    col1.metric("Candidates", report.get("discovered", len(st.session_state.search_results)))
    col2.metric("Eligible", report.get("eligible", len(st.session_state.search_results)))
    col3.metric("Scraped", f"{st.session_state.scraped_count}/{MAX_DOCUMENTS}")
    col4.metric("Indexed chunks", st.session_state.total_chunks)
    if report.get("rejected"):
        with st.expander("Why candidates were skipped"):
            for item in report["rejected"]:
                st.text(f"{item['title']} — {item['reason']}")

if st.session_state.documents:
    st.subheader("Scraped Documents")

    for document in st.session_state.documents:
        with st.expander(document["title"]):
            st.text(f"Source: {document['url']}")
            if document.get("final_url") and document["final_url"] != document["url"]:
                st.text(f"Final URL: {document['final_url']}")
            st.text(
                f"{document.get('domain', '')} · {document.get('scraping_status', 'Scraped')} "
                f"· {document['chunks']} indexed chunks"
            )
            st.text(document.get("selection_reason", ""))
            st.code(
                document["markdown"][:15000],
                language="markdown"
            )

            file_name = "document.md"
            if document.get("path"):
                file_name = document["path"].split("/")[-1]

            st.download_button(
                label="Download Markdown",
                data=markdown_body(document),
                file_name=file_name,
                mime="text/markdown",
                key=document.get("path") or document["url"]
            )

if st.session_state.total_chunks > 0:
    st.divider()
    st.subheader("Ask your documents")

    for message in st.session_state.messages:
        with st.chat_message(message["role"]):
            st.write(message["content"])

            if message.get("sources"):
                with st.expander("Supporting Sources"):
                    for i, source in enumerate(
                        message["sources"],
                        start=1
                    ):
                        st.text(f"[{source.get('citation', i)}] {source['title']}")
                        st.text(source["source_url"])
                        st.text(source["content"][:500])

    question = st.chat_input(
        "Ask a question about the scraped data...", max_chars=1200, key="live_question"
    )

    if question:
        cleaned_question = question.strip()

        if cleaned_question == st.session_state.last_question:
            st.stop()

        if st.session_state.questions >= 10:
            st.warning("Maximum 10 questions per search run.")
        elif cleaned_question:
            st.session_state.questions += 1
            st.session_state.last_question = cleaned_question
            st.session_state.messages.append({
                "role": "user",
                "content": cleaned_question
            })

            try:
                with st.spinner("Retrieving information..."):
                    model = (
                        secret_value("OPENAI_MODEL")
                        or DEFAULT_ANSWER_MODEL
                    )
                    answer, sources = generate_answer(
                        openai_client,
                        supabase_client,
                        model,
                        st.session_state.run_id,
                        cleaned_question,
                        {document["url"]: document for document in st.session_state.documents}
                    )

                st.session_state.messages.append({
                    "role": "assistant",
                    "content": answer,
                    "sources": sources
                })
                st.rerun()

            except RAGError as error:
                st.error(str(error))
            except Exception:
                st.error(
                    "Answer generation failed. "
                    "Check your OpenAI API allowance."
                )
