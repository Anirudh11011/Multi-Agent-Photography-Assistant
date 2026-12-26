# Status

What is in progress, open and recently finished. How the app works is in [CLAUDE.md](CLAUDE.md).

**Rules**
- Starting a listed or multi-step task: add a row to "In progress". Small one-off fixes need no entry.
- Finishing: remove the row and the open item, and add one line to the top of "Recently done".
  Keep the 10 newest; git has the rest.
- Found a problem outside your task: add it as an open item under the area that owns it. Don't fix it.
- Edit only the rows and sections you are working on. IDs are never reused: next ID = highest ever used + 1.
- Priority: **P1** data exposure or broken for users · **P2** worth doing next · **P3** someday.

## In progress

| ID | Task | Agent | State / next step |
|---|---|---|---|

## Open

### Memory and data (MEM)

Highest ID used: MEM-9

- **MEM-1 · P1** Secrets inside an uploaded file are stored unredacted in `agent_steps` and sent to
  LangSmith. Scrub in `build_attached_context` and `record_turn`. (TECHNICAL_CHALLENGES §11)
- **MEM-2 · P2** HTML uploads are offered but yield no text: the loader needs `unstructured`, which
  is commented out in `requirements.txt`. The failure is only printed to the console.
- **MEM-3 · P2** Chats are lost on refresh although every turn is in SQL. Needs a persistent user
  key and a reader that rebuilds the history.
- **MEM-4 · P2** Facts from early in a long chat (camera, lens) fall out of the history window.
  Options: a running summary, or pinned facts.
- **MEM-5 · P2** `new_chat()` writes a database row before any question, so empty conversations pile up.
- **MEM-6 · P2** The archive holds 2 chunks locally and none when deployed, so most questions go to
  the web. Ingest real guides, then recalibrate `RELEVANCE_FLOOR`.
- **MEM-7 · P3** `prepare_image` and `extract_chunks` caches have no size limit; uploads stay in RAM until restart.
- **MEM-8 · P3** `./conversations.db` depends on the working directory. Resolve it from the project root.
- **MEM-9 · P3** Re-ingesting an edited file leaves its old chunks behind unless `--reset` is used.

### Agent pipeline (PIPE)

Highest ID used: PIPE-8

- **PIPE-1 · P2** Stream agent_2's tokens so the answer starts appearing sooner. Needs UI work too.
- **PIPE-2 · P2** Screen attached files and web results for prompt injection. (TECHNICAL_CHALLENGES §4, §11)
- **PIPE-3 · P3** Skip the grader when a source has too little text to answer anything.
- **PIPE-4 · P3** `check_format` misses extra text added outside the template.
- **PIPE-5 · P3** Questions answered from the user's own manual are still sent to DuckDuckGo by the
  prefetch. Consider skipping it when files are attached.
- **PIPE-6 · P3** Add an advisory exposure check on the settings given. (TECHNICAL_CHALLENGES §10)
- **PIPE-8 · P2** Brave's cloaked `/go/v1/` links are followed once in `web_search`, but that a plain
  GET redirects was never confirmed live (Brave served a CAPTCHA). If it doesn't, every Brave result is
  dropped and a search can return fewer than `WEB_RESULTS`. Check live; if so, consider passing an
  explicit `backend=` without brave.

### Imaging (IMG)

Highest ID used: IMG-1

- **IMG-1 · P2** Edit folders in the temp directory are never deleted. Design is in
  `Documentation/Photo-Editing/STORAGE.md` §5.

### UI (UI)

Highest ID used: UI-2

- **UI-1 · P3** A manual attached in one chat applies to every chat in the tab. Intended, but
  surprising next to photos, which are per chat. Decide whether to keep it.

### Evals (EVAL)

Highest ID used: EVAL-3

- **EVAL-1 · P2** `pipeline_copy.py` has drifted from the app (no photo branch, no web prefetch; web_search and the Sources guardrails match PIPE-7).
  Best fix: run the golden set on the real `build_graph` and delete the copy.
- **EVAL-2 · P2** All 89 golden results are from prompt version 2026-09-28.1, older than the app's
  2026-12-03.1. Re-run after EVAL-1 (uses Groq quota). 11 cases failed routing checks in the old run.
- **EVAL-3 · P3** Photo routing is tested by a single conversation. Add labelled ambiguous messages.

### Documentation (DOC, main session)

Highest ID used: DOC-1

- **DOC-1 · P3** Outdated references: `vintage_theme.py` and `multi_agent_collection` (SETUP,
  COMPONENTS, USAGE, ARCHITECTURE), and README links to missing `deliverables/` and `documents/`.

## Recently done

- /simplify on the Sources change: Brave links followed only when the web rung is used, on a shared pool; duplicates removed once with `normalise_url`; SOURCES_USED parsing simplified.
- `pipeline_copy.py` synced with PIPE-7 (web_search link resolution, SOURCES_USED guardrails); GRD-005 reference and criterion updated for the cited-only Sources list. (EVAL)
- The agent_2 trace step, and the `agent_steps` saved with the transcript, no longer show the `SOURCES_USED:` machine line: agent_2 strips it into `state["sources_used"]`. (UI-2)
- Web Sources list shows only the results agent_2 cites (`SOURCES_USED`), and every entry is a real link: Brave's cloaked hrefs are resolved or dropped. (PIPE-7)
- Web answers end with a numbered `**Sources**` list built by `validate` from the results; the model no longer writes a source line.
- Triage counts camera gear questions (prices, buying, accessories, specs, care) as `question`, not `outside`; prices only from sources.
- Set up `CLAUDE.md`, this file and the area agents.
