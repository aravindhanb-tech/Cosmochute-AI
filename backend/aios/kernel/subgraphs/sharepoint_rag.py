"""SharePoint and OneDrive: live search, PDF and Word text extraction, answers from the documents actually read."""

from __future__ import annotations

from backend.aios.kernel.subgraphs import _domain

NAME = "sharepoint_rag"
TOOLS = ("sharepoint.", "index.", "documents.",)


def build():
    return _domain.build(NAME, TOOLS, code_mode=True)
