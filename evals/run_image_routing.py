"""Regression check for the image router: attach a photo, drift off topic, come back.

Usage (from the project folder, with the venv active):
    python evals/run_image_routing.py

Plays one conversation against the live graph (Groq) with static/aurora.jpg attached
and checks where image_router sends each message: EDIT, ASK, or OTHER (not about the
photo, so it goes through triage and the text ladder's guardrails). The archive is
replaced by an empty store, so OTHER turns fall through to web search or a refusal;
only the route is graded.

Written for the bug in Documentation/Photo-Editing/BUG_IMAGE_CONTEXT_CARRYOVER.md.
Exits 1 if any message is routed wrongly. Takes about 3 minutes (four real edits).
"""
import sys, time, tempfile, logging
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
logging.disable(logging.WARNING)
from dotenv import load_dotenv
load_dotenv(ROOT / ".env")

from langchain_core.chat_history import InMemoryChatMessageHistory
from langchain_core.messages import AIMessage, HumanMessage
from app.imaging import image_editing as editing
from app.data.attachments import prepare_image
from app.agents.pipeline import build_graph, initial_state
from app.ui.sessions import format_history
from app.settings import EDIT_MAX_EDGE


class EmptyStore:          # no archive: "other" turns fall through to the web rung
    def similarity_search_with_relevance_scores(self, *a, **k):
        return []


graph = build_graph(EmptyStore())
data = (ROOT / "static" / "aurora.jpg").read_bytes()
image_url, exif = prepare_image(data)
folder = Path(tempfile.mkdtemp())
current = editing.import_original(folder, data, EDIT_MAX_EDGE)
image = {"summary": "", "last_intent": ""}
history = InMemoryChatMessageHistory()

TURNS = [
    ("increase the brightness by 10%", "edit"),
    ("how do I take a photo of green mountains on a rainy day?", "other"),
    ("what ISO should I use for that?", "other"),
    ("and if it gets darker?", "other"),
    ("thanks!", "other"),
    ("write me a pasta recipe", "other"),
    ("ok back to my photo, what's in it?", "ask"),
    ("make the sky a bit warmer", "edit"),
    ("a bit more", "edit"),
    ("why does the sky in my shot look green?", "ask"),
]

ok = 0
for prompt, expected in TURNS:
    t = time.time()
    state = initial_state(prompt, format_history(history), "", image_url=image_url,
                          image_exif=exif, edit_dir=str(folder),
                          edit_source_id=current, image_summary=image["summary"],
                          previous_intent=image["last_intent"])
    nodes, intent, answer, source = [], "", "", ""
    for update in graph.stream(state, stream_mode="updates"):
        for node, p in update.items():
            nodes.append(node)
            if node == "image_summarizer" and p.get("image_summary"):
                image["summary"] = p["image_summary"]
            if node == "image_router":
                intent = image["last_intent"] = p["image_intent"]
            if node == "image_editor" and p.get("edited_image_id"):
                current = p["edited_image_id"]
            if p.get("final_response"):
                answer, source = p["final_response"], p.get("source", "")
    history.add_messages([HumanMessage(content=prompt), AIMessage(content=answer)])
    hit = intent == expected
    ok += hit
    print(f"\n[{'PASS' if hit else 'FAIL'}] {prompt!r}  expected={expected} got={intent} "
          f"source={source} {time.time() - t:.1f}s")
    print("  path:", " → ".join(nodes))
    print("  answer:", answer[:160].replace("\n", " "), "…")
    if "image_summarizer" in nodes:
        print("  summary:", image["summary"].replace("\n", " | "))

print(f"\n{ok}/{len(TURNS)} routed as expected")
sys.exit(0 if ok == len(TURNS) else 1)
