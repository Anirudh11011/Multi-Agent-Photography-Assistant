# Multi-Agent Photography Assistant — Documentation

## Overview

A multi-agent assistant built with LangGraph, ChromaDB, and the Groq API, driven from
a Streamlit web UI. It answers photography questions from **your own documents**, and
when your documents don't cover the question it escalates — first to a web search, and
finally to an explicit "I don't have relevant information" rather than a guess.

The defining behaviour is the **escalation ladder**. Every source of context is graded
by a supervisor agent before it is allowed to produce an answer:

```
attached files  →  supervisor  ─approved→  Agent 1 → Agent 2 → checks → answer
      ↓ rejected
archive search  →  supervisor  ─approved→  Agent 1 → Agent 2 → checks → answer
      ↓ rejected
web search      →  supervisor  ─approved→  Agent 1 → Agent 2 → checks → answer
      ↓ rejected
"I don't have relevant information"
```

## Project Structure

```
Multi-Agent-Photography-Assistant/
├── streamlit_app.py           # The application entry point — wires the page together
├── app/                       # The app's modules
│   ├── settings.py            #   fixed model, retrieval and history settings
│   ├── prompts.py             #   every prompt the agents use
│   ├── pipeline.py            #   the agent pipeline (LangGraph escalation ladder)
│   ├── guardrails.py          #   deterministic checks on a finished answer
│   ├── loaders.py             #   document loaders shared with the ingestion CLI
│   ├── resources.py           #   cached embeddings, vector store, compiled graph
│   ├── attachments.py         #   uploaded files → session-only context
│   ├── conversation_store.py  #   durable transcript database (SQLite / Postgres)
│   ├── observability.py       #   LangSmith tracing setup and run metadata
│   ├── sessions.py            #   chat sessions held in session state
│   ├── theme.py               #   all styling: palette, CSS, layout helpers
│   ├── camera_images.py       #   camera photos for the side panel
│   ├── sidebar.py             #   new conversation, manual upload, recent chats
│   └── chat.py                #   rendering past turns and answering a new one
├── scripts/                   # Command-line tools (run from the project folder)
│   ├── ingest_documents.py    #   document ingestion (folder → vector DB)
│   └── export_conversations.py #  export recorded turns for training or evaluation
├── evals/                     # Golden dataset and its runner
├── assets/cameras/            # Camera photos and their registry
├── static/                    # Files Streamlit serves directly (the backdrop)
├── .streamlit/config.toml     # Streamlit's own theme settings
├── demo/                      # Early demos, not part of the app
│   ├── multiagent_chatbot.py  #   legacy terminal chatbot (older, simpler flow)
│   └── main.py                #   early prototype, superseded
├── documents/                 # Drop your PDFs / manuals / guides here
├── .env                       # Environment variables (API keys, DATABASE_URL)
├── requirements.txt           # Python dependencies
├── chroma_langchain_db/       # Persisted vector database
├── conversations.db           # Recorded transcripts (SQLite fallback)
└── Documentation/             # This folder
    ├── README.md                       # Overview (this file)
    ├── Getting-Started/
    │   ├── SETUP.md                    # Installation & setup guide
    │   └── USAGE.md                    # How to use and customize
    ├── Architecture/
    │   ├── ARCHITECTURE.md             # System architecture and routing logic
    │   ├── COMPONENTS.md               # Detailed component explanation
    │   ├── PROMPTS.md                  # System prompt design + change log
    │   ├── OBSERVABILITY.md            # LangSmith tracing + conversation recording
    │   └── MEMORY_ARCHITECTURE.html    # Every memory structure: scope, lifetime, readers
    ├── Photo-Editing/                  # The photo-editing feature (start at its README.md)
    └── Project-History/
        ├── TECHNICAL_CHALLENGES.md     # Problems hit, evidence, and decisions made
        ├── IMPLEMENTATION_SUMMARY.md   # Full summary + change log
        └── GROUNDING_PLAN.html         # Grounding plan
```

## Quick Start

