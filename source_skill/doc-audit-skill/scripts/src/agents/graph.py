"""Luồng LangGraph:

    START -> read_figures -> preprocess -> index_docs ─┬─> sad_agent ───────┐
                                                       ├─> lld_agent ───────┤
                                                       ├─> sizing_agent ────┼─> aggregate -> END
                                                       └─> cross_doc_agent ─┘

read_figures đọc hình (sơ đồ) bằng model vision và chèn mô tả vào text; preprocess chạy validators deterministic; index_docs đọc lướt + chọn section cho tài liệu dài (không làm gì nếu
tài liệu vừa giới hạn); 4 agent chạy song song (fan-out); aggregate chờ đủ cả 4 (fan-in).
"""

from langgraph.graph import END, START, StateGraph
from src.agents.nodes import (
    AuditState,
    aggregate,
    cross_doc_agent,
    index_docs,
    lld_agent,
    preprocess,
    read_figures,
    sad_agent,
    sizing_agent,
)

REVIEWERS = {
    "sad_agent": sad_agent,
    "lld_agent": lld_agent,
    "sizing_agent": sizing_agent,
    "cross_doc_agent": cross_doc_agent,
}


def build_graph():
    g = StateGraph(AuditState)
    g.add_node("read_figures", read_figures)
    g.add_node("preprocess", preprocess)
    g.add_node("index_docs", index_docs)
    g.add_node("aggregate", aggregate)
    g.add_edge(START, "read_figures")
    g.add_edge("read_figures", "preprocess")
    g.add_edge("preprocess", "index_docs")
    for name, fn in REVIEWERS.items():
        g.add_node(name, fn)
        g.add_edge("index_docs", name)
    g.add_edge(list(REVIEWERS), "aggregate")  # join: chờ tất cả reviewer xong
    g.add_edge("aggregate", END)
    return g.compile()
