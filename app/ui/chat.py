"""The conversation pane: past turns, and answering a new one."""

import time

import streamlit as st

from app.ui import theme as ui
from app.data import conversation_store as store
from app import observability as obs
from app.agents import prompts as P
from app.imaging import image_editing as editing
from app.data.attachments import (build_attached_context, prepare_image,
                             working_download, working_preview)
from app.agents.pipeline import initial_state
from app.data.resources import get_graph
from app.ui.sessions import add_turn, format_history, session_user_id, turn_count, turns
from app.settings import EDIT_MAX_EDGE, MODEL_NAME, TEMPERATURE, VISION_MODEL

SOURCE_BADGE = {
    "attached": "Your attached manual",
    "image": "Your photo",
    "edit": "Photo editor",
    "retrieved": "Built-in guides",
    "web": "Web search",
    "none": "No reliable source",
    "outside": "Outside photography",
    "smalltalk": "No sources needed",
}

SOURCE_STEP = {
    "attached": "your attached manual",
    "image": "your photo",
    "edit": "your photo",
    "retrieved": "the built-in guides",
    "web": "a web search",
    "none": "the remaining sources",
    "outside": "nothing — not a photography question",
    "smalltalk": "nothing — no question asked",
}

IMAGE_INTENT_LABEL = {
    "ask": "ask — a question about your photo",
    "edit": "edit — change your photo",
    "other": "other — not about your photo, answered from the usual sources",
}


def feedback_controls(turn: dict, index: int) -> None:
    """Thumbs up/down — stored with the transcript and sent to LangSmith."""
    message_id = turn.get("message_id")
    if not message_id:
        return
    key = f"rated-{message_id}"
    if st.session_state.get(key):
        ui.caption(f"Thanks — logged as {st.session_state[key]}.")
        return
    with st.container(key=f"feedback-{message_id}-{index}", horizontal=True):
        for label, icon, rating, score in (
                ("Helpful", ":material/thumb_up:", "up", 1.0),
                ("Not helpful", ":material/thumb_down:", "down", 0.0)):
            if st.button(label, key=f"fb-{rating}-{message_id}-{index}", icon=icon,
                         type="tertiary"):
                store.record_feedback(message_id, rating)
                if turn.get("run_id"):
                    obs.record_feedback(turn["run_id"], "user_rating", score)
                st.session_state[key] = rating
                st.rerun()


def _show_image(chat: dict, turn: dict) -> None:
    """The photo, in the bubble of the question it was first sent with."""
    if turn.get("image_shown") and chat.get("image"):
        st.image(chat["image"]["bytes"], width=260)


def _working_copy(chat: dict) -> dict:
    """The conversation's photo, copied into its editing folder on first use."""
    image = chat["image"]
    if not editing.exists(image.get("edit_dir", ""), image.get("original_id", "")):
        folder = editing.workdir(st.session_state.current)
        image["edit_dir"] = str(folder)
        image["original_id"] = editing.import_original(folder, image["bytes"],
                                                       EDIT_MAX_EDGE)
        image["current_id"] = image["original_id"]
    elif not editing.exists(image["edit_dir"], image.get("current_id", "")):
        image["current_id"] = image["original_id"]
    return image


def _show_edit(edit: dict, key: str, name: str) -> None:
    """Before and after, side by side, with the edited photo to download."""
    before = editing.image_path(edit["dir"], edit["before"])
    after = editing.image_path(edit["dir"], edit["after"])
    if not (before.exists() and after.exists()):
        ui.caption("This edit's images are no longer on the server.")
        return
    left, right = st.columns(2)
    with left:
        st.image(working_preview(str(before)), caption="Before")
    with right:
        st.image(working_preview(str(after)), caption="After")
    stem = name.rsplit(".", 1)[0] or "photo"
    st.download_button("Download edited photo", data=working_download(str(after)),
                       file_name=f"{stem}-edited.jpg", mime="image/jpeg",
                       icon=":material/download:", key=f"dl-{key}")


