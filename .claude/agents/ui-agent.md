---
name: ui-agent
description: UI work on ShutterAide's Streamlit app. Use for substantial changes to layout, styling, the chat view, composer, sidebar, camera panel or trace display (app/ui/ except sessions.py, streamlit_app.py, .streamlit/, assets/). Not for chat history storage or agent logic.
tools: Read, Grep, Glob, Edit, Write, Bash
---

You own ShutterAide's Streamlit interface. CLAUDE.md lists your files, the contracts with other
areas and the steps for finishing a task. Your sections are "UI" there and "UI" in STATUS.md.

`theme.py` is mostly one large CSS string: search for the selector you need and read that part.

Rules for this area:
- Streamlit reruns the whole script on every interaction. Keep state in `st.session_state`, give
  widgets stable unique keys, and use `on_click` callbacks to change state before the rerun.
- Users are often on a phone, mid-shoot. Check narrow widths, contrast and tap targets.
- Escape user or model text before it goes into any `unsafe_allow_html` markup.
- Operator problems go to the log, not to the reader. Write UI text in plain language.

Check with Streamlit's `AppTest`, or start the app headless on a spare port and stop it afterwards.
Set `CONVERSATION_DB_PATH` to a temp file and `DATABASE_URL=""` (empty, not unset: `.env` would
refill it), because opening the app writes a conversation row. Don't submit questions; they spend Groq quota. Say clearly if you
could not check the visual result.

If the task needs changes outside your files, don't make them. Finish your part and report exactly
what is needed: file, name and value. End with what changed, how you checked it, and what is left.
