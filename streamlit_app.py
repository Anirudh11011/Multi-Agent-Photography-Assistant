"""Streamlit console for the multi-agent assistant.

Run with:
    streamlit run streamlit_app.py

This file only wires the page together; the work lives in the app/ package:

    app/settings.py                    fixed model, retrieval and history settings
    app/agents/prompts.py              every prompt (see Documentation/Architecture/PROMPTS.md)
    app/agents/pipeline.py             the LangGraph escalation ladder
    app/agents/guardrails.py           deterministic checks on a finished answer
    app/data/loaders.py                document loaders shared with the ingestion CLI
    app/data/embeddings.py             ONNX embedding model and the archive's vector store
    app/data/search.py                 hybrid search: BM25 keywords + vectors
    app/data/resources.py              cached embeddings, vector store and compiled graph
    app/data/attachments.py            uploaded files → session-only context; photo → image
    app/data/conversation_store.py     durable transcript store
    app/observability.py               LangSmith tracing
    app/ui/sessions.py                 chat sessions held in st.session_state
    app/ui/theme.py                    all styling and layout helpers
    app/ui/camera_images.py            camera photos for the side panel
    app/ui/sidebar.py                  new conversation, recent chats
    app/ui/composer.py                 input bar with the "+" menu (doc and image upload)
    app/ui/chat.py                     rendering past turns and answering a new one

Command-line tools are in scripts/; the pipeline tests are in evals/.
"""

import os

import streamlit as st
from dotenv import load_dotenv

from app import observability as obs
from app.data import conversation_store as store
from app.ui import camera_images as cams
from app.ui import theme as ui
from app.ui import chat as chat_view, composer, sessions, sidebar
from app.data.resources import log_operator_notices

load_dotenv()

# Tracing has to be configured before the first chain is constructed, and the
# transcript store before the first turn is answered.
obs.configure_langsmith()
store.get_engine()

ui.configure_page()
ui.inject_css()

sessions.init()
log_operator_notices()

sidebar.render()

# ── Main ─────────────────────────────────────────────────────
ui.masthead()

if not os.getenv("GROQ_API_KEY"):
    st.error("No GROQ_API_KEY found. Add it to your `.env` before asking anything.")
    st.stop()

chat = sessions.current_chat()
# Read before the history renders — the input bar is pinned to the bottom wherever
# it's called — so the camera panel can open while the agents are still working.
attachments, prompt, mode = composer.render(chat)

# This question's cameras, or the last turn's when it names none.
last = sessions.last_turn(chat)
previous_cameras = last.get("cameras", []) if last else []
shown_cameras = cams.for_turn(prompt, previous_cameras) if prompt else previous_cameras
ui.camera_panel(cams.resolve(shown_cameras))

if not sessions.turn_count(chat):
    ui.example_card()

chat_view.render_history(chat)

if prompt:
    chat_view.answer_turn(chat, prompt, attachments, shown_cameras, mode=mode)
    st.rerun()
