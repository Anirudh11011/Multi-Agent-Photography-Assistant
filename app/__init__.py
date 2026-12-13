"""The pieces of the Streamlit app, assembled by streamlit_app.py.

    settings                    fixed model, retrieval and history settings
    observability               LangSmith tracing

    agents/
        prompts                 every prompt
        pipeline                the LangGraph escalation ladder (no Streamlit in it)
        guardrails              deterministic checks on a finished answer

    data/
        loaders                 document loaders shared with the ingestion CLI
        embeddings              ONNX embedding model (fastembed) and the archive's vector store
        search                  hybrid search: BM25 keywords + vectors, fused by rank
        resources               cached embeddings, vector store and compiled graph
        attachments             uploaded files → session-only context
        conversation_store      durable transcript store

    imaging/
        image_ops               edit functions on RGB arrays, I/O, measurements
        image_tools_server      FastMCP server exposing the edits as tools
        image_editing           working folders, MCP client, editing agent loop

    ui/
        sessions                chat sessions held in st.session_state
        theme                   all styling and layout helpers
        camera_images           camera photos for the side panel
        sidebar                 new conversation, recent chats
        composer                input bar with the "+" menu
        chat                    rendering past turns and answering a new one
"""
