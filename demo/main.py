
from langchain_chroma import Chroma
from langgraph.graph import StateGraph, MessagesState, START, END

import os as _os, sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
from app.data.embeddings import Embedder  # noqa: E402
vector_store = Chroma(
    collection_name="Multi_agent_collection",
    embedding_function=Embedder(),
    persist_directory="./chroma_langchain_db",
)


def mock_llm(state: MessagesState):
    return {"messages": [{"role": "ai", "content": "hello world"}]}

graph = StateGraph(MessagesState)
graph.add_node(mock_llm)
graph.add_edge(START, "mock_llm")
graph.add_edge("mock_llm", END)
graph = graph.compile()

graph.invoke({"messages": [{"role": "user", "content": "hi!"}]})