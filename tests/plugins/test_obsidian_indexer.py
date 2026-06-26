from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path

from plugins.obsidian_index.indexer import ObsidianIndex, parse_note
from plugins.obsidian_index.retrieval import ObsidianRetriever


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _write_at(path: Path, text: str, mtime: float) -> None:
    _write(path, text)
    os.utime(path, (mtime, mtime))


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


def test_retrieve_returns_ranked_candidates_with_line_anchors_and_score_components(tmp_path):
    vault = tmp_path / "vault"
    db = tmp_path / "obsidian.sqlite"
    now = time.time()
    _write_at(
        vault / "Projects" / "Vehicles" / "Jeep.md",
        """---
title: Jeep Project
aliases: [Jeep shoot card, Wrangler]
tags: [jeep, project]
status: active
---
# Jeep Project
Overview for the Jeep build.
## Current status
The current Jeep status is that the shoot card is ready for the next video.
""",
        now,
    )
    _write_at(
        vault / "House" / "Septic.md",
        """---
title: Septic System
tags: [septic, house]
---
# Septic System
Service notes for the septic riser and tank.
""",
        now - 86400 * 120,
    )
    _write_at(
        vault / "Inbox.md",
        "# Inbox\nLink to [[Jeep shoot card]] for backlink evidence.\n",
        now,
    )

    index = ObsidianIndex(db)
    try:
        index.rebuild(vault)
    finally:
        index.close()

    retriever = ObsidianRetriever(db)
    try:
        payload = retriever.retrieve_existing_candidates(
            "Jeep current status",
            workflow="preflight",
            caller="test",
            top_k=2,
            vault_path=vault,
        )
    finally:
        retriever.close()

    json.dumps(payload)
    assert payload["query"] == "Jeep current status"
    assert payload["workflow"] == "preflight"
    assert payload["caller"] == "test"
    assert payload["recommended_action"] == "read_existing_candidate_before_side_effect"
    assert payload["confidence"] > 0
    assert payload["candidates"][0]["path"] == "Projects/Vehicles/Jeep.md"
    candidate = payload["candidates"][0]
    assert candidate["lines"] == {"start": 9, "end": 10}
    assert "shoot card" in candidate["snippet"]
    assert candidate["evidence"]["read_target"] == "Projects/Vehicles/Jeep.md:9-10"
    assert candidate["score_components"]["title_path_alias_tag_exactness"] > 0
    assert candidate["score_components"]["fts_bm25"] > 0
    assert candidate["score_components"]["recency"] > 0
    assert candidate["score_components"]["wikilink_backlink_hints"] > 0


def test_retrieve_redacts_sensitive_snippets_by_default_but_can_include_or_exclude(tmp_path):
    vault = tmp_path / "vault"
    db = tmp_path / "obsidian.sqlite"
    _write(
        vault / "Health" / "Zepbound.md",
        """---
title: Zepbound Plan
aliases: [GLP-1 plan]
tags: [zepbound, health]
---
# Zepbound Plan
Private Zepbound dose and pharmacy notes should not be dumped by default.
""",
    )
    index = ObsidianIndex(db)
    try:
        index.rebuild(vault)
    finally:
        index.close()

    retriever = ObsidianRetriever(db)
    try:
        redacted = retriever.retrieve_existing_candidates("Zepbound dose", vault_path=vault)
        included = retriever.retrieve_existing_candidates("Zepbound dose", vault_path=vault, include_sensitive="include")
        excluded = retriever.retrieve_existing_candidates("Zepbound dose", vault_path=vault, include_sensitive="exclude")
    finally:
        retriever.close()

    assert redacted["candidates"][0]["path"] == "Health/Zepbound.md"
    assert redacted["candidates"][0]["sensitivity"] == "sensitive"
    assert redacted["candidates"][0]["snippet"].startswith("[redacted: sensitive candidate")
    assert redacted["warnings"] == ["sensitive candidate snippet redacted: Health/Zepbound.md"]
    assert "Private Zepbound dose" in included["candidates"][0]["snippet"]
    assert excluded["candidates"] == []
    assert excluded["recommended_action"] == "no_existing_candidate_found"


def test_retrieve_no_match_returns_empty_candidates(tmp_path):
    vault = tmp_path / "vault"
    db = tmp_path / "obsidian.sqlite"
    _write(vault / "House" / "Septic.md", "# Septic\nPump schedule and tank notes.\n")
    index = ObsidianIndex(db)
    try:
        index.rebuild(vault)
    finally:
        index.close()

    retriever = ObsidianRetriever(db)
    try:
        payload = retriever.retrieve_existing_candidates("quantum banana", vault_path=vault)
    finally:
        retriever.close()

    assert payload["recommended_action"] == "no_existing_candidate_found"
    assert payload["confidence"] == 0.0
    assert payload["candidates"] == []
    assert payload["warnings"]
