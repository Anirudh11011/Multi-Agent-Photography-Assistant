"""Fixed settings (previously sidebar controls)."""

MODEL_NAME = "openai/gpt-oss-120b"
# The supervisor only emits one line of YES/NO, so it runs on a smaller model at
# temperature 0 — a routing gate should not be a sampled generation.
SUPERVISOR_MODEL = "openai/gpt-oss-20b"
# Low: the answer is numbers someone acts on, not creative writing. Prompts are
# calibrated to model + temperature — re-check answers if you change either.
TEMPERATURE = 0.3

# ── Image analysis ───────────────────────────────────────────
# PLACEHOLDER: set this to a Groq model that accepts image input before using the
# image feature. Until it is replaced, an image turn fails with a clear message
# instead of reaching Groq with a bad model name.
VISION_MODEL = "qwen/qwen3.8-27b"
VISION_TEMPERATURE = 0.3
IMAGE_TYPES = ["jpg", "jpeg", "png", "webp"]
# Photos are downscaled to this long edge (px) and re-encoded as JPEG before they
# are sent: enough detail to judge focus, noise and exposure, and well inside the
# request-size limits of hosted vision APIs.
IMAGE_MAX_EDGE = 1568
IMAGE_JPEG_QUALITY = 88

# ── Photo editing ────────────────────────────────────────────
# Agent 1 (the image analyst) is VISION_MODEL. Agent 2 (the editor) never sees the
# photo, only the plan, so it runs on a text model that is good at tool calling.
EDITOR_MODEL = MODEL_NAME
# Edits run on the uploaded photo at up to this long edge (px), not on the small
# copy the vision model sees, so the download is close to full resolution.
EDIT_MAX_EDGE = 4096
EDIT_DOWNLOAD_QUALITY = 92
# Upper bound on the editor's model turns, so a confused run cannot loop forever.
EDIT_MAX_STEPS = 12

TOP_K = 4
# Cosine similarity with BAAI/bge-small-en-v1.5, below which a vector hit is a miss.
# bge scores sit high and close together (unrelated text ≈ 0.45, photography the
# archive doesn't cover ≈ 0.65–0.70, matching guides ≈ 0.73–0.82), so this is
# far above the 0.25 the old MiniLM model used. Corpus-specific: re-check after
# a large ingest. Keyword hits on a model code bypass it (see data/search.py).
RELEVANCE_FLOOR = 0.72
MAX_CONTEXT_CHARS = 12000   # budget for attached-file context
MAX_ATTACHED_CHUNKS = 12
RECENT_CHAT_LIMIT = 12
WEB_RESULTS = 5             # DuckDuckGo hits pulled on the final fallback
# The web search is started in the background as soon as triage has a standalone
# question (settings / question turns only). The web rung waits at most this long
# for it; anything slower is treated as a failed search.
WEB_PREFETCH_TIMEOUT = 15   # seconds
WEB_PREFETCH_WORKERS = 8    # searches in flight at once, across all sessions
# Some engines (Brave) give a redirect path instead of the site URL. Each one is
# followed once, in parallel, only when the web rung is actually reached; a result
# whose URL is still unknown after this many seconds is dropped.
WEB_RESOLVE_TIMEOUT = 3     # seconds, per redirect
# Short-term memory: the most recent whole turns that fit this token budget are
# shown to triage and the answer writer (see sessions.format_history).
HISTORY_MAX_TOKENS = 1500
# Each earlier answer is clipped to this first, so one long answer can't use up
# the whole budget and push every other turn out.
HISTORY_ANSWER_CHARS = 2000
REFUSAL = ("I couldn't find a reliable source for this in your attached manual, the "
           "built-in guides, or a web search. Rather than guess at settings you'd act "
           "on, I'll say so. Try attaching your camera's manual.")