1. **Install Dependencies:**
   ```bash
   pip install -r requirements.txt
   ```

2. **Setup Environment:**
   - Create `.env` with your Groq API key
   - See [SETUP.md](Getting-Started/SETUP.md) for details

3. **Add Documents** (optional — the web fallback works without them):
   Copy camera manuals, photography guides, or any reference files into `documents/`.
   Supported: PDF, DOCX, CSV, HTML, TXT, MD, JSON, PY.

4. **Ingest Documents:**
   ```bash
   python scripts/ingest_documents.py
   ```

5. **Run the App:**
   ```bash
   streamlit run streamlit_app.py
   ```
   Opens at `http://localhost:8501`.

## The Interface

A vintage, letterpress-styled web page with two sidebar panels and nothing else:

- **Context** — a drag-and-drop box. Files dropped here are used as the context for
  the current question, ahead of the archive. They are session-scoped and are **not**
  written into the vector database.
- **Recent chats** — the conversations from this browser session, titled from their
  first question, plus a "New conversation" button.

Every answer carries a **badge** naming the source that produced it (attached files /
archive search / web search), and an **Agent trace** expander showing the retrieved
passages with their relevance scores, the supervisor's verdict at each rung, and each
agent's working.

## Key Features

✅ **Escalation ladder** — attached files → archive → web, never silently skipped
✅ **Supervisor gate** — an LLM grades every source; unsupported questions are refused, not hallucinated
✅ **Web search fallback** — DuckDuckGo via `ddgs`; no API key, no account
✅ **Attach-for-context** — drop files in the sidebar without permanently ingesting them
✅ **Document Ingestion** — one command loads a whole folder into the vector DB
✅ **Full transparency** — relevance scores and supervisor verdicts visible per answer
✅ **Vector Database** — ChromaDB stores and retrieves document chunks
✅ **LangGraph** — orchestrates the agents, including the escalation loop
✅ **Groq API** — fast LLM inference
✅ **LangSmith tracing** — every node, prompt and LLM call, grouped one thread per conversation
✅ **Conversation recording** — every turn stored in SQL, local and deployed, exportable for training

## Technology Stack

- **Streamlit**: Web UI
- **LangGraph**: Agent workflow orchestration, including conditional edges and cycles
- **ChromaDB**: Vector database for knowledge storage
- **Groq API**: LLM backend (`openai/gpt-oss-120b`)
- **fastembed**: Embedding model (`BAAI/bge-small-en-v1.5`) on ONNX Runtime, no PyTorch
- **BM25 + Reciprocal Rank Fusion**: keyword search alongside vector search (`app/data/search.py`)
- **ddgs**: DuckDuckGo search for the web fallback
- **LangChain**: Core LLM abstractions
- **LangSmith**: Tracing and evaluation
- **SQLAlchemy**: Conversation store — SQLite locally, Postgres in deploy mode
- **langchain-community / pypdf / docx2txt**: Document loaders

## Where to Read Next

- New to the project → [SETUP.md](Getting-Started/SETUP.md)
- Want to understand the routing → [ARCHITECTURE.md](Architecture/ARCHITECTURE.md)
- Want line-by-line detail → [COMPONENTS.md](Architecture/COMPONENTS.md)
- Want to edit a system prompt, or see how they're written → [PROMPTS.md](Architecture/PROMPTS.md)
- Want to use or customize it → [USAGE.md](Getting-Started/USAGE.md)
- Want traces, stored conversations, or training exports → [OBSERVABILITY.md](Architecture/OBSERVABILITY.md)
- Want the problems hit and why they were solved that way → [TECHNICAL_CHALLENGES.md](Project-History/TECHNICAL_CHALLENGES.md)
- Want the full change history → [IMPLEMENTATION_SUMMARY.md](Project-History/IMPLEMENTATION_SUMMARY.md)
- Want to know where the app keeps memory → [MEMORY_ARCHITECTURE.html](Architecture/MEMORY_ARCHITECTURE.html)
- Want the photo-editing feature → [Photo-Editing/README.md](Photo-Editing/README.md)
