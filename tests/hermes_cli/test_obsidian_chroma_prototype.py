from __future__ import annotations

import sys

import pytest

from hermes_cli.obsidian_chroma_prototype import (
    ChromaPrototypeConfig,
    FEATURE_FLAG_ENV,
    ObsidianChromaPrototypeError,
    Phase1ChunkRecord,
    build_hybrid_candidate,
    cloud_snippet_for,
    default_config_from_env,
    require_enabled,
    upsert_phase1_chunks,
)


class FakeCollection:
    def __init__(self) -> None:
        self.payload = None

    def upsert(self, **kwargs):
        self.payload = kwargs


def test_phase1_chunk_row_becomes_stable_chroma_record():
    chunk = Phase1ChunkRecord.from_phase1_row(
        {
            "note_path": "Business/Jeep.md",
            "title": "Jeep Overview",
            "heading_path": "Plan > Shoot card",
            "line_start": 10,
            "line_end": 18,
            "chunk_text": "Jeep overview shoot plan",
            "chunk_hash": "abc123",
            "sha256": "note-sha",
            "tags": ["jeep", "video"],
            "aliases": "TJ overview, Wrangler plan",
            "folder": "Business",
            "mtime": 1782500000.0,
            "git_head": "deadbeef",
            "sensitivity": "low",
        }
    )

    metadata = chunk.to_chroma_metadata()

    assert chunk.path == "Business/Jeep.md"
    assert chunk.stable_id == Phase1ChunkRecord.from_phase1_row(
        {
            "path": "Business/Jeep.md",
            "line_start": 10,
            "line_end": 18,
            "chunk_hash": "abc123",
            "chunk_text": "different text does not affect ID",
        }
    ).stable_id
    assert metadata["tags"] == "jeep,video"
    assert metadata["aliases"] == "TJ overview,Wrangler plan"
    assert metadata["is_sensitive"] is False


def test_upsert_phase1_chunks_uses_documents_metadata_and_ids():
    collection = FakeCollection()
    chunk = Phase1ChunkRecord(
        path="Health/Zepbound.md",
        title="Zepbound weekly update",
        heading_path="Week 3",
        line_start=5,
        line_end=9,
        chunk_text="Private health update",
        chunk_hash="hash",
        sensitivity="health",
    )

    assert upsert_phase1_chunks(collection, [chunk]) == 1
    assert collection.payload is not None

    assert collection.payload["ids"] == [chunk.stable_id]
    assert collection.payload["documents"] == ["Private health update"]
    assert collection.payload["metadatas"][0]["path"] == "Health/Zepbound.md"
    assert collection.payload["metadatas"][0]["is_sensitive"] is True


def test_sensitive_chunk_is_indexable_but_cloud_snippet_is_withheld_by_default():
    chunk = Phase1ChunkRecord(
        path="Health/Zepbound.md",
        title="Zepbound weekly update",
        heading_path="Status",
        line_start=3,
        line_end=7,
        chunk_text="weight and medication details",
        chunk_hash="hash",
        sensitivity="health",
    )

    snippet, allowed, warnings = cloud_snippet_for(chunk)
    candidate = build_hybrid_candidate(
        chunk,
        vector_distance=0.2,
        fts_score=0.8,
        title_score=1.0,
        recency_score=0.9,
    )

    assert allowed is False
    assert "withheld" in snippet
    assert warnings == ("sensitive_snippet_withheld",)
    assert candidate.cloud_snippet_allowed is False
    assert candidate.warnings == ("sensitive_snippet_withheld",)
    assert candidate.score_components["semantic"] == pytest.approx(0.27)
    assert candidate.score_components["sensitivity"] < 0
    assert candidate.score > 0


def test_sensitive_snippet_can_be_included_for_explicit_local_use():
    chunk = Phase1ChunkRecord(
        path="Fertility Journey/Note.md",
        title="Fertility note",
        heading_path="",
        line_start=1,
        line_end=2,
        chunk_text="explicitly requested local context",
        chunk_hash="hash",
        sensitivity="fertility",
    )

    snippet, allowed, warnings = cloud_snippet_for(chunk, include_sensitive=True)

    assert snippet == "explicitly requested local context"
    assert allowed is True
    assert warnings == ()


def test_feature_gate_defaults_off_and_does_not_require_chromadb(monkeypatch):
    monkeypatch.delenv(FEATURE_FLAG_ENV, raising=False)
    sys.modules.pop("chromadb", None)

    config = default_config_from_env()

    assert config.enabled is False
    with pytest.raises(ObsidianChromaPrototypeError, match="disabled"):
        require_enabled(ChromaPrototypeConfig(enabled=False))


def test_feature_gate_reads_env(monkeypatch, tmp_path):
    monkeypatch.setenv(FEATURE_FLAG_ENV, "true")
    monkeypatch.setenv("HERMES_OBSIDIAN_CHROMA_PATH", str(tmp_path / "chroma"))
    monkeypatch.setenv("HERMES_OBSIDIAN_CHROMA_EMBEDDING_MODEL", "local/model")
    monkeypatch.setenv("HERMES_OBSIDIAN_CHROMA_COLLECTION", "test_collection")

    config = default_config_from_env()

    assert config.enabled is True
    assert config.resolved_persist_dir == tmp_path / "chroma"
    assert config.embedding_model == "local/model"
    assert config.collection_name == "test_collection"
