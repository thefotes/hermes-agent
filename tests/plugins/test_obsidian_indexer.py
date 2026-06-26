from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from plugins.obsidian_index.indexer import ObsidianIndex, parse_note


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_parse_note_extracts_frontmatter_headings_links_tags_and_sensitivity(tmp_path):
    vault = tmp_path / "vault"
    note = vault / "Health" / "Weekly.md"
    _write(
        note,
        """---
title: Weekly Health Log
date: 2026-06-26
aliases: [Zepbound Log]
tags: [health, zepbound]
type: log
status: active
summary: weekly status
---
# Weekly Health Log
Body with [[Medication Plan|plan]] and #inline-tag.
## Dose
Dose notes.
""",
    )

    parsed = parse_note(note, vault, git_head="abc123")

    assert parsed.path == "Health/Weekly.md"
    assert parsed.title == "Weekly Health Log"
    assert parsed.aliases == ["Zepbound Log"]
    assert parsed.tags == ["health", "inline-tag", "zepbound"]
    assert parsed.note_type == "log"
    assert parsed.status == "active"
    assert parsed.sensitivity == "sensitive"
    assert parsed.links == ["Medication Plan"]
    assert [h["path"] for h in parsed.headings] == ["Weekly Health Log", "Weekly Health Log > Dose"]
    assert parsed.chunks[0]["line_start"] == 10
    assert parsed.chunks[0]["line_end"] == 11
    assert parsed.git_head == "abc123"


def test_rebuild_creates_schema_fts_links_and_resolves_wikilinks(tmp_path):
    vault = tmp_path / "vault"
    db = tmp_path / "index" / "obsidian.sqlite"
    _write(
        vault / "Projects" / "Jeep.md",
        """---
title: Jeep Project
aliases:
  - Jeep Overview
status: active
---
# Jeep Project
Existing shoot card material.
""",
    )
    _write(
        vault / "Inbox.md",
        """# Inbox
Reference [[Jeep Overview]] for the next video.
""",
    )

    index = ObsidianIndex(db)
    try:
        summary = index.rebuild(vault)
        assert summary["inserted"] == 2
        assert summary["notes"] == 2
        assert summary["chunks"] == 2
        assert summary["links"] == 1
        results = index.search("shoot card")
        assert results[0]["path"] == "Projects/Jeep.md"
    finally:
        index.close()

    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    try:
        note = conn.execute("SELECT * FROM notes WHERE path = ?", ("Projects/Jeep.md",)).fetchone()
        assert note["deleted"] == 0
        assert json.loads(note["aliases_json"]) == ["Jeep Overview"]
        link = conn.execute("SELECT * FROM links WHERE source_path = ?", ("Inbox.md",)).fetchone()
        assert link["wikilink_target"] == "Jeep Overview"
        assert link["resolved_target_path"] == "Projects/Jeep.md"
        fts_count = conn.execute("SELECT COUNT(*) FROM notes_fts").fetchone()[0]
        assert fts_count == 2
    finally:
        conn.close()


def test_incremental_update_skips_unchanged_updates_changed_and_marks_deleted(tmp_path):
    vault = tmp_path / "vault"
    db = tmp_path / "obsidian.sqlite"
    keep = vault / "Keep.md"
    remove = vault / "Remove.md"
    _write(keep, "# Keep\nOriginal body\n")
    _write(remove, "# Remove\nTemporary body\n")

    index = ObsidianIndex(db)
    try:
        first = index.update(vault)
        assert first["inserted"] == 2
        second = index.update(vault)
        assert second["unchanged"] == 2

        _write(keep, "# Keep\nChanged body with unique zebra token\n")
        remove.unlink()
        third = index.update(vault)
        assert third["updated"] == 1
        assert third["deleted"] == 1
        assert third["notes"] == 1
        assert third["deleted_notes"] == 1
        assert index.search("zebra")[0]["path"] == "Keep.md"
        assert index.search("temporary") == []
    finally:
        index.close()
