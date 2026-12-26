# ShutterAide

A multi-agent photography assistant: reads the scene, then gives settings for the user's
camera, grounded in a graded source. LangGraph, Groq, ChromaDB, Streamlit.

This file describes how the app works **now**. Open work is in [STATUS.md](STATUS.md),
history is in git, and depth is in [Documentation/](Documentation/README.md).

## Commands

Run from the project root. There is no pytest suite or linter; checks are below and in "Evals".

```bash
./venv/bin/python -m streamlit run streamlit_app.py       # the app
./venv/bin/python scripts/ingest_documents.py <folder>    # add to the archive, then restart the app
./venv/bin/python -c "import app.agents.pipeline"         # cheapest check: does a module import?
```

## Who does what

| Area | Agent | Owns |
|---|---|---|
| Memory and data | `memory-agent` | `app/data/`, `app/ui/sessions.py`, `app/observability.py`, `scripts/` |
| Agent pipeline | `pipeline-agent` | `app/agents/` |
| Imaging | `imaging-agent` | `app/imaging/` |
| UI | `ui-agent` | `app/ui/` except `sessions.py`, `streamlit_app.py`, `.streamlit/`, `static/`, `assets/` |
| Evals | `eval-agent` | `evals/` |

`app/settings.py` is shared: each agent edits only the constants its area uses.
The main session owns everything else. `demo/` is legacy; leave it alone.

### Delegating (main session)

- **Small change or a question:** do it directly. A subagent starts cold and costs more than it saves.
- **Substantial work in one area:** give it to that area's agent. State the goal, the files, any
  decisions already made, and the STATUS.md ID.
- **Work across areas:** settle the interface first (names, types, state fields), then delegate
  the producer before the consumer. Usual order: memory or imaging → pipeline → ui → eval.
- **In parallel** only when the tasks share no files and neither needs the other's result.
- Agents report changes needed outside their area; the main session routes them.

### Finishing a task (everyone)

1. Run a check that exercises the change, and report what was run.
2. If a fact in your section below changed, **rewrite that line in place**. Edit only your own
   section. No dates, no "added X". Most tasks need no edit here.
3. Update your section of STATUS.md, following the rules at its top.
4. Update the matching page in `Documentation/` if it now says something untrue.

Keep this file under 200 lines. Move detail to `Documentation/` and link it.

## Contracts between areas

Changing the left side breaks the right side unless both change together.

| If you change | Also update |
|---|---|
| A graph node (add or rename) | `STEP_LABELS` in `ui/theme.py`; `_step_body` in `ui/chat.py` if it has its own trace |
| A `source` value | `SOURCE_BADGE` and `SOURCE_STEP` in `ui/chat.py`; `SOURCE_NOTES` in `prompts.py` if agent_2 answers from it |
| An `AgentState` field | `initial_state()`, and its call in `ui/chat.py` if the UI supplies it |
| Any prompt text | Bump `PROMPT_VERSION` in `prompts.py` |
| The settings answer format | `REQUIRED_SECTIONS` / `REQUIRED_ROWS` in `guardrails.py` |
| The graph, a guardrail, or `format_history` | `evals/pipeline_copy.py`, a hand-made copy |
| `EMBED_MODEL` | `COLLECTION`, then run `scripts/reembed_archive.py` and recalibrate `RELEVANCE_FLOOR` |
| `chat["image"]` keys | Written by `ui/composer.py` and `ui/chat.py`, read by both |

## Memory and data

- **Agents remember only what is in the browser session.** `ui/sessions.py` keeps each chat in
  `st.session_state` as an `InMemoryChatMessageHistory` of strict Human/AI pairs. UI metadata for
  a turn sits in the AI message's `additional_kwargs`. A page refresh loses it all.
- **Trimmed, never summarised.** `format_history()` gives the model the latest whole turns within
  `HISTORY_MAX_TOKENS`, each answer clipped to `HISTORY_ANSWER_CHARS`. Stored history is untouched.
- **The transcript store is write-only for the app.** `conversation_store.py` records to
  `DATABASE_URL`, or `./conversations.db` without it. Only the export script reads turns back.
  Writes are best effort: a failure is logged and never breaks an answer.
- Tables are made with `create_all`, which never alters an existing table. A new column needs a
  migration for existing databases; `messages.meta` (JSON) avoids one.
- **Archive search is hybrid** (`search.py`): vector hits above `RELEVANCE_FLOOR` plus BM25 hits
  that share a model code (e.g. "a6700"), fused by rank. The BM25 index is built once at graph
  compile, so restart after ingesting.
