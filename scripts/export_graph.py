"""Export the compiled LangGraph as a Mermaid diagram (docs/agent_graph.mmd).

Uses the scripted test model only to compile the graph structure; no LLM is called.
Run:  python -m scripts.export_graph
"""
from pathlib import Path

from langgraph.checkpoint.memory import InMemorySaver

from backend.agent.graph import build_graph
from tests.fake_llm import make_model

out = Path(__file__).resolve().parent.parent / "docs" / "agent_graph.mmd"
graph = build_graph(make_model([]), InMemorySaver())
out.write_text(graph.get_graph().draw_mermaid())
print(f"Wrote {out}")
