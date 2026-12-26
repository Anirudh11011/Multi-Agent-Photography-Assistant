# System Architecture

## High-Level Flow

```
Documents in documents/
    ↓  (offline, via ingest_documents.py)
ChromaDB
    │
    │            ┌──────────────── Files attached in the sidebar (session only)
    │            │
User Input ──→ [triage]  small model: request kind + standalone question
                   ↓        ↘ smalltalk / outside → direct reply, no search
                   ↓ settings | question
                 ──┴──→ [gather_context]  loads ONE source per pass
                            ↓
                      [supervisor]  LLM grades: does this answer the question?
                        ↓        ↓
                 approved      rejected → back to gather_context (next rung)
                        ↓                 …or refuse when rungs run out
                  [Agent 1: Scene brief]  context + standalone question
                        ↓
                  [Agent 2: Answer]       context + brief + history + message
                        ↓
                  [validate]              links, credentials, format (no LLM)
                        ↓
                    User Output
```

Every prompt is a system message plus a tagged user message, defined in `prompts.py`.
See [PROMPTS.md](PROMPTS.md) for how they are written.

There are three pipelines in the project:

- **Ingestion (offline)** — `ingest_documents.py` reads a folder, chunks the text,
  embeds it, and writes it to ChromaDB tagged `type: "ingested_document"`.
- **Query (online, primary)** — `streamlit_app.py` runs the escalation ladder above.
- **Query (legacy)** — `multiagent_chatbot.py`, the original terminal chatbot. It runs
  an older, simpler flow: fixed linear chain, no supervisor gate, no relevance floor,
  no web fallback. It is **not** kept in sync with the app; see "Legacy CLI" below.

Ingestion and query share the collection name, persist directory, and embedding model.
Those three must stay in sync or retrieval silently returns nothing.

---

## The Escalation Ladder

This is the core design. Rather than one retrieval feeding a fixed chain, context is
gathered **one source at a time**, and each source must pass a supervisor grade before
it is allowed to produce an answer.

| Rung | Source | When it is tried |
|---|---|---|
| 1 | `attached` | Only when files are attached in the sidebar |
| 2 | `retrieved` | Always (rung 1 rejected, or no files attached) |
| 3 | `web` | Both previous rungs rejected |
| — | refuse | All rungs exhausted |

The ladder is built per query in `streamlit_app.py`:

```python
stages = (["attached"] if attached_context else []) + ["retrieved", "web"]
```

### Why attachments are graded too

An earlier version trusted attached files outright and skipped the supervisor. That
was wrong: a user can attach a document about one camera and then ask about another.
Grading attachments means an off-target file falls through to the archive and then the
web, instead of the agents being forced to answer from material that doesn't fit.

Verified example — a file about the Fujifilm X-T5 attached, question asked about the
Nikon Z9 battery:

```
attached:  NO - the passage discusses the Fujifilm X-T5 and contains no
                information about the Nikon Z9's battery life
retrieved: Nothing in the archive scored above the relevance floor.
web:       YES - the passages give explicit battery life figures
→ answered from the web
```

### The loop in LangGraph terms

`supervisor` has conditional edges pointing back at `gather_context`, which makes the
graph a genuine cycle rather than a chain:

```python
def route_after_supervisor(state):
    if state["approved"]:
        return "agent_1"
    return "gather_context" if state["stage"] < len(state["stages"]) else "refuse"
```

`state["stage"]` is the index of the next rung, incremented by `gather_context` each
pass, which is what terminates the loop.

---

## Component Breakdown

### 0. **triage** (intake)
- **Role**: Sorts the message into `settings`, `question`, `smalltalk` or `outside`, and
  rewrites follow-ups ("what about at night?") as a standalone question using the last
  3 turns
- **Calls the LLM**: gpt-oss-20b at temperature 0, one call per turn
- `smalltalk` and `outside` go to `redirect`, which replies with a fixed message and
  searches nothing. The other two continue to the ladder
- The standalone question, not the raw message, is what gets retrieved, searched and graded

### 1. **gather_context**
- **Role**: Load the next rung's material into `state["context"]`
- **Does NOT call the LLM**
- **Per rung**:
  - `attached` — the pre-ranked text of the sidebar files
  - `retrieved` — `similarity_search_with_relevance_scores(k=4)` filtered to
    `type="ingested_document"`, keeping only chunks at or above `RELEVANCE_FLOOR`
  - `web` — a DuckDuckGo search via `ddgs`, top 5 results as title/URL/snippet