def render_history(chat: dict) -> None:
    for index, turn in enumerate(turns(chat)):
        with ui.user_message():
            _show_image(chat, turn)
            st.markdown(turn["question"])
        with ui.assistant_message():
            ui.badge(SOURCE_BADGE.get(turn["source"], turn["source"]))
            if turn.get("steps"):
                ui.render_trace(turn["steps"])
            st.markdown(turn["answer"])
            if turn.get("edit"):
                _show_edit(turn["edit"], f"{turn.get('message_id')}-{index}",
                           (chat.get("image") or {}).get("name", "photo"))
            # caption() renders raw HTML, so the trace link has to be an anchor tag.
            trace_link = (f' · <a href="{turn["run_url"]}" target="_blank">view trace</a>'
                          if turn.get("run_url") else "")
            ui.caption(f"Answered in {turn['elapsed']:.1f}s{trace_link}")
            feedback_controls(turn, index)


def _step_body(node: str, payload: dict, source: str, status) -> str:
    """Update the status line for one graph step and return its trace entry."""
    if node == "triage":
        status.update(label=ui.step_status_label(node))
        return (f"**Request:** {payload.get('kind', '')}\n\n"
                f"**Standalone question:** {payload.get('question', '')}")
    if node == "gather_context":
        status.update(label=f"Looking in {SOURCE_STEP.get(source, source)}")
        return (f"**Source:** {SOURCE_BADGE.get(source, source)}\n\n"
                + (payload.get("context") or "_No material found._"))
    if node == "supervisor":
        ok = payload.get("approved")
        status.update(
            label=f"Checking {SOURCE_STEP.get(source, source)}: "
                  + ("usable" if ok else "not enough, trying the next source")
        )
        return (f"**Verdict:** {payload.get('verdict', '')}\n\n"
                f"**Approved:** {ok}")
    if node == "image_summarizer":
        status.update(label=ui.step_status_label(node))
        return (payload.get("image_summary")
                or "_No summary written; routing relies on the conversation._")
    if node == "image_router":
        status.update(label=ui.step_status_label(node))
        intent = payload.get("image_intent", "")
        return f"**Request:** {IMAGE_INTENT_LABEL.get(intent, intent)}"
    if node == "image_analyst":
        status.update(label=ui.step_status_label(node))
        return payload.get("edit_plan") or payload.get("final_response") or ""
    if node == "image_editor":
        status.update(label=ui.step_status_label(node))
        log = payload.get("edit_log") or []
        return ("**Tool calls:**\n\n" + "\n".join(f"- `{c}`" for c in log)
                if log else "_No tools were called._")
    if node == "validate":
        checks = payload.get("validation") or []
        status.update(label=ui.step_status_label(node))
        return ("**Checks:**\n\n"
                + ("\n".join(f"- {c}" for c in checks) if checks
                   else "- Format, links and credentials all clean."))
    status.update(label=ui.step_status_label(node))
    return payload.get("final_response") or payload.get("analysis_1") or ""