- **Attached documents are session-only** and never written to Chroma. They apply to every chat in the tab.
- `resources.py` holds the process-wide `st.cache_resource` objects, shared by all users.
- LangSmith tracing (`observability.py`) is optional; without a key its helpers do nothing.
- Detail: [MEMORY_ARCHITECTURE.html](Documentation/Architecture/MEMORY_ARCHITECTURE.html),
  [OBSERVABILITY.md](Documentation/Architecture/OBSERVABILITY.md)

## Agent pipeline

- **The ladder:** triage → attached files → archive → web → refuse. The supervisor grades every
  source, attachments included. The first approved one goes agent_1 (scene brief, never shown)
  → agent_2 (answer) → validate.
- **Photo turns** start at `image_router`: *ask* → vision model, *edit* → analyst then editor,
  *other* → triage and the normal ladder. `image_summarizer` runs first until the photo has a summary.
- **Web search is prefetched** in a thread after triage. Results are read at most once and
  deliberately not cached. Only ddgs runs in the thread; Brave's cloaked `/go/v1/` links are
  followed when the web rung collects it, and a result without a real URL is dropped.
- **Do not set `max_tokens` on the grader.** It counts reasoning tokens, and a cut-off verdict
  comes back empty and reads as a rejection.
- **Untrusted text goes only in the HumanMessage**, inside XML tags: user words, files, web
  results, history. Rules go in the SystemMessage.
- `validate` is deterministic (no model): it redacts secrets, strips links absent from the
  context, and reports format lapses without fixing them. On a web answer it appends a
  numbered Sources list of only the results agent_2 cited (`SOURCES_USED`, which agent_2
  strips from its own output into `state["sources_used"]`).
- No Streamlit in `app/agents/`. The graph has no checkpointer, so state lasts one turn.
- Model names and thresholds live in `app/settings.py`. Prompts are tuned to model and
  temperature; re-check answers if either changes.
- Detail: [ARCHITECTURE.md](Documentation/Architecture/ARCHITECTURE.md),
  [PROMPTS.md](Documentation/Architecture/PROMPTS.md),
  [TECHNICAL_CHALLENGES.md](Documentation/Project-History/TECHNICAL_CHALLENGES.md) (rejected ideas; read before reviving one)

## Imaging

- **Two agents:** the analyst (vision) writes a plan; the editor (text) carries it out with MCP
  tools. The editor sees image ids, never pixels.
- `image_ops.py` is pure functions on RGB float32 arrays in [0, 1], each edit returning
  `(array, label)`. `image_tools_server.py` exposes them over stdio. `image_editing.py` is the client and loop.
- **Images are never overwritten.** Each edit writes `<id>.png` and `<id>.json` (`parent`, `label`)
  in the chat's temp folder. The edits shown to the user come from those sidecars, not from the
  model's claims.
- After a run only the final image is kept. `run_editor` never raises; errors come back in `EditResult`.
- The analyst reads the tool list from the server, so a new tool reaches it with no prompt change.
- `mcp` is pinned below 2.0: 2.x breaks both `FastMCP` and `langchain-mcp-adapters`.
- Detail: [Documentation/Photo-Editing/](Documentation/Photo-Editing/README.md)

## UI

- `streamlit_app.py` only wires the page. The composer is read before history renders, so the
  camera panel can open while agents work.
- All CSS, colours and markup helpers live in `theme.py`; use its palette constants.
- `chat.answer_turn()` runs one turn: builds the state, streams the graph, shows the trace,
  records the turn, then calls `add_turn`.
- **One photo per chat**, locked after its first question. Edits stack from `current_id`; Reset
  points it back to `original_id`.
- The camera panel follows the question, never the answer. Its images are listed in
  `assets/cameras/cameras.json`.
- `ui.caption()` renders raw HTML. Never pass it user or model text.
- Detail: [USAGE.md](Documentation/Getting-Started/USAGE.md),
  [assets/cameras/README.md](assets/cameras/README.md)

## Evals

- `run_golden.py` checks routing on 89 cases, `judge_golden.py` grades those answers with an LLM,
  and `run_image_routing.py` checks photo routing (about 3 minutes).
- `--status` on the first two is free. **Everything else spends Groq quota**, so ask the user
  first and prefer `--ids` or `--limit`.
- `run_golden.py` tests `pipeline_copy.py`, **not the real graph**. Prompts, archive search and
  `RELEVANCE_FLOOR` are imported live; the rest is copied by hand. `run_image_routing.py` uses the real graph.
- `*.jsonl` results are git-ignored and append-only; the last line for an id counts.

## Watch out for

- Never commit or print `.env` or `.streamlit/secrets.toml`.
- `conversations.db` holds real transcripts. To test safely, set
  `CONVERSATION_DB_PATH` to a temp file and `DATABASE_URL=""`.
- `.env`, `venv/`, `conversations.db` and `chroma_langchain_db/` are git-ignored, so a new git
  worktree starts without them, and a deployed copy starts with an empty archive.
