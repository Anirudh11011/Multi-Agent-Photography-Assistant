"""The agent pipeline — an escalation ladder, built as a LangGraph graph.

Every source is graded by the supervisor before it is used, and a failed grade
falls through to the next source:

    triage ─smalltalk | outside→ direct reply, no search
      ↓ settings | question
    attached files  →  supervisor  ─approved→  agent_1 → agent_2 → validate
          ↓ rejected
    archive search  →  supervisor  ─approved→  agent_1 → agent_2 → validate
          ↓ rejected
    web search      →  supervisor  ─approved→  agent_1 → agent_2 → validate
          ↓ rejected
    "I don't have relevant information"

A conversation with a photo attached starts at the image branch. The first turn
with a new photo writes a two-line summary of it, kept on the conversation for
every later turn. The router then decides whether the message is about the photo
at all:

    [image_summarizer, first turn only] → image_router
        ─ask→   image_agent (vision model answers about the photo) → validate
        ─edit→  image_analyst (Agent 1, vision: writes the edit plan)
                  → image_editor (Agent 2: calls the MCP editing tools)
                  → validate
        ─other→ triage → the ladder above (scope check, graded sources, validate)

The web search does not wait for its turn on the ladder. As soon as triage has
classified a turn as settings or question, the search for its standalone question
starts in a background thread, while the attached files and the archive are being
graded. The web rung then only collects the result; a turn approved earlier
discards it unread. See TECHNICAL_CHALLENGES.md §13.

"other" is a message not about the photo ("how do I shoot mountains in the
rain?"). It leaves the image branch and gets the same guardrails as a turn with
no photo; the photo stays attached for the next turn that is about it.

The Auto-improve button enters the edit branch directly (mode "auto_edit"), and
the analyst then decides every edit itself.

Nothing here touches Streamlit; resources.py holds the cached, compiled graph.
"""

import os
import re
import threading
import time
import urllib.error
import urllib.request
import uuid
import warnings
from concurrent.futures import (Future, ThreadPoolExecutor, TimeoutError as FutureTimeout,
                                wait)
from typing import TypedDict
from urllib.parse import parse_qs, urlsplit

from langchain_groq import ChatGroq
from langgraph.graph import StateGraph, START, END

from app.imaging import image_editing as editing
from app.agents import prompts as P
from app.data.search import ArchiveSearch, label as hit_label
from app.agents.guardrails import (append_sources, check_format, normalise_url,
                                   redact_secrets, split_sources_used,
                                   strip_invented_urls)
from app.settings import (
    MODEL_NAME, SUPERVISOR_MODEL, TEMPERATURE, TOP_K, RELEVANCE_FLOOR,
    WEB_RESULTS, WEB_PREFETCH_TIMEOUT, WEB_PREFETCH_WORKERS, WEB_RESOLVE_TIMEOUT,
    REFUSAL, VISION_MODEL, VISION_TEMPERATURE,
    EDITOR_MODEL, EDIT_MAX_STEPS, IMAGE_MAX_EDGE, IMAGE_JPEG_QUALITY,
)

VISION_NOT_CONFIGURED = (
    "Image analysis isn't set up yet: no vision model is configured. Set "
    "`VISION_MODEL` in `app/settings.py` to a model that accepts images."
)