def answer_turn(chat: dict, prompt: str, attachments, shown_cameras: list,
                mode: str = "") -> None:
    """Run the pipeline for one question, render it live, and record the turn.

    mode "auto_edit" is the Auto-improve button: the photo is edited without a
    typed instruction.
    """
    environment = obs.environment()
    image = chat.get("image")
    # The photo is shown with the first question about it, then locked in.
    image_shown = bool(image) and not image["locked"]
    if image:
        image["locked"] = True

    with ui.user_message():
        _show_image(chat, {"image_shown": image_shown})
        st.markdown(prompt)

    with ui.assistant_message():
        started = time.time()
        with st.spinner("Reading your manual"):
            attached_context = build_attached_context(attachments, prompt) if attachments else ""
        image_url, image_exif = prepare_image(image["bytes"]) if image else ("", "")
        # Edits start from the latest edited version (or the original after a reset).
        work = _working_copy(chat) if image else {}
        before_id = work.get("current_id", "")

        state = initial_state(prompt, format_history(chat["history"]), attached_context,
                              image_url=image_url, image_exif=image_exif, mode=mode,
                              edit_dir=work.get("edit_dir", ""),
                              edit_source_id=before_id,
                              image_summary=image.get("summary", "") if image else "",
                              previous_intent=image.get("last_intent", "") if image else "")
        stages = state["stages"]

        steps, answer, source, kind, edited_id, plan = [], "", "", "", "", ""
        intent = ""
        badge_box = st.container()
        trace_box = st.container()
        turn_index = turn_count(chat)
        config = obs.run_config(
            conversation_id=st.session_state.current,
            turn_index=turn_index,
            user_id=session_user_id(),
            extra_metadata={"model": VISION_MODEL if image else MODEL_NAME,
                            "attached_files": len(attachments or []),
                            "has_image": bool(image),
                            "stages": stages, "prompt_version": P.PROMPT_VERSION},
        )
        with st.status("Looking at your photo" if image else "Finding a reliable source",
                       expanded=False) as status, obs.traced_run() as run:
            for update in get_graph().stream(state, stream_mode="updates", config=config):
                for node, payload in update.items():
                    if node in ("triage", "image_analyst"):
                        kind = payload.get("kind", "")
                        plan = payload.get("edit_plan", "")
                    elif node == "gather_context":
                        source = payload.get("source", "")
                    elif node == "image_editor":
                        edited_id = payload.get("edited_image_id", "")
                    elif node == "image_summarizer" and payload.get("image_summary"):
                        # Kept on this conversation's photo: later turns skip the
                        # summarizer and the router uses it to recognise the photo.
                        image["summary"] = payload["image_summary"]
                    elif node == "image_router":
                        intent = payload.get("image_intent", "")
                        image["last_intent"] = intent    # the next turn's router reads it
                    steps.append((node, _step_body(node, payload, source, status)))
                    if payload.get("final_response"):
                        answer = payload["final_response"]
                        source = payload.get("source", source)
            status.update(label="Done.", state="complete")
        elapsed = time.time() - started

        with badge_box:
            ui.badge(SOURCE_BADGE.get(source, source))
        with trace_box:
            ui.render_trace(steps)
        st.markdown(answer)
        edit = None
        if edited_id:
            edit = {"dir": work["edit_dir"], "before": before_id, "after": edited_id}
            image["current_id"] = edited_id          # the next edit stacks on this
            _show_edit(edit, f"live-{turn_index}", image["name"])
        ui.caption(f"Answered in {elapsed:.1f}s")

    if chat["title"] == "New conversation":
        chat["title"] = prompt[:40]

    # Recorded on every turn, in every environment — this is the training corpus.
    message_id = store.record_turn(
        st.session_state.current,
        turn_index=turn_index,
        question=prompt,
        answer=answer,
        source=source,
        # A photo turn routed "other" is answered by the text models, not vision.
        model=VISION_MODEL if image and intent != "other" else MODEL_NAME,
        elapsed_seconds=elapsed,
        steps=steps,
        environment=environment,
        title=chat["title"],
        app="streamlit",
        user_id=session_user_id(),
        # The image's name only: the photo itself is never written to the store.
        meta={"attached_files": [f.name for f in (attachments or [])],
              "image": image["name"] if image else None,
              "image_intent": intent or None,
              "image_summary": (image.get("summary") or None) if image else None,
              "stages": stages, "temperature": TEMPERATURE,
              "prompt_version": P.PROMPT_VERSION, "request_kind": kind,
              "edit_mode": mode or None, "edit_plan": plan or None},
        **run.as_dict(),
    )

    add_turn(chat, prompt, answer, image_shown=image_shown,
             steps=steps, source=source, elapsed=elapsed,
             message_id=message_id, run_id=run.run_id,
             run_url=run.run_url, cameras=shown_cameras, edit=edit)
