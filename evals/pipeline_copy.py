"""A copy of the pipeline in app/, with the UI left out, for testing.

Everything below is copied from the app (settings.py, guardrails.py, pipeline.py, sessions.py): the fixed settings, the output
checks, the graph and format_history. The only changes are that the Streamlit
caching decorators are gone and the graph takes the vector store as an argument.
Prompts are NOT copied; they are imported from app/agents/prompts.py, so prompt edits reach
the tests on their own.

This is a copy, so it does not follow the app. If you change the graph, a setting
or a check in app/, make the same change here, or the tests will be
measuring an older pipeline than the one users get.

Copied on 2026-12-25, at PROMPT_VERSION 2026-12-25.3 (web_search, sources guardrails).
"""

import os
import re
import urllib.error
import urllib.request
import warnings
from concurrent.futures import ThreadPoolExecutor, wait
from typing import TypedDict
from urllib.parse import parse_qs, urlsplit

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.messages.utils import count_tokens_approximately, trim_messages
from langchain_groq import ChatGroq
from langgraph.graph import StateGraph, START, END

from app.agents import prompts as P
# Imported, not copied, like the prompts: retrieval must match the app's archive.
from app.data.search import ArchiveSearch, label as hit_label
from app.settings import RELEVANCE_FLOOR

# ── Fixed settings ───────────────────────────────────────────
MODEL_NAME = "openai/gpt-oss-120b"
# The supervisor only emits one line of YES/NO, so it runs on a smaller model at
# temperature 0 — a routing gate should not be a sampled generation.
SUPERVISOR_MODEL = "openai/gpt-oss-20b"
# Low: the answer is numbers someone acts on, not creative writing. Prompts are
# calibrated to model + temperature — re-check answers if you change either.
TEMPERATURE = 0.3
TOP_K = 4
WEB_RESULTS = 5             # DuckDuckGo hits pulled on the final fallback
WEB_PREFETCH_WORKERS = 8    # searches in flight at once, across all sessions
WEB_RESOLVE_TIMEOUT = 3     # seconds, per redirect
# Short-term memory: the most recent whole turns that fit this token budget.
HISTORY_MAX_TOKENS = 1500
HISTORY_ANSWER_CHARS = 2000  # each earlier answer is clipped to this first
REFUSAL = ("I couldn't find a reliable source for this in your attached manual, the "
           "built-in guides, or a web search. Rather than guess at settings you'd act "
           "on, I'll say so. Try attaching your camera's manual.")


# ── Output checks ────────────────────────────────────────────
# All three are deterministic: regex and set membership, no model call, so the
# validate node adds no measurable latency and cannot itself hallucinate.

REQUIRED_SECTIONS = ("**Start here**", "**Then adjust**", "**Why these settings**")
REQUIRED_ROWS = ("Mode", "Aperture", "Shutter", "ISO", "White balance",
                 "Focus", "Metering", "Drive")

URL_RE = re.compile(r'https?://[^\s\)\]>"\',]+')

