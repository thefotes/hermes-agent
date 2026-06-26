"""Optional Chroma prototype helpers for Obsidian semantic retrieval.

This module is intentionally not wired into the default Hermes runtime.  It is a
Phase 2 spike that consumes the Phase 1 SQLite/FTS chunk contract and can be
used by a future plugin or CLI lane after the deterministic preflight lands.

Privacy constraints:
- The default configuration is disabled.
- Chroma and sentence-transformers are imported lazily only after an explicit
  opt-in feature flag/config value.
- The recommended embedding function is local sentence-transformers; this
  module does not call cloud embedding APIs for vault content.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

from hermes_constants import get_hermes_home


FEATURE_FLAG_ENV = "HERMES_OBSIDIAN_CHROMA_ENABLED"
DEFAULT_COLLECTION_NAME = "obsidian_chunks_v1"
DEFAULT_LOCAL_EMBEDDING_MODEL = "BAAI/bge-small-en-v1.5"
SENSITIVE_LEVELS = {"fertility", "health", "private", "sensitive", "restricted"}


class ObsidianChromaPrototypeError(RuntimeError):
    """Raised when the optional Chroma prototype cannot run."""


@dataclass(frozen=True)
class ChromaPrototypeConfig:
    """Runtime settings for the optional Chroma lane."""

    enabled: bool = False
    persist_dir: Path | None = None
    collection_name: str = DEFAULT_COLLECTION_NAME
    embedding_model: str = DEFAULT_LOCAL_EMBEDDING_MODEL

    @property
    def resolved_persist_dir(self) -> Path:
        return self.persist_dir or get_hermes_home() / "state" / "obsidian-index" / "chroma"


@dataclass(frozen=True)
class Phase1ChunkRecord:
    """Subset of the Phase 1 chunk schema needed by Chroma.

    The Phase 1 SQLite baseline remains source-of-truth for exact paths, FTS,
    metadata, line anchors, and sensitivity.  Chroma stores a parallel semantic
    index keyed by this contract.
    """

    path: str
    title: str
    heading_path: str
    line_start: int
    line_end: int
    chunk_text: str
    chunk_hash: str
    note_sha256: str = ""
    tags: tuple[str, ...] = ()
    aliases: tuple[str, ...] = ()
    folder: str = ""
    mtime: float = 0.0
    git_head: str = ""
    sensitivity: str = "low"

    @classmethod
    def from_phase1_row(cls, row: Mapping[str, Any]) -> "Phase1ChunkRecord":
        """Build from a dict/SQLite row matching the Phase 1 contract."""

        def _tuple(value: Any) -> tuple[str, ...]:
            if value is None:
                return ()
            if isinstance(value, str):
                return tuple(part.strip() for part in value.split(",") if part.strip())
            return tuple(str(part).strip() for part in value if str(part).strip())

        return cls(
            path=str(row.get("path") or row.get("note_path") or ""),
            title=str(row.get("title") or ""),
            heading_path=str(row.get("heading_path") or ""),
            line_start=int(row.get("line_start") or 0),
            line_end=int(row.get("line_end") or 0),
            chunk_text=str(row.get("chunk_text") or row.get("text") or ""),
            chunk_hash=str(row.get("chunk_hash") or ""),
            note_sha256=str(row.get("sha256") or row.get("note_sha256") or ""),
            tags=_tuple(row.get("tags")),
            aliases=_tuple(row.get("aliases")),
            folder=str(row.get("folder") or ""),
            mtime=float(row.get("mtime") or 0.0),
            git_head=str(row.get("git_head") or ""),
            sensitivity=str(row.get("sensitivity") or "low").lower(),
        )

    @property
    def stable_id(self) -> str:
        raw = f"{self.path}\0{self.line_start}\0{self.line_end}\0{self.chunk_hash}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def to_chroma_metadata(self) -> dict[str, str | int | float | bool]:
        """Return Chroma-safe scalar metadata values."""

        return {
            "path": self.path,
            "title": self.title,
            "heading_path": self.heading_path,
            "line_start": self.line_start,
            "line_end": self.line_end,
            "chunk_hash": self.chunk_hash,
            "note_sha256": self.note_sha256,
            "tags": ",".join(self.tags),
            "aliases": ",".join(self.aliases),
            "folder": self.folder,
            "mtime": self.mtime,
            "git_head": self.git_head,
            "sensitivity": self.sensitivity,
            "is_sensitive": is_sensitive(self.sensitivity),
        }


@dataclass(frozen=True)
class HybridWeights:
    """Weights for the Phase 2 hybrid ranking sketch."""

    semantic: float = 0.30
    fts: float = 0.30
    title: float = 0.15
    path: float = 0.08
    tag: float = 0.07
    recency: float = 0.05
    link: float = 0.05
    sensitivity_penalty: float = 0.05


@dataclass(frozen=True)
class HybridCandidate:
    path: str
    title: str
    score: float
    score_components: dict[str, float]
    lines: tuple[int, int]
    snippet: str
    last_modified: float
    sensitivity: str
    warnings: tuple[str, ...] = field(default_factory=tuple)
    cloud_snippet_allowed: bool = True


def is_enabled_from_env() -> bool:
    return os.environ.get(FEATURE_FLAG_ENV, "").strip().lower() in {"1", "true", "yes", "on"}


def default_config_from_env() -> ChromaPrototypeConfig:
    """Create config from env without making Chroma a default dependency."""

    persist_dir = os.environ.get("HERMES_OBSIDIAN_CHROMA_PATH", "").strip()
    embedding_model = os.environ.get("HERMES_OBSIDIAN_CHROMA_EMBEDDING_MODEL", "").strip()
    collection = os.environ.get("HERMES_OBSIDIAN_CHROMA_COLLECTION", "").strip()
    return ChromaPrototypeConfig(
        enabled=is_enabled_from_env(),
        persist_dir=Path(persist_dir).expanduser() if persist_dir else None,
        collection_name=collection or DEFAULT_COLLECTION_NAME,
        embedding_model=embedding_model or DEFAULT_LOCAL_EMBEDDING_MODEL,
    )


def require_enabled(config: ChromaPrototypeConfig) -> None:
    if not config.enabled:
        raise ObsidianChromaPrototypeError(
            f"Chroma Obsidian prototype is disabled; set {FEATURE_FLAG_ENV}=1 "
            "or pass ChromaPrototypeConfig(enabled=True)."
        )


def get_chroma_collection(config: ChromaPrototypeConfig | None = None) -> Any:
    """Return a Chroma collection, importing optional deps only when enabled."""

    config = config or default_config_from_env()
    require_enabled(config)
    try:
        import chromadb  # type: ignore[import-not-found]
        from chromadb.utils import embedding_functions  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - exercised only without deps
        raise ObsidianChromaPrototypeError(
            "Install optional runtime deps locally before enabling this prototype: "
            "chromadb and sentence-transformers. Do not configure cloud embedding "
            "functions for private vault content."
        ) from exc

    embedding_function = embedding_functions.SentenceTransformerEmbeddingFunction(
        model_name=config.embedding_model
    )
    client = chromadb.PersistentClient(path=str(config.resolved_persist_dir))
    return client.get_or_create_collection(
        name=config.collection_name,
        embedding_function=embedding_function,
        metadata={"hnsw:space": "cosine"},
    )


def upsert_phase1_chunks(collection: Any, chunks: Iterable[Phase1ChunkRecord]) -> int:
    """Upsert Phase 1 chunk rows into a Chroma collection."""

    records = list(chunks)
    if not records:
        return 0
    collection.upsert(
        ids=[record.stable_id for record in records],
        documents=[record.chunk_text for record in records],
        metadatas=[record.to_chroma_metadata() for record in records],
    )
    return len(records)


def chroma_distance_to_similarity(distance: float | None) -> float:
    """Convert Chroma cosine distance to a normalized similarity score."""

    if distance is None:
        return 0.0
    # Chroma cosine distance is normally 0 for identical and up to ~2.  Map to
    # 1..0 while clamping odd backend/plugin values defensively.
    return max(0.0, min(1.0, 1.0 - (float(distance) / 2.0)))


def is_sensitive(sensitivity: str | None) -> bool:
    return (sensitivity or "").strip().lower() in SENSITIVE_LEVELS


def cloud_snippet_for(chunk: Phase1ChunkRecord, include_sensitive: bool = False) -> tuple[str, bool, tuple[str, ...]]:
    """Return a cloud-safe snippet and warnings for a candidate."""

    if is_sensitive(chunk.sensitivity) and not include_sensitive:
        return (
            "[sensitive snippet withheld; read the exact local file and line range only if the user asked for this context]",
            False,
            ("sensitive_snippet_withheld",),
        )
    return (chunk.chunk_text[:600], True, ())


def hybrid_score_components(
    *,
    vector_similarity: float,
    fts_score: float,
    title_score: float = 0.0,
    path_score: float = 0.0,
    tag_score: float = 0.0,
    recency_score: float = 0.0,
    link_score: float = 0.0,
    sensitivity: str = "low",
    weights: HybridWeights = HybridWeights(),
) -> dict[str, float]:
    """Compute weighted hybrid score components.

    Sensitivity is modeled as an output/exposure control, not an indexing ban.
    A small penalty helps generic queries avoid private collateral matches, while
    explicit sensitive queries can still pass ``include_sensitive=True`` and read
    locally in the caller.
    """

    components = {
        "semantic": weights.semantic * max(0.0, min(1.0, vector_similarity)),
        "fts": weights.fts * max(0.0, min(1.0, fts_score)),
        "title": weights.title * max(0.0, min(1.0, title_score)),
        "path": weights.path * max(0.0, min(1.0, path_score)),
        "tag": weights.tag * max(0.0, min(1.0, tag_score)),
        "recency": weights.recency * max(0.0, min(1.0, recency_score)),
        "link": weights.link * max(0.0, min(1.0, link_score)),
        "sensitivity": -weights.sensitivity_penalty if is_sensitive(sensitivity) else 0.0,
    }
    components["total"] = max(0.0, min(1.0, sum(components.values())))
    return {key: round(value, 4) for key, value in components.items()}


def build_hybrid_candidate(
    chunk: Phase1ChunkRecord,
    *,
    vector_distance: float | None,
    fts_score: float,
    title_score: float = 0.0,
    path_score: float = 0.0,
    tag_score: float = 0.0,
    recency_score: float = 0.0,
    link_score: float = 0.0,
    include_sensitive: bool = False,
) -> HybridCandidate:
    """Merge Chroma similarity with Phase 1 retrieval signals."""

    similarity = chroma_distance_to_similarity(vector_distance)
    components = hybrid_score_components(
        vector_similarity=similarity,
        fts_score=fts_score,
        title_score=title_score,
        path_score=path_score,
        tag_score=tag_score,
        recency_score=recency_score,
        link_score=link_score,
        sensitivity=chunk.sensitivity,
    )
    snippet, cloud_allowed, warnings = cloud_snippet_for(chunk, include_sensitive=include_sensitive)
    return HybridCandidate(
        path=chunk.path,
        title=chunk.title,
        score=components["total"],
        score_components=components,
        lines=(chunk.line_start, chunk.line_end),
        snippet=snippet,
        last_modified=chunk.mtime,
        sensitivity=chunk.sensitivity,
        warnings=warnings,
        cloud_snippet_allowed=cloud_allowed,
    )