The metadata filter matters. The collection also holds past user inputs and past agent
outputs from the legacy CLI; without it, the "reference documents" block would fill up
with the chatbot's own previous chatter instead of your manuals.

### 2. **supervisor**
- **Role**: The gate. Decides whether the current context actually answers the question
- **Calls the LLM** (one call per rung attempted)
- Short-circuits without an LLM call when the context is empty, when the relevance
  floor rejected everything, or when the web search failed
- **Output**: `approved` (bool), `verdict` (the model's one-line reason), and an entry
  appended to `attempts`

```python
verdict = grader_llm.invoke(
    P.supervisor_messages(state["question"], context)   # SUPERVISOR_SYSTEM in prompts.py
).content.strip()
```

Unlike the legacy CLI's supervisor — which was a retrieval step with a misleading name —
this one is a real router. It calls the LLM and it decides where the graph goes next.

### 3. **Agent 1: Scene brief**
- **Role**: Internal brief on light, motion, depth and tricky tones, plus a safety line
  when the scene can hurt eyes or camera. Never shown to the user
- **Sees**: approved `context` + standalone `question`
- **Output**: `analysis_1`

### 4. **Agent 2: Answer**
- **Role**: Writes the answer the user reads, adapting depth to beginner or expert
  signals in the message
- **Sees**: approved `context` + a note naming the source rung + `analysis_1` + recent
  history + the message as typed (+ the standalone question if different)
- **Format**: the four-section settings template for `settings`; free-form for `question`
- **Output**: `final_response`

### 5. **validate**
- Deterministic checks: redacts credential-shaped strings, strips URLs not present in
  the context, and (for `settings` answers only) checks the four-section format
- For a web answer, removes any source line the model wrote, then appends a numbered
  `**Sources**` list of only the cited results, renumbered 1..n, each a `[title](url)`
  link built from the results (`append_sources`). The citations come from
  `state["sources_used"]`: agent_2 takes its `SOURCES_USED: 1, 3` line out of its own
  draft, so the trace and transcript never show it. A missing or unreadable line lists
  every result and adds a finding; `none` lists nothing

### 6. **redirect**
- Fixed reply for `smalltalk` or `outside`; `source` is set to the same value

### 7. **refuse**
- Sets `final_response` to the standard refusal and `source` to `"none"`
- Reached only when every rung has been tried and rejected

---

## Data Flow

### State Management (AgentState)

```python
class AgentState(TypedDict):
    user_input: str        # the message exactly as typed
    history: str           # recent whole turns within HISTORY_MAX_TOKENS (sessions.format_history)
    kind: str              # "settings" | "question" | "smalltalk" | "outside"
    question: str          # standalone rewrite, used for search and grading
    attached_context: str  # pre-ranked text from sidebar files, "" if none
    context: str           # the current rung's material
    source: str            # "attached" | "retrieved" | "web" | "none"
    stages: list           # the ladder for this query
    stage: int             # index of the next rung to try
    approved: bool         # supervisor's decision on the current rung
    verdict: str           # supervisor's one-line reason
    attempts: list         # [(source, verdict), …] across the whole ladder
    analysis_1: str
    final_response: str
    validation: list       # findings from validate
```

### What each node actually receives

| Node | LLM call | Prompt contents |
|---|---|---|
| triage | yes | history + message |
| redirect | no | — |
| gather_context | no | — (retrieval / search only) |
| supervisor | yes¹ | standalone question + current context |
| agent_1 | yes | context + standalone question |
| agent_2 | yes | context + source note + analysis_1 + history + message |
| validate | no | — |
| refuse | no | — |

¹ Skipped when the context is empty or the search failed — those are rejected without
spending a call.

**LLM calls per query**: 4 for an answer from the first rung (triage, supervisor,
agent_1, agent_2), +1 per extra rung attempted. Small talk and off-topic messages cost 1
(triage only). A refusal after an empty archive and a failed search costs 1.

### Vector Database (ChromaDB)

One collection, `multi_agent_collection`, partitioned by the `type` metadata field:

| `type` value | Written by | Read back? |
|---|---|---|
| `ingested_document` | `ingest_documents.py` | **Yes** — this is what rung 2 retrieves |
| `user_input` | legacy CLI only | No |
| `agent1_analysis` | legacy CLI only | No |
| `agent2_analysis` | legacy CLI only | No |

Persisted to `./chroma_langchain_db/`.

> **Changed behaviour:** the Streamlit app does **not** write anything back to the
> collection — not your questions, not the agents' output. The database only grows when
> you run `ingest_documents.py`. The legacy CLI still writes on every turn, which is
> where the existing `user_input` / `agent*_analysis` entries came from.
>
> Attached files are also never written to the collection. They are parsed, ranked, and
> used in memory for that session only.

### LangGraph Graph

```python
builder.add_edge(START, "triage")
builder.add_conditional_edges("triage", route_after_triage,
                              {"redirect": "redirect", "gather_context": "gather_context"})
builder.add_edge("redirect", END)
builder.add_edge("gather_context", "supervisor")
builder.add_conditional_edges("supervisor", route_after_supervisor,
                              {"agent_1": "agent_1", "refuse": "refuse",
                               "gather_context": "gather_context"})
builder.add_edge("refuse", END)
builder.add_edge("agent_1", "agent_2")
builder.add_edge("agent_2", "validate")
builder.add_edge("validate", END)
```

The `supervisor → gather_context` edge is the cycle. Maximum three passes, well inside
LangGraph's default recursion limit of 25.

---

## Retrieval Behavior

### How a query finds documents

Retrieval is **hybrid**: vector search and BM25 keyword search run side by side
(`app/data/search.py`, `ArchiveSearch`).

1. **Vector search.** The query is embedded with `BAAI/bge-small-en-v1.5` (384
   dimensions). The 12 nearest chunks (`k × 3`) come back with their cosine
   similarity. Anything below `RELEVANCE_FLOOR` is dropped.
2. **Keyword search.** BM25 scores the query's terms against an in-memory index of
   every ingested chunk. The index is built from Chroma's stored text when the graph
   is compiled.
3. **The floor still decides what counts.** A keyword-only hit is kept only if it
   shares a **model code** with the question: letters and digits together, such as
   `a6700`, `r5` or `xt5`. Lens and exposure values like `50mm`, `f/2.8` and `iso800`
   don't count. A match on ordinary words (`camera`, `settings`) can reorder hits but
   never adds one. Otherwise nearly every question would match something, and the
   floor would stop saving grader calls.
4. **Reciprocal Rank Fusion.** The two ranked lists are merged by rank,
   `1 / (60 + rank)`, so the vector and BM25 scores never have to be compared. The
   top `k=4` are kept.

Each hit's header in the context shows why it was found:
`[built-in guide · relevance 0.75 · keywords: a7, iv, sony]`.

**Why keyword search:** embedding models treat model codes as near-synonyms.
Measured on the archive, *"R5 white balance"* scores only 0.61 against the Canon R5
guide, below the floor. BM25 matches the literal `r5`, so the turn is answered from
the guide instead of falling through to the web.

### The relevance floor

`RELEVANCE_FLOOR = 0.72`. The collection uses cosine distance
(`hnsw:space: cosine`), so a relevance score is the cosine similarity. Measured
against the project's two-chunk corpus with `bge-small-en-v1.5`:

| Query | Top vector scores | Result |
|---|---|---|
| "Sony A7 IV landscape settings" | 0.747, 0.729 | 2 hits |
| "Canon R5 mountain landscape" | 0.821, 0.669 | 1 hit |
| "R5 white balance" | 0.609 | 1 hit, through the `r5` keyword |
| "best shutter speed for a waterfall" | 0.704 | miss |
| "Nikon Z9 autofocus menu" | 0.655 | miss (`z9` is not in the corpus) |
| "how do I bake sourdough bread" | 0.467 | miss |

bge scores sit high and close together. Unrelated text still scores about 0.45, so
the old MiniLM floor of 0.25 would let everything through. The gap between a
matching guide (≥ 0.73) and the nearest miss (0.70) is narrow. That is part of why
keyword search was added next to it.

> **This number is corpus-specific.** It was calibrated against a two-chunk corpus.
> Re-check it after ingesting a substantially larger corpus, or after changing
> `EMBED_MODEL`.

### Two gates, not one

The floor and the supervisor catch different failures, which is why both exist:

| Failure | Caught by | Example |
|---|---|---|
| Question is off-topic entirely | Relevance floor | "How do I bake sourdough bread?" — rejected in ~0.1s, no LLM call |
| Question is on-topic but the answer isn't in the text | Supervisor | "Exact battery life of the Sony A7 IV?" — the A7 IV chunk scored 0.41 and passed the floor, but the supervisor replied *"NO - The passage does not provide any information about the Sony A7 IV's battery life"* |

The second row is the important one. A threshold alone would have passed that chunk
through and the chain would have invented a battery figure.

### Slot competition

A real camera manual is hundreds of pages, so it becomes hundreds of chunks. With
`k=4`, a mixed-intent query (a scene *and* a camera model) has only four slots, and
several near-identical chunks from one large document can fill all four. Options if
this becomes a problem — raising `k`, retrieving twice with category filters, or
smaller chunks — are covered in `USAGE.md` → "Tuning Retrieval".

---

## Web Search Fallback

- **Engine**: DuckDuckGo via the `ddgs` package — no API key, no account, free
- **Depth**: `WEB_RESULTS = 5`, formatted as `[web result N: title] / URL / snippet`
- **Every result has a real URL or is dropped.** Brave (one of the engines ddgs's
  `auto` backend rotates through) cloaks links as `/go/v1/<token>`, encrypted and only
  decodable by its page script, so each one is followed once (no cookies,
  `WEB_RESOLVE_TIMEOUT` per request, in parallel on a shared pool). This happens only
  when the web rung collects the prefetch, so a discarded search sends no extra requests.
  DuckDuckGo `?uddg=` wrappers are decoded locally. A result still without an absolute
  http(s) URL never reaches the grader; if none are left, the search counts as failed
- **Graded like any other rung** — search results are not trusted automatically
- **Failure handling**: network errors, rate limits, and blocks are caught and surface
  in the trace as "Web search unavailable: …", which the supervisor treats as a
  rejection rather than crashing the run

DuckDuckGo rate-limits heavy use. A blocked search degrades to a refusal, not an error.

### Legacy CLI

`multiagent_chatbot.py` predates all of this. It runs
`START → supervisor → agent_1 → agent_2 → response_generator → END` with unconditional
edges, retrieves `k=4` with no relevance floor and no grading, has no web fallback, and
writes every turn back into the collection. It shares only the collection, persist
directory, and embedding model with the app. **Prompts and behaviour are duplicated
between the two files** — editing one does not change the other.

---

## Embedding Model

- **Model**: `BAAI/bge-small-en-v1.5` (~67 MB, downloaded once into `.cache/fastembed/`)
- **Dimensions**: 384
- **Purpose**: Ingestion, query retrieval, and in-memory ranking of attached files
- **Provided by**: [fastembed](https://github.com/qdrant/fastembed) on ONNX Runtime,
  wrapped as a LangChain `Embeddings` in `app/data/embeddings.py`. **No PyTorch.**
- **Collection**: `guides_bge_small_en_v1_5`, cosine distance. The model is in the
  name, so a model change creates a new collection.
  `scripts/reembed_archive.py` copies the chunks across from the stored text.
- **Important**: ingestion and query must use the *same* model, or the vectors are not
  comparable and retrieval returns noise
- Loaded once per Streamlit server via `@st.cache_resource`, not per query

---

## LLM Backend

- **Provider**: Groq API
- **Models**: `openai/gpt-oss-120b` for agent_1 and agent_2 at temperature 0.3;
  `openai/gpt-oss-20b` for triage and supervisor at temperature 0 (constants at the top
  of `streamlit_app.py`)
- **Authentication**: API key from `.env`; the app stops with a clear message if missing

---

## Attached-File Handling

Files dropped in the sidebar are handled entirely in memory:

1. Written to a temporary file so the LangChain loaders can parse them, then deleted
2. Split with the same 1000/150 splitter used by ingestion
3. If the total fits `MAX_CONTEXT_CHARS` (12000), all of it is used
4. Otherwise chunks are embedded and cosine-ranked against the question, and the top
   `MAX_ATTACHED_CHUNKS` (12) are taken within the character budget

Parsing is cached on file content, so re-asking against the same attachments does not
re-parse them.

---

## Performance Characteristics

Measured on the project's own corpus, Groq `openai/gpt-oss-120b`:

| Path | Time | LLM calls |
|---|---|---|
| Archive hit (approved on rung 2) | ~11 s | 4 |
| Full escalation to web | ~45 s | 6 |
| Off-topic refusal (floor rejects, search returns nothing) | ~0.1 s | 0 |

Response time is dominated by the sequential Groq calls. The escalation ladder trades
latency for correctness: a wrong-source answer is avoided at the cost of one extra
supervisor call per rung.

---

## Sequential vs Parallel Processing

Execution is **sequential**. Agent 2 depends on Agent 1's output, so those two cannot
be parallelized as written, and the ladder is inherently ordered — each rung is only
tried because the previous one was rejected. Retrieval happens once per rung and is
shared by both agents, which keeps their reference material identical.
