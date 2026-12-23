"""A subject guide is not loaded by itself, so one that app/CLAUDE.md does not list is lost."""

import re
from pathlib import Path


def test_app_claude_md_lists_every_guide():
    listed = re.findall(r"\]\(guide/([a-z-]+\.md)\)", Path("app/CLAUDE.md").read_text())
    assert sorted(listed) == sorted(p.name for p in Path("app/guide").iterdir())
