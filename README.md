# ShutterAide

**A multi-agent photography assistant that answers "what settings do I use here — and where is that on *this* camera?"**

🔗 **Live app:** https://multi-agent-photography-assistant-gpegihzwybyrkdw233xcmn.streamlit.app/

---

## What it is

A hobbyist in front of a scene has two questions at once: what the light calls for in
aperture, shutter and ISO, and where that camera keeps those controls. A manual explains the
camera but never the scene; a forum post explains the scene and assumes you own the camera.

ShutterAide answers both halves. Ask it in plain language — *"what settings for a mountain
landscape on a Canon R5?"* — and two agents work in sequence: the first reads the **scene**
(light, motion, depth), the second turns that into **settings for that body**, grounded in
its manual.

Built with LangGraph, ChromaDB, Groq and Streamlit.

## How it stays honest

Settings are advice someone acts on, and a beginner can't tell a good answer from a confident
guess. So context has to be earned. Every source is graded by a supervisor agent before it is
allowed to produce an answer, and the app climbs a ladder until one passes:

```
attached files  →  supervisor  ─approved→  Agent 1 → Agent 2 → checks → answer
      ↓ rejected
archive search  →  supervisor  ─approved→  Agent 1 → Agent 2 → checks → answer
      ↓ rejected
web search      →  supervisor  ─approved→  Agent 1 → Agent 2 → checks → answer
      ↓ rejected
"I don't have relevant information"
```

If nothing holds up, it says so rather than inventing an f-stop — and it names the source
that won.

---

## Where to find things

### Documentation

| Document | What's in it |
|---|---|
| [Documentation/README.md](Documentation/README.md) | Overview, project structure, quick start |
| [Documentation/Getting-Started/SETUP.md](Documentation/Getting-Started/SETUP.md) | **Installation, API keys, and how to run it** |
| [Documentation/Architecture/ARCHITECTURE.md](Documentation/Architecture/ARCHITECTURE.md) | The escalation ladder, routing logic, LangGraph flow |
| [Documentation/Architecture/COMPONENTS.md](Documentation/Architecture/COMPONENTS.md) | Each module explained in detail |
| [Documentation/Architecture/PROMPTS.md](Documentation/Architecture/PROMPTS.md) | How the system prompts are written, and what changed |
| [Documentation/Getting-Started/USAGE.md](Documentation/Getting-Started/USAGE.md) | Using the app and customizing it |
| [Documentation/Architecture/OBSERVABILITY.md](Documentation/Architecture/OBSERVABILITY.md) | LangSmith tracing and conversation recording |
| [Documentation/Project-History/IMPLEMENTATION_SUMMARY.md](Documentation/Project-History/IMPLEMENTATION_SUMMARY.md) | Full summary and change log |
| [deliverables/README.md](deliverables/README.md) | Project write-up: problem, design decisions, limits |
| [deliverables/AI_NOTE.md](deliverables/AI_NOTE.md) | Notes on AI assistance during development |

> **Want to run it locally?** Start at [Documentation/Getting-Started/SETUP.md](Documentation/Getting-Started/SETUP.md).

### Code

| File | Role |
|---|---|
| [streamlit_app.py](streamlit_app.py) | **The application entry point** — wires the page together from `app/` |
| [app/settings.py](app/settings.py) | Fixed model, retrieval and history settings |
| [app/agents/prompts.py](app/agents/prompts.py) | Every prompt the agents use |
| [app/agents/pipeline.py](app/agents/pipeline.py) | The agent pipeline (LangGraph escalation ladder) |
| [app/agents/guardrails.py](app/agents/guardrails.py) | Deterministic checks on a finished answer |
| [app/data/loaders.py](app/data/loaders.py) | Document loaders shared by the app and the ingestion CLI |
| [app/data/embeddings.py](app/data/embeddings.py) | Embedding model (bge-small on ONNX, no PyTorch) and the vector store |
| [app/data/search.py](app/data/search.py) | Hybrid search: BM25 keyword search + vector search, fused by rank |
| [app/data/resources.py](app/data/resources.py) | Cached embeddings, vector store and compiled graph |
| [app/data/attachments.py](app/data/attachments.py) | Uploaded files → session-only context |
| [app/data/conversation_store.py](app/data/conversation_store.py) | Durable transcript store (SQLite / Postgres) |
| [app/observability.py](app/observability.py) | LangSmith tracing setup and run metadata |
| [app/ui/sessions.py](app/ui/sessions.py) | Chat sessions held in session state |
| [app/ui/theme.py](app/ui/theme.py) | Styling: palette, CSS, layout helpers |
| [app/ui/camera_images.py](app/ui/camera_images.py) | Camera photos for the side panel |
| [app/ui/sidebar.py](app/ui/sidebar.py) | Sidebar: new conversation, manual upload, recent chats |
| [app/ui/chat.py](app/ui/chat.py) | Rendering past turns and answering a new one |
| [scripts/ingest_documents.py](scripts/ingest_documents.py) | Ingestion CLI — folder of documents → vector database |
| [scripts/reembed_archive.py](scripts/reembed_archive.py) | Re-embed the archive after an embedding model change |
| [scripts/export_conversations.py](scripts/export_conversations.py) | Export recorded turns for evaluation or training |
| [evals/run_golden.py](evals/run_golden.py) | Runs the golden dataset through the pipeline, without the UI |
| [demo/multiagent_chatbot.py](demo/multiagent_chatbot.py) | Legacy terminal chatbot — older, simpler flow |
| [demo/main.py](demo/main.py) | Early prototype, superseded — not part of the pipeline |
| [documents/](documents/) | Drop camera manuals and photography guides here |
| [.streamlit/config.toml](.streamlit/config.toml) | Streamlit theme settings |

Start with [streamlit_app.py](streamlit_app.py) — everything the live app does runs through it, and it lists the `app/` modules it calls.

---

## Stack

LangGraph · LangChain · ChromaDB · Groq (`gpt-oss-120b`) · `bge-small-en-v1.5` embeddings (fastembed, no PyTorch) · hybrid BM25 + vector search ·
DuckDuckGo search · Streamlit · LangSmith
