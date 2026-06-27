---
title: Obsidian Chroma Semantic Retrieval Prototype
sidebar_label: Obsidian Chroma Prototype
---

# Obsidian Chroma Semantic Retrieval Prototype

This is the Phase 2 design spike for adding a Chroma-backed semantic retrieval lane to Peter's local-first Obsidian retrieval plan. It is deliberately optional and not part of the production retrieval preflight yet.

The active architecture note is outside this repo at:

`/home/pfoti/Documents/obsidian-vault/Server Projects/Obsidian RAG and Local LLM Retrieval Plan.md`

## Status and recommendation

Keep Chroma behind a follow-up task until Phase 1 lands and its SQLite + FTS5 chunk schema is stable. Phase 1 remains the production baseline because it provides deterministic exact paths, line anchors, FTS/BM25, sensitivity labels, and auditable retrieval-decision logs.

The prototype helper lives in `hermes_cli/obsidian_chroma_prototype.py`. It does not register a core model tool, does not add a base dependency, and does not run unless explicitly enabled.

## Feature gate

Default: disabled.

Runtime opt-in for local experiments:

```bash
export HERMES_OBSIDIAN_CHROMA_ENABLED=1
export HERMES_OBSIDIAN_CHROMA_PATH=/home/pfoti/.hermes/state/obsidian-index/chroma
export HERMES_OBSIDIAN_CHROMA_EMBEDDING_MODEL=BAAI/bge-small-en-v1.5
```

The default Chroma path is profile-aware:

`$HERMES_HOME/state/obsidian-index/chroma`

For Peter's default profile that resolves to:

`/home/pfoti/.hermes/state/obsidian-index/chroma`

## Optional runtime dependencies

Do not put Chroma or sentence-transformers in Hermes core dependencies for this prototype. Install them only in the local environment used for the spike, for example in the repo venv:

```bash
uv pip install chromadb sentence-transformers
```

If this graduates into a user-facing feature, add a narrowly scoped optional extra or lazy-install path with exact pins/upper bounds according to the dependency policy, then regenerate `uv.lock`.

## Embedding model choice

Use a local sentence-transformers model, not a cloud embedding API, for private vault content.

Recommended starting model:

`BAAI/bge-small-en-v1.5`

Rationale:

- Runs locally through sentence-transformers.
- Small enough for CPU/GX10-class experiments while still stronger than the default MiniLM baseline for semantic retrieval.
- Produces compact 384-dimensional embeddings suitable for a local Chroma store.
- Avoids broad cloud exposure of private vault chunks.

Operational constraints:

- The first model download may contact Hugging Face unless the model is already cached or preloaded locally. For strict offline/private runs, pre-download the model into a local cache and set the relevant Hugging Face cache environment before indexing.
- Indexing stores note chunk text and embeddings locally under the Chroma persist directory. Treat that directory as private vault-derived state.
- Do not configure `OpenAIEmbeddingFunction`, hosted Hugging Face APIs, or any cloud embedding function for Peter's private vault.

## Phase 1 chunk contract consumed by Chroma

The Chroma lane consumes Phase 1 chunk rows; it does not replace the SQLite source of truth.

Required fields:

| Field | Purpose |
| --- | --- |
| `path` / `note_path` | Exact note path returned to Hermes before side effects. |
| `title` | Title/name signal for hybrid scoring. |
| `heading_path` | Section context and citation evidence. |
| `line_start`, `line_end` | Mandatory exact line anchors. |
| `chunk_text` | Local text embedded into Chroma. |
| `chunk_hash` | Stable chunk identity and incremental refresh. |
| `sha256` / `note_sha256` | Note revision identity. |
| `tags`, `aliases`, `folder` | Metadata filters and hybrid score features. |
| `mtime`, `git_head` | Recency/staleness and audit evidence. |
| `sensitivity` | Local privacy/exposure control. |

`Phase1ChunkRecord.to_chroma_metadata()` keeps Chroma metadata scalar-only and preserves sensitivity as both `sensitivity` and `is_sensitive`.

## Hybrid scoring sketch

Chroma contributes semantic candidate expansion. The production preflight should still merge it with deterministic Phase 1 signals:

| Component | Initial weight | Source |
| --- | ---: | --- |
| Semantic similarity | 0.30 | Chroma cosine distance converted to similarity. |
| FTS/BM25 | 0.30 | Phase 1 SQLite FTS5 retrieval. |
| Title/alias exactness | 0.15 | Phase 1 notes metadata. |
| Path/folder match | 0.08 | Phase 1 note path/folder metadata. |
| Tag match | 0.07 | Phase 1 tags/frontmatter. |
| Recency | 0.05 | `mtime`/git metadata, boosted for current-status queries. |
| Wikilink/backlink | 0.05 | Phase 1 links table once available. |
| Sensitivity adjustment | -0.05 | Output-safety nudge for generic queries, not an indexing ban. |

Sensitivity handling is local-first:

- Sensitive chunks may be indexed and ranked locally.
- Default cloud-facing candidate output withholds broad sensitive snippets and returns path, line range, score, sensitivity, and a warning.
- If the user explicitly asks for sensitive context, the main Hermes agent should read the exact local file/line range and include only the narrow verified context needed.

## Prototype flow

Future integration can look like this after Phase 1 lands:

1. Phase 1 indexer updates SQLite/FTS and emits changed chunk rows.
2. Optional Chroma lane upserts `Phase1ChunkRecord` rows into collection `obsidian_chunks_v1`.
3. Retrieval preflight runs FTS and Chroma in parallel.
4. Hybrid scorer merges vector similarity with FTS/title/path/tag/recency/link/sensitivity signals.
5. Main Hermes receives compact candidates with exact paths and line anchors, then reads exact files before any note/task side effect.
6. Retrieval decisions remain logged in the Phase 1 JSONL decision log.

## Minimal smoke script

After optional deps are installed and Phase 1 can provide rows, a local smoke can use the helper module directly:

```python
from hermes_cli.obsidian_chroma_prototype import (
    Phase1ChunkRecord,
    default_config_from_env,
    get_chroma_collection,
    upsert_phase1_chunks,
)

collection = get_chroma_collection(default_config_from_env())
rows = [Phase1ChunkRecord.from_phase1_row(row) for row in phase1_rows]
print(upsert_phase1_chunks(collection, rows))
```

This is intentionally a spike API, not a stable public command.