class AgentState(TypedDict):
    user_input: str      # the message exactly as typed
    history: str         # recent turns, formatted by format_history()
    kind: str            # "settings" | "question" | "smalltalk" | "outside"
    question: str        # user_input made standalone by triage; used for search
    attached_context: str
    image_url: str       # data: URL of the attached photo; "" when there is none
    image_exif: str      # shooting settings read from the photo's EXIF, or ""
    image_summary: str   # two-line note of what the photo shows; "" until written
    context: str
    source: str          # "attached" | "retrieved" | "web" | "image" | "none"
    stages: list         # sources still to try, in order
    stage: int           # index of the next source to try
    approved: bool
    verdict: str
    attempts: list       # [(source, verdict), …] across the whole ladder
    web_prefetch: str    # key of this turn's background web search; "" when none
    analysis_1: str
    final_response: str
    sources_used: str | None  # agent_2's SOURCES_USED value; None when it wrote none
    validation: list      # findings from the validate node, shown in the trace
    # Photo editing. edit_dir/edit_source_id name the working image the next edit
    # starts from (the latest edited version); both "" when editing is unavailable.
    mode: str             # "" (typed message) | "auto_edit" (Auto-improve button)
    edit_dir: str
    edit_source_id: str
    image_intent: str     # "ask" | "edit" | "other", set by image_router
    previous_intent: str  # image_intent of the previous turn; "" on the first
    edit_plan: str        # Agent 1's plan, handed to Agent 2
    edited_image_id: str  # the result; "" when nothing was changed
    edit_log: list        # Agent 2's tool calls, for the trace


def initial_state(user_input: str, history: str, attached_context: str,
                  image_url: str = "", image_exif: str = "", *, mode: str = "",
                  edit_dir: str = "", edit_source_id: str = "",
                  image_summary: str = "", previous_intent: str = "") -> AgentState:
    """A fresh state for one turn, with the ladder this turn will climb."""
    # The ladder: attached files first (when present), then archive, then web.
    # It is built on photo turns too: a message the router marks "other" climbs it.
    stages = (["attached"] if attached_context else []) + ["retrieved", "web"]
    return {"user_input": user_input, "history": history,
            "kind": "", "question": user_input,
            "attached_context": attached_context,
            "image_url": image_url, "image_exif": image_exif,
            "image_summary": image_summary, "previous_intent": previous_intent,
            "context": "", "source": "", "stages": stages, "stage": 0,
            "approved": False, "verdict": "", "attempts": [], "web_prefetch": "",
            "analysis_1": "", "final_response": "", "sources_used": None,
            "validation": [],
            "mode": mode, "edit_dir": edit_dir, "edit_source_id": edit_source_id,
            "image_intent": "", "edit_plan": "", "edited_image_id": "",
            "edit_log": []}


def edit_answer(plan: dict, result: "editing.EditResult | None") -> str:
    """What the user reads after an edit, built from what was actually applied."""
    if result is not None and result.error:
        return ("I couldn't edit the photo this time: the editing tools failed "
                f"(`{result.error[:200]}`). Your photo is unchanged.")
    parts = []
    if plan.get("summary"):
        parts.append(plan["summary"])
    edits = result.edits if result else []
    if edits:
        parts.append("**Edits applied**\n" + "\n".join(f"- {e}" for e in edits))
    else:
        parts.append("No edits were applied, so your photo is unchanged.")
    if plan.get("cannot"):
        parts.append(f"**Not possible with the editing tools:** {plan['cannot']}")
    if result and result.notes:
        parts.append(f"_Editor note: {result.notes}_")
    return "\n\n".join(parts)


# Brave cloaks every organic link as "/go/v1/<token>": the token is encrypted and
# only its page script can decode it, so it can only be followed. DuckDuckGo's HTML
# page wraps the site URL in "?uddg=", which decodes locally.
_BRAVE_CLOAK_RE = re.compile(r'^/go/v1/[\w-]{40,}$')
_BRAVE_HOST = "search.brave.com"