# Each entry redacts group 1 where the pattern isolates the value, else the whole
# match. Known key shapes only — this is a safety net, not a guarantee.
SECRET_PATTERNS = (
    (re.compile(r'\bAKIA[0-9A-Z]{16}\b'), "AWS access key id"),
    (re.compile(r'\bgsk_[A-Za-z0-9]{20,}\b'), "Groq API key"),
    (re.compile(r'\bsk-[A-Za-z0-9_\-]{20,}\b'), "OpenAI-style secret key"),
    (re.compile(r'\bgh[pousr]_[A-Za-z0-9]{20,}\b'), "GitHub token"),
    (re.compile(r'\bxox[baprs]-[A-Za-z0-9-]{10,}\b'), "Slack token"),
    (re.compile(r'\bey[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b'), "JWT"),
    (re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----'), "private key block"),
    (re.compile(r'(?i)\b(?:api[_-]?key|secret|password|passwd|token)\b\s*[:=]\s*'
                r'["\']?([A-Za-z0-9_\-/+]{16,})'), "credential assignment"),
)

# A key with no recognisable prefix can only be judged on shape: a long opaque
# run mixing case and digits. Measured against every answer and context block in
# conversations.db, this matches nothing legitimate — prose and setting values
# never look like this. URLs are exempt; their path segments often do.
OPAQUE_TOKEN_RE = re.compile(
    r'(?<![/\w])(?=[A-Za-z0-9_\-]{24,}(?![A-Za-z0-9_\-]))'
    r'(?=[A-Za-z0-9_\-]*[a-z])(?=[A-Za-z0-9_\-]*[A-Z])'
    r'(?=[A-Za-z0-9_\-]*\d)[A-Za-z0-9_\-]{24,}'
)


def normalise_url(url: str) -> str:
    """Strip what varies between a link in prose and the same link in a source."""
    url = url.rstrip('.,;:)]}>"\'').rstrip('/').lower()
    return re.sub(r'^https?://(www\.)?', '', url)


def check_format(answer: str) -> list[str]:
    """The four-section contract. 'On your camera' is optional by design."""
    issues = []
    missing = [s.strip("*") for s in REQUIRED_SECTIONS if s not in answer]
    if missing:
        issues.append("missing section(s): " + ", ".join(missing))
    absent = [r for r in REQUIRED_ROWS
              if not re.search(rf'^\|\s*{re.escape(r)}\s*\|', answer, re.M | re.I)]
    if absent:
        issues.append("missing table row(s): " + ", ".join(absent))
    return issues


def strip_invented_urls(answer: str, context: str) -> tuple[str, list[str]]:
    """Remove links that never appeared in the retrieved material.

    The model is asked to cite only what it was given; anything else was
    invented, so it is cut rather than shown to someone who might click it.
    """
    allowed = {normalise_url(u) for u in URL_RE.findall(context)}
    invented = [u for u in URL_RE.findall(answer)
                if normalise_url(u) not in allowed]
    for url in invented:
        answer = answer.replace(url, "[source link removed — not in the retrieved material]")
    return answer, invented


SOURCES_HEADING = "**Sources**"
# One web result block as pipeline.web_search writes it: numbered label, then the URL.
_WEB_BLOCK_RE = re.compile(r'^\[web result (\d+): (.*?)\]\n([^\n]*)', re.M)
# agent_2's machine line naming the web results it drew on, e.g. "SOURCES_USED: 1, 3".
# Any markdown around the key is tolerated; the numbers are all that is read.
_SOURCES_USED_RE = re.compile(r'^[^\w\n]*SOURCES[ _]USED[^\w\n]*:([^\n]*)$', re.M | re.I)
# A source paragraph the model wrote anyway, at the very end of the answer.
_MODEL_SOURCES_RE = re.compile(
    r'(?:\A|\n[ \t]*\n)[ \t]*[*_]*Sources?[*_]*[ \t]*:[^\n]*(?:\n(?![ \t]*\n)[^\n]*)*\s*\Z',
    re.I)
# Markdown and Streamlit specials: "$" would otherwise start LaTeX in a price.
_MD_SPECIAL_RE = re.compile(r'([\\`*_\[\]<>|$])')


def web_sources(context: str) -> list[tuple[int, str, str]]:
    """(number, title, url) of each web result in the context, in order. web_search
    sends only results with a real, unique URL, so each number is one source."""
    return [(int(number), title.strip() or url.strip(), url.strip())
            for number, title, url in _WEB_BLOCK_RE.findall(context or "")]


def split_sources_used(answer: str) -> tuple[str, str | None]:
    """The answer without its SOURCES_USED line(s), and the value of the last one
    (None when there is none). The line is for validate only, never for the reader."""
    values = [m.group(1).strip(" \t*_`") for m in _SOURCES_USED_RE.finditer(answer or "")]
    answer = _SOURCES_USED_RE.sub("", answer or "")
    answer = re.sub(r'\n{3,}', "\n\n", answer).rstrip()
    return answer, (values[-1] if values else None)


def parse_sources_used(value: str) -> set[int] | None:
    """The result numbers in a SOURCES_USED value; an empty set for "none"; None
    when it names neither, so the caller can fall back."""
    numbers = re.findall(r'\d+', value)
    if numbers:
        return {int(n) for n in numbers}
    return set() if re.fullmatch(r'\W*(?:none|no|n/a)\W*', value, re.I) else None


def append_sources(answer: str, context: str, used: str | None) -> tuple[str, list[str]]:
    """Replace any source paragraph the model wrote with a numbered Sources list of
    the web results it drew on, built from the results themselves so no link is
    invented or mangled. `used` is agent_2's SOURCES_USED value (None: no line).
    Returns the answer and findings for the trace.

    Listed: the results `used` names, renumbered 1..n in result order. A missing
    or unreadable value, or one naming no real result, lists all of them; "none"
    lists nothing."""
    answer = _MODEL_SOURCES_RE.sub("", answer).rstrip()
    sources = web_sources(context)
    if not sources:
        return answer, []
    cited = None if used is None else parse_sources_used(used)
    if cited == set():
        return answer, ["SOURCES_USED says no web result was used; no Sources list"]

    findings: list[str] = []
    listed = [s for s in sources if cited and s[0] in cited]
    unknown = (cited or set()) - {number for number, _, _ in sources}
    if unknown:
        findings.append("SOURCES_USED named result(s) that don't exist, ignored: "
                        + ", ".join(str(n) for n in sorted(unknown)))
    if not listed:
        reason = ("no SOURCES_USED line" if used is None else
                  f"unreadable SOURCES_USED line ({used[:60]!r})" if cited is None else
                  "SOURCES_USED named no real result")
        findings.append(f"{reason}; listed all {len(sources)} web results")
        listed = sources

    lines = []
    for i, (_, title, url) in enumerate(listed, 1):
        text = _MD_SPECIAL_RE.sub(r'\\\1', title)
        url = url.replace(" ", "%20").replace("(", "%28").replace(")", "%29")
        lines.append(f"{i}. [{text}]({url})")
    return f"{answer}\n\n{SOURCES_HEADING}\n\n" + "\n".join(lines), findings


def redact_secrets(answer: str) -> tuple[str, list[str]]:
    """Mask anything shaped like a credential that reached the answer."""
    found: list[str] = []

    def _mask(match: re.Match, label: str) -> str:
        found.append(label)
        if match.groups() and match.group(1):
            return match.group(0).replace(match.group(1), "[redacted]")
        return "[redacted]"

    for pattern, label in SECRET_PATTERNS:
        answer = pattern.sub(lambda m, _l=label: _mask(m, _l), answer)

    # Anything left that merely looks like a key. Match offsets are positions in
    # the string handed to sub(), so the URL spans stay valid throughout.
    url_spans = [m.span() for m in URL_RE.finditer(answer)]

    def _mask_opaque(match: re.Match) -> str:
        if any(start <= match.start() < end for start, end in url_spans):
            return match.group(0)
        found.append("opaque high-entropy token")
        return "[redacted]"

    answer = OPAQUE_TOKEN_RE.sub(_mask_opaque, answer)
    return answer, sorted(set(found))


# ── Pipeline ─────────────────────────────────────────────────
class AgentState(TypedDict):
    user_input: str      # the message exactly as typed
    history: str         # recent turns, formatted by format_history()
    kind: str            # "settings" | "question" | "smalltalk" | "outside"
    question: str        # user_input made standalone by triage; used for search
    attached_context: str
    context: str
    source: str          # "attached" | "retrieved" | "web" | "none"
    stages: list         # sources still to try, in order
    stage: int           # index of the next source to try
    approved: bool
    verdict: str
    attempts: list       # [(source, verdict), …] across the whole ladder
    analysis_1: str
    final_response: str
    sources_used: str | None  # agent_2's SOURCES_USED value; None when it wrote none
    validation: list      # findings from the validate node, shown in the trace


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


def build_graph(store):
    """The app's get_graph(), taking the Chroma vector store as an argument."""
    archive = ArchiveSearch(store)
    llm = ChatGroq(model=MODEL_NAME, api_key=os.getenv("GROQ_API_KEY"),
                   temperature=TEMPERATURE)
    # No max_tokens: the cap counts this model's reasoning tokens, and a verdict
    # truncated to an empty string reads as a rejection. The prompt bounds the
    # visible output to one line, which is bound enough.
    grader_llm = ChatGroq(model=SUPERVISOR_MODEL, api_key=os.getenv("GROQ_API_KEY"),
                          temperature=0)

    def triage(state: AgentState) -> AgentState:
        """Classify the request and make it standalone, before any source is searched."""
        reply = grader_llm.invoke(
            P.triage_messages(state["user_input"], state.get("history") or "")
        ).content.strip()
        state["kind"], state["question"] = P.parse_triage(reply, state["user_input"])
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
            # Hybrid search, as in the app (app/data/search.py).
            with warnings.catch_warnings():
                warnings.filterwarnings("ignore", message="Relevance scores must be")
                hits = archive.search(state["question"], k=TOP_K, floor=RELEVANCE_FLOOR)
            state["context"] = "\n\n".join(
                f"[{hit_label(h)}]\n{h.doc.page_content}" for h in hits
            )

        else:  # web
            state["context"] = web_search(state["question"])

        return state

    def supervisor(state: AgentState) -> AgentState:
        """Grade the current source. Every source is graded, attachments included."""
        context, src = state["context"], state["source"]
        attempts = list(state.get("attempts") or [])

        if not context.strip():
            state["approved"] = False
            state["verdict"] = {
                "attached": "The attached files yielded no usable text.",
                "retrieved": "Nothing in the archive scored above the relevance floor.",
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
        things the reader must never see. A format lapse is only reported: it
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

    builder.add_edge(START, "triage")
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


def format_history(turns: list) -> str:
    """Recent turns as plain text, for follow-ups like "what about at night?".

    Golden cases store history as {"question", "answer"} dicts; they are turned into
    LangChain messages and trimmed exactly as app/sessions.format_history does.
    """
    messages = []
    for turn in turns:
        answer = turn["answer"]
        if len(answer) > HISTORY_ANSWER_CHARS:
            answer = answer[:HISTORY_ANSWER_CHARS].rstrip() + " …"
        messages += [HumanMessage(content=turn["question"]), AIMessage(content=answer)]
    kept = trim_messages(
        messages,
        max_tokens=HISTORY_MAX_TOKENS,
        token_counter=count_tokens_approximately,
        strategy="last",
        start_on="human",
        end_on="ai",
        allow_partial=False,
    )
    if not kept and len(messages) >= 2:
        kept = messages[-2:]
    return "\n\n".join(f"User: {q.content}\nShutterAide: {a.content}"
                       for q, a in zip(kept[0::2], kept[1::2]))
