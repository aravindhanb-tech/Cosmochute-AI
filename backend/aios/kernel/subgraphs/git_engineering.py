"""GitHub and GitLab together: issues, pull and merge requests, diffs, reviews and pipelines."""

from __future__ import annotations

from backend.aios.kernel.subgraphs import _domain

NAME = "git_engineering"
TOOLS = ("github.", "gitlab.", "git.",)


def build():
    return _domain.build(NAME, TOOLS, code_mode=True)