def _site_url(url: str) -> str:
    """`url` if it is an absolute http(s) URL with a host, else ""."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    return url if parts.scheme in ("http", "https") and parts.hostname else ""


def _decode_href(href: str) -> str:
    """The site URL an href stands for, when it can be read without a request.
    "" means it must be followed (a Brave cloak) or cannot be recovered at all."""
    href = (href or "").strip()
    if href.startswith("//"):                       # protocol-relative
        href = "https:" + href
    try:
        uddg = parse_qs(urlsplit(href).query).get("uddg")
    except ValueError:
        uddg = None
    if uddg:                                        # DuckDuckGo redirect wrapper
        return _site_url(uddg[0].strip())
    return _site_url(href)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):    # report the 3xx, don't follow it
        return None


# No cookie processor: nothing from the search engine is kept between requests.
_redirect_opener = urllib.request.build_opener(_NoRedirect)
# One pool for every turn's cloaked links, so threads are reused and capped.
_resolve_pool = ThreadPoolExecutor(max_workers=WEB_PREFETCH_WORKERS * WEB_RESULTS,
                                   thread_name_prefix="web-resolve")


def _follow_cloak(href: str) -> str:
    """Ask Brave once where a cloaked link points; "" unless it answers with a
    redirect to an absolute URL off its own host."""
    request = urllib.request.Request(f"https://{_BRAVE_HOST}{href}",
                                     headers={"User-Agent": "Mozilla/5.0"})
    try:
        with _redirect_opener.open(request, timeout=WEB_RESOLVE_TIMEOUT):
            return ""                               # 200: a page, not a redirect
    except urllib.error.HTTPError as exc:
        location = exc.headers.get("Location", "") if 300 <= exc.code < 400 else ""
        exc.close()
    except Exception:                               # timeout, refused, TLS, …
        return ""
    url = _site_url(location.strip())
    return url if url and urlsplit(url).hostname != _BRAVE_HOST else ""


def _resolve_hrefs(hrefs: list[str]) -> list[str]:
    """The site URL for each href, "" where none could be found. Cloaked links are
    followed in parallel, each within WEB_RESOLVE_TIMEOUT."""
    urls = [_decode_href(h) for h in hrefs]
    futures = {_resolve_pool.submit(_follow_cloak, h.strip()): i
               for i, h in enumerate(hrefs)
               if not urls[i] and _BRAVE_CLOAK_RE.match(h.strip())}
    done, not_done = wait(futures, timeout=WEB_RESOLVE_TIMEOUT + 0.5)
    for future in not_done:
        future.cancel()                             # not started yet: skip it
    for future in done:
        urls[futures[future]] = future.result()
    return urls


def _ddgs_search(query: str) -> list[dict] | str:
    """The raw ddgs results, or a __SEARCH_FAILED__ string. No link is followed
    here, so a search the turn ends up discarding costs no extra requests."""
    try:
        from ddgs import DDGS
        return list(DDGS().text(query, max_results=WEB_RESULTS) or [])
    except Exception as exc:                       # offline, rate-limited, blocked
        return f"__SEARCH_FAILED__ {exc}"


def _format_results(results: list[dict] | str) -> str:
    """The context block for raw results. Every result reaches the grader with a
    unique, absolute site URL or not at all, so an answer can never rest on a
    source the reader cannot open. Results are numbered ([web result 1: …]) so
    agent_2 can name the ones it used (SOURCES_USED)."""
    if isinstance(results, str):
        return results
    urls = _resolve_hrefs([r.get("href") or "" for r in results])
    blocks, seen = [], set()
    for r, url in zip(results, urls):
        key = normalise_url(url) if url else ""
        if not key or key in seen:
            continue
        seen.add(key)
        title = (r.get("title") or "").strip()[:120]
        blocks.append(f"[web result {len(blocks) + 1}: {title}]\n{url}\n"
                      f"{(r.get('body') or '').strip()}")
    if not blocks:
        return "__SEARCH_FAILED__ No results found."
    return "\n\n".join(blocks)


def web_search(query: str) -> str:
    """Search the web with ddgs (no API key, no account) and format the results."""
    return _format_results(_ddgs_search(query))


# ── Web search prefetch ──────────────────────────────────────
# Searches in flight, by key. Only the key goes into AgentState, so the state stays
# plain data. One pool and one table for the whole process: the compiled graph is
# shared by every session. Deliberately not a cache: a result is read at most once,
# by the turn that started it, and then dropped.
_prefetch_pool = ThreadPoolExecutor(max_workers=WEB_PREFETCH_WORKERS,
                                    thread_name_prefix="web-prefetch")
_prefetched: dict[str, tuple[Future, float]] = {}
_prefetch_lock = threading.Lock()


def start_web_prefetch(query: str) -> str:
    """Start searching for `query` in the background; returns the key to collect it."""
    key = uuid.uuid4().hex
    now = time.monotonic()
    with _prefetch_lock:
        # A turn that crashed between triage and the ladder never collects its
        # search; drop anything far older than any turn could still be waiting.
        for stale in [k for k, (_, t) in _prefetched.items()
                      if now - t > 4 * WEB_PREFETCH_TIMEOUT]:
            del _prefetched[stale]
        _prefetched[key] = (_prefetch_pool.submit(_ddgs_search, query), now)
    return key


def collect_web_prefetch(key: str, query: str) -> str:
    """The prefetched result for `key`, waiting up to WEB_PREFETCH_TIMEOUT, with
    its cloaked links followed now that the turn needs it.

    No prefetch under that key (not started, or already swept) → search now.
    """
    with _prefetch_lock:
        entry = _prefetched.pop(key, None) if key else None
    if entry is None:
        return web_search(query)
    try:
        return _format_results(entry[0].result(timeout=WEB_PREFETCH_TIMEOUT))
    except FutureTimeout:
        return f"__SEARCH_FAILED__ timed out after {WEB_PREFETCH_TIMEOUT}s"


def discard_web_prefetch(key: str) -> None:
    """Forget a search the turn no longer needs. It finishes in the background and
    its result is dropped unread: never shown, never sent to a model, never stored."""
    if key:
        with _prefetch_lock:
            _prefetched.pop(key, None)


def build_graph(vector_store):
    """Compile the ladder over the given vector store."""
    # Hybrid archive search: vector hits plus BM25 keyword hits. The keyword index
    # is read from the store now, once, while the graph is compiled.
    archive = ArchiveSearch(vector_store)
    llm = ChatGroq(model=MODEL_NAME, api_key=os.getenv("GROQ_API_KEY"),
                   temperature=TEMPERATURE)
    # No max_tokens: the cap counts this model's reasoning tokens, and a verdict
    # truncated to an empty string reads as a rejection. The prompt bounds the
    # visible output to one line, which is bound enough.
    grader_llm = ChatGroq(model=SUPERVISOR_MODEL, api_key=os.getenv("GROQ_API_KEY"),
                          temperature=0)

    # Built only when the placeholder has been replaced, so a missing model name
    # shows up as a clear message on an image turn instead of an API error.
    vision_llm = (None if VISION_MODEL.startswith("REPLACE_") else
                  ChatGroq(model=VISION_MODEL, api_key=os.getenv("GROQ_API_KEY"),
                           temperature=VISION_TEMPERATURE))
    # Agent 2 only maps a written plan onto tool calls: temperature 0.
    editor_llm = ChatGroq(model=EDITOR_MODEL, api_key=os.getenv("GROQ_API_KEY"),
                          temperature=0)

    def image_summarizer(state: AgentState) -> AgentState:
        """Note what the photo shows, once per photo. The caller keeps the note on the
        conversation, so the router can recognise the photo after the topic drifts."""
        if vision_llm is None:
            return state
        try:
            reply = vision_llm.invoke(P.image_summary_messages(
                state["image_url"], state.get("image_exif") or "")).content
            state["image_summary"] = P.parse_image_summary(reply)
        except Exception:
            # A missing note only makes routing rely on the history; never fail the turn.
            state["image_summary"] = ""
        return state

    def image_router(state: AgentState) -> AgentState:
        """About the photo (ask), an edit, or something else? Auto-improve is always an edit."""
        if state.get("mode") == "auto_edit":
            state["image_intent"] = "edit"
            return state
        reply = grader_llm.invoke(P.image_router_messages(
            state["user_input"], state.get("history") or "",
            state.get("image_summary") or "", state.get("previous_intent") or "")).content
        intent = P.parse_image_route(reply)
        if intent == "edit" and not state.get("edit_source_id"):
            intent = "ask"                           # no working copy: cannot edit
        state["image_intent"] = intent
        return state

    def image_analyst(state: AgentState) -> AgentState:
        """Agent 1: look at the current version of the photo and write the edit plan."""
        state["kind"], state["source"] = "edit", "edit"
        if vision_llm is None:
            state["final_response"] = VISION_NOT_CONFIGURED
            return state
        folder, image_id = state["edit_dir"], state["edit_source_id"]
        try:
            tools = editing.tool_catalog()
        except Exception as exc:
            state["final_response"] = edit_answer({}, editing.EditResult(
                image_id=image_id, error=f"{type(exc).__name__}: {exc}"))
            return state
        state["edit_plan"] = vision_llm.invoke(P.edit_plan_messages(
            mode="auto" if state.get("mode") == "auto_edit" else "requested",
            message=state["user_input"], history=state.get("history") or "",
            image_url=editing.data_url(folder, image_id, IMAGE_MAX_EDGE,
                                       IMAGE_JPEG_QUALITY),
            exif=state.get("image_exif") or "",
            stats=editing.measure(folder, image_id), tools=tools,
        )).content
        plan = P.parse_edit_plan(state["edit_plan"])
        if not plan["has_edits"]:
            # Nothing to do (or nothing possible): answer now, skip the editor.
            state["final_response"] = edit_answer(plan, None)
        return state

    def image_editor(state: AgentState) -> AgentState:
        """Agent 2: carry out the plan with the MCP editing tools."""
        result = editing.run_editor(editor_llm, state["edit_plan"], state["edit_dir"],
                                    state["edit_source_id"], EDIT_MAX_STEPS)
        if result.image_id != state["edit_source_id"]:
            state["edited_image_id"] = result.image_id
        state["edit_log"] = result.calls or ([result.error] if result.error else [])
        state["final_response"] = edit_answer(P.parse_edit_plan(state["edit_plan"]),
                                              result)
        return state

    def image_agent(state: AgentState) -> AgentState:
        """The vision model looks at the attached photo and writes the answer."""
        state["kind"], state["source"] = "image", "image"
        # The user's documents, if any, ground camera-specific control names, and
        # validate() checks links in the answer against them.
        state["context"] = (state.get("attached_context") or "").strip()
        if vision_llm is None:
            state["final_response"] = VISION_NOT_CONFIGURED
            return state
        state["final_response"] = vision_llm.invoke(P.image_messages(
            message=state["user_input"], history=state.get("history") or "",
            image_url=state["image_url"], exif=state.get("image_exif") or "",
            context=state["context"],
        )).content
        return state

    def triage(state: AgentState) -> AgentState:
        """Classify the request and make it standalone, before any source is searched."""
        reply = grader_llm.invoke(
            P.triage_messages(state["user_input"], state.get("history") or "")
        ).content.strip()
        state["kind"], state["question"] = P.parse_triage(reply, state["user_input"])
        # Only these two kinds climb the ladder; smalltalk and outside never search.
        # Started now so the search runs while earlier rungs are graded.
        if state["kind"] in ("settings", "question"):
            state["web_prefetch"] = start_web_prefetch(state["question"])
        return state

    def redirect(state: AgentState) -> AgentState:
        """Small talk or clearly not photography — reply directly, search nothing."""
        if state["kind"] == "smalltalk":
            state["final_response"], state["source"] = P.SMALLTALK_REPLY, "smalltalk"
        else:
            state["final_response"], state["source"] = P.OUTSIDE_SCOPE_REPLY, "outside"
        return state

    def gather_context(state: AgentState) -> AgentState:
        """Load the next source on the ladder: attached → archive → web."""
        stages, idx = state["stages"], state["stage"]
        if idx >= len(stages):
            state["source"], state["context"] = "none", ""
            return state

        src = stages[idx]
        state["stage"] = idx + 1
        state["source"] = src

        if src == "attached":
            state["context"] = (state.get("attached_context") or "").strip()

        elif src == "retrieved":
            # Vector hits at or above the floor, plus keyword hits on a model code,
            # fused by rank (data/search.py). A cosine score can fall below 0 for
            # unrelated text; silence LangChain's range warning about it.
            with warnings.catch_warnings():
                warnings.filterwarnings("ignore", message="Relevance scores must be")
                hits = archive.search(state["question"], k=TOP_K, floor=RELEVANCE_FLOOR)
            state["context"] = "\n\n".join(
                f"[{hit_label(h)}]\n{h.doc.page_content}" for h in hits
            )

        else:  # web: collect the search triage started
            state["context"] = collect_web_prefetch(state.get("web_prefetch") or "",
                                                    state["question"])
            state["web_prefetch"] = ""

        return state

    def supervisor(state: AgentState) -> AgentState:
        """Grade the current source. Every source is graded, attachments included."""
        context, src = state["context"], state["source"]
        attempts = list(state.get("attempts") or [])

        if not context.strip():
            state["approved"] = False
            state["verdict"] = {
                "attached": "The attached files yielded no usable text.",
                "retrieved": "Nothing in the archive scored above the relevance floor "
                             "or matched a model code in the question.",
                "web": "The web search returned nothing.",
                "none": "No sources left to try.",
            }.get(src, "No context available.")
        elif context.startswith("__SEARCH_FAILED__"):
            state["approved"] = False
            state["verdict"] = f"Web search unavailable: {context[18:].strip()}"
        else:
            verdict = grader_llm.invoke(
                P.supervisor_messages(state["question"], context)
            ).content.strip()
            # Only the first word routes; the rest is shown in the trace panel. An
            # empty reply means the token cap swallowed the line, so fall through
            # to the next source rather than silently reading it as a rejection.
            if not verdict:
                state["verdict"] = "The grader returned nothing; trying the next source."
                state["approved"] = False
            else:
                state["verdict"] = verdict
                state["approved"] = verdict.upper().lstrip("*# ").startswith("YES")

        attempts.append((src, state["verdict"]))
        state["attempts"] = attempts
        return state

    def refuse(state: AgentState) -> AgentState:
        state["final_response"] = REFUSAL
        state["source"] = "none"
        return state

    def agent_1(state: AgentState) -> AgentState:
        """Scene brief for the answer writer. Never shown to the user."""
        # Approved before the web rung: the background search is not needed.
        discard_web_prefetch(state.get("web_prefetch") or "")
        state["web_prefetch"] = ""
        state["analysis_1"] = llm.invoke(
            P.scene_messages(state["question"], state["context"])
        ).content
        return state

    def agent_2(state: AgentState) -> AgentState:
        """The answer the reader sees, in the format for this kind of request."""
        draft = llm.invoke(P.answer_messages(
            kind=state["kind"], source=state["source"], context=state["context"],
            brief=state["analysis_1"], history=state.get("history") or "",
            message=state["user_input"], question=state["question"],
        )).content
        # The SOURCES_USED line is for validate only: taken out here, so no later
        # reader (trace, transcript, evals) ever sees it.
        state["final_response"], state["sources_used"] = split_sources_used(draft)
        return state

    def validate(state: AgentState) -> AgentState:
        """Deterministic guardrail on the answer — no model, no added latency.

        Credentials and invented links are repaired in place, because both are
        things the reader must never see. A web answer gets its numbered Sources
        list here, built from the results rather than written by the model. A format lapse is only reported: it
        cannot be fixed without another generation, and the answer is still
        useful without the missing heading.
        """
        answer = state["final_response"]
        findings: list[str] = []

        answer, secrets = redact_secrets(answer)
        if secrets:
            findings.append("redacted " + ", ".join(secrets))

        answer, invented = strip_invented_urls(answer, state.get("context") or "")
        if invented:
            findings.append(f"removed {len(invented)} fabricated link(s): "
                            + ", ".join(invented))

        # Only settings answers have a fixed template; questions are free-form.
        if state.get("kind") == "settings":
            findings.extend(check_format(answer))

        # The model writes no sources, only a SOURCES_USED line naming the results it
        # drew on (taken out by agent_2); the list is built from those results.
        if state.get("source") == "web":
            answer, notes = append_sources(answer, state.get("context") or "",
                                           state.get("sources_used"))
            findings.extend(notes)

        state["final_response"] = answer
        state["validation"] = findings
        return state

    def route_start(state: AgentState) -> str:
        """A turn with a photo attached starts at the image branch; a photo with no
        summary yet is summarised first."""
        if not state.get("image_url"):
            return "triage"
        return "image_router" if state.get("image_summary") else "image_summarizer"

    def route_after_image_router(state: AgentState) -> str:
        """Edit → the editor; about the photo → the vision model; anything else →
        triage, so it gets the same scope check, graded sources and refusal as a
        turn with no photo."""
        return {"edit": "image_analyst", "other": "triage"}.get(
            state["image_intent"], "image_agent")

    def route_after_analyst(state: AgentState) -> str:
        """A plan with edits goes to the editor; no plan (or an error) is answered now."""
        return "validate" if state.get("final_response") else "image_editor"

    def route_after_triage(state: AgentState) -> str:
        return "redirect" if state["kind"] in ("smalltalk", "outside") else "gather_context"

    def route_after_supervisor(state: AgentState) -> str:
        """Approved → answer. Rejected → next source. Out of sources → refuse."""
        if state["approved"]:
            return "agent_1"
        return "gather_context" if state["stage"] < len(state["stages"]) else "refuse"

    builder = StateGraph(AgentState)
    builder.add_node("triage", triage)
    builder.add_node("redirect", redirect)
    builder.add_node("gather_context", gather_context)
    builder.add_node("supervisor", supervisor)
    builder.add_node("refuse", refuse)
    builder.add_node("agent_1", agent_1)
    builder.add_node("agent_2", agent_2)
    builder.add_node("validate", validate)
    builder.add_node("image_agent", image_agent)
    builder.add_node("image_summarizer", image_summarizer)
    builder.add_node("image_router", image_router)
    builder.add_node("image_analyst", image_analyst)
    builder.add_node("image_editor", image_editor)

    builder.add_conditional_edges(START, route_start,
                                  {"image_summarizer": "image_summarizer",
                                   "image_router": "image_router", "triage": "triage"})
    builder.add_edge("image_summarizer", "image_router")
    builder.add_conditional_edges("image_router", route_after_image_router,
                                  {"image_analyst": "image_analyst",
                                   "image_agent": "image_agent",
                                   "triage": "triage"})
    builder.add_conditional_edges("image_analyst", route_after_analyst,
                                  {"image_editor": "image_editor",
                                   "validate": "validate"})
    builder.add_edge("image_editor", "validate")
    builder.add_edge("image_agent", "validate")
    builder.add_conditional_edges("triage", route_after_triage,
                                  {"redirect": "redirect",
                                   "gather_context": "gather_context"})
    builder.add_edge("redirect", END)
    builder.add_edge("gather_context", "supervisor")
    builder.add_conditional_edges("supervisor", route_after_supervisor,
                                  {"agent_1": "agent_1", "refuse": "refuse",
                                   "gather_context": "gather_context"})
    builder.add_edge("refuse", END)
    builder.add_edge("agent_1", "agent_2")
    builder.add_edge("agent_2", "validate")
    builder.add_edge("validate", END)
    return builder.compile()
