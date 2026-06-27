"""Ranked Obsidian retrieval preflight over the local SQLite/FTS5 index."""

from __future__ import annotations

import json
import math
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

from plugins.obsidian_index.indexer import DEFAULT_VAULT_PATH, ObsidianIndex

_CURRENT_STATUS_TERMS = {
    "active",
    "current",
    "latest",
    "now",
    "open",
    "recent",
    "status",
    "today",
    "update",
}
_SENSITIVE_INCLUDE_POLICIES = {"include", "allow", "allowed", "true", "yes", "1"}
_SENSITIVE_EXCLUDE_POLICIES = {"exclude", "hide", "omit"}
_TOKEN_RE = re.compile(r"[\w-]+", re.UNICODE)


def _tokens(text: str) -> list[str]:
    return [match.group(0).casefold() for match in _TOKEN_RE.finditer(text)]


def _loads_json(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return default


def _fts_query(query: str) -> str:
    terms = []
    for term in _tokens(query):
        if len(term) < 2:
            continue
        escaped = term.replace('"', '""')
        terms.append(f'"{escaped}"')
    return " OR ".join(terms)


def _term_overlap_score(query_terms: set[str], text: str) -> float:
    if not query_terms:
        return 0.0
    haystack = set(_tokens(text))
    if not haystack:
        return 0.0
    return len(query_terms & haystack) / max(1, len(query_terms))


def _phrase_in(query: str, text: str) -> bool:
    query_norm = " ".join(_tokens(query))
    text_norm = " ".join(_tokens(text))
    return bool(query_norm and query_norm in text_norm)


def _recency_score(mtime: float, *, now: float | None = None) -> float:
    if not mtime:
        return 0.0
    now = now or time.time()
    age_days = max(0.0, (now - float(mtime)) / 86400.0)
    return math.exp(-age_days / 90.0)


def _confidence(score: float) -> float:
    if score <= 0:
        return 0.0
    return round(min(0.98, score / 8.0), 3)


def _last_modified(mtime: float) -> str:
    if not mtime:
        return ""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(mtime)))


def _snippet_for(chunk_text: str, query_terms: set[str], *, sensitive: bool, include_sensitive: bool) -> str:
    if sensitive and not include_sensitive:
        return "[redacted: sensitive candidate; read exact lines locally if needed]"

    lines = chunk_text.splitlines()
    if not lines:
        return ""
    selected_index = 0
    for index, line in enumerate(lines):
        if query_terms & set(_tokens(line)):
            selected_index = index
            break
    start = max(0, selected_index - 1)
    end = min(len(lines), selected_index + 2)
    snippet = "\n".join(lines[start:end]).strip()
    if len(snippet) > 500:
        snippet = snippet[:497].rstrip() + "..."
    return snippet


class ObsidianRetriever:
    """Read-only retrieval/ranking API for an existing Obsidian index."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.index = ObsidianIndex(db_path)
        self.conn = self.index.conn

    def close(self) -> None:
        self.index.close()

    def retrieve_existing_candidates(
        self,
        query: str,
        *,
        workflow: str | None = None,
        caller: str | None = None,
        top_k: int = 10,
        vault_path: str | Path = DEFAULT_VAULT_PATH,
        include_sensitive: str | bool = "redact",
    ) -> dict[str, Any]:
        return retrieve_existing_candidates(
            query,
            workflow=workflow,
            caller=caller,
            top_k=top_k,
            vault_path=vault_path,
            index_path=self.index.db_path,
            include_sensitive=include_sensitive,
            conn=self.conn,
        )


def retrieve_existing_candidates(
    query: str,
    *,
    workflow: str | None = None,
    caller: str | None = None,
    top_k: int = 10,
    vault_path: str | Path = DEFAULT_VAULT_PATH,
    index_path: str | Path | None = None,
    include_sensitive: str | bool = "redact",
    conn: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """Return strict JSON-serializable ranked candidates for a note query.

    ``include_sensitive`` accepts ``redact``/false (default), ``include``/true,
    or ``exclude``. Search and ranking stay local in all modes; the policy only
    controls whether sensitive snippets are returned or filtered from output.
    """

    query = (query or "").strip()
    top_k = max(1, min(int(top_k or 10), 50))
    policy = str(include_sensitive).casefold() if not isinstance(include_sensitive, bool) else str(include_sensitive).lower()
    allow_sensitive_snippets = include_sensitive is True or policy in _SENSITIVE_INCLUDE_POLICIES
    exclude_sensitive = policy in _SENSITIVE_EXCLUDE_POLICIES
    query_terms = set(_tokens(query))
    current_status_query = bool(query_terms & _CURRENT_STATUS_TERMS)
    warnings: list[str] = []

    owns_conn = conn is None
    if conn is None:
        index = ObsidianIndex(index_path)
        conn = index.conn
    else:
        index = None
    conn.row_factory = sqlite3.Row

    try:
        if not query:
            return {
                "query": query,
                "workflow": workflow or "",
                "caller": caller or "",
                "recommended_action": "no_query_provided",
                "confidence": 0.0,
                "candidates": [],
                "warnings": ["query is empty"],
            }

        fts_scores = _fetch_fts_scores(conn, query)
        notes = conn.execute(
            """
            SELECT path, title, aliases_json, tags_json, folder, type, status,
                   mtime, sensitivity
            FROM notes
            WHERE deleted = 0
            """
        ).fetchall()

        ranked: list[dict[str, Any]] = []
        for note in notes:
            sensitivity = str(note["sensitivity"] or "normal")
            if exclude_sensitive and sensitivity != "normal":
                continue
            aliases = [str(item) for item in _loads_json(note["aliases_json"], [])]
            tags = [str(item) for item in _loads_json(note["tags_json"], [])]
            fts_component = fts_scores.get(note["path"], 0.0)
            exact_component = _exact_component(query, query_terms, note, aliases, tags)
            folder_component = _folder_component(query_terms, note)
            recency_component = _recency_score(float(note["mtime"] or 0)) if current_status_query else 0.0
            link_component = _link_component(conn, str(note["path"]), query_terms)
            best_chunk = _best_chunk(conn, str(note["path"]), query_terms)
            chunk_component = best_chunk.pop("score")

            components = {
                "title_path_alias_tag_exactness": round(exact_component, 3),
                "fts_bm25": round(fts_component, 3),
                "folder_relevance": round(folder_component, 3),
                "recency": round(recency_component, 3),
                "wikilink_backlink_hints": round(link_component, 3),
                "chunk_term_overlap": round(chunk_component, 3),
            }
            score = (
                exact_component * 3.0
                + fts_component * 2.0
                + folder_component * 1.2
                + recency_component * 0.8
                + link_component * 1.0
                + chunk_component * 1.4
            )
            if score <= 0.05:
                continue

            sensitive = sensitivity != "normal"
            snippet = _snippet_for(
                best_chunk["chunk_text"],
                query_terms,
                sensitive=sensitive,
                include_sensitive=allow_sensitive_snippets,
            )
            ranked.append(
                {
                    "path": note["path"],
                    "title": note["title"],
                    "score": round(score, 3),
                    "score_components": components,
                    "lines": {"start": best_chunk["line_start"], "end": best_chunk["line_end"]},
                    "snippet": snippet,
                    "last_modified": _last_modified(float(note["mtime"] or 0)),
                    "sensitivity": sensitivity,
                    "evidence": {
                        "vault_path": str(Path(vault_path).expanduser()),
                        "index_path": str(index_path or getattr(index, "db_path", "") or ""),
                        "read_target": f"{note['path']}:{best_chunk['line_start']}-{best_chunk['line_end']}",
                        "aliases": aliases,
                        "tags": tags,
                        "folder": note["folder"],
                        "status": note["status"],
                    },
                }
            )

        ranked.sort(key=lambda item: item["score"], reverse=True)
        candidates = ranked[:top_k]
        for candidate in candidates:
            if candidate.get("sensitivity") != "normal" and not allow_sensitive_snippets:
                warnings.append(f"sensitive candidate snippet redacted: {candidate['path']}")
        top_score = float(candidates[0]["score"]) if candidates else 0.0
        confidence = _confidence(top_score)
        if not candidates:
            recommended_action = "no_existing_candidate_found"
            warnings.append("no indexed notes matched the query; consider creating a new note only after any required broader search")
        elif len(candidates) > 1 and candidates[1]["score"] >= top_score * 0.75:
            recommended_action = "review_multiple_candidates_before_side_effect"
        else:
            recommended_action = "read_existing_candidate_before_side_effect"

        return {
            "query": query,
            "workflow": workflow or "",
            "caller": caller or "",
            "recommended_action": recommended_action,
            "confidence": confidence,
            "candidates": candidates,
            "warnings": sorted(set(warnings)),
        }
    finally:
        if owns_conn and index is not None:
            index.close()


def _fetch_fts_scores(conn: sqlite3.Connection, query: str) -> dict[str, float]:
    match = _fts_query(query)
    if not match:
        return {}
    try:
        rows = conn.execute(
            """
            SELECT n.path, bm25(notes_fts, 4.0, 3.0, 2.0, 1.5, 1.0, 1.0) AS bm25_score
            FROM notes_fts
            JOIN notes n ON n.path = notes_fts.path
            WHERE notes_fts MATCH ? AND n.deleted = 0
            """,
            (match,),
        ).fetchall()
    except sqlite3.Error:
        return {}

    scores: dict[str, float] = {}
    for row in rows:
        raw = float(row["bm25_score"] or 0.0)
        scores[str(row["path"])] = 1.0 / (1.0 + max(0.0, raw + 10.0)) if raw > 0 else min(1.0, abs(raw) + 0.25)
    return scores


def _exact_component(query: str, query_terms: set[str], note: sqlite3.Row, aliases: list[str], tags: list[str]) -> float:
    title = str(note["title"] or "")
    path = str(note["path"] or "")
    fields = [title, path, *aliases, *tags]
    score = 0.0
    if _phrase_in(query, title):
        score += 1.0
    if _phrase_in(query, path):
        score += 0.8
    if any(_phrase_in(query, alias) for alias in aliases):
        score += 0.9
    if any(term in {tag.casefold() for tag in tags} for term in query_terms):
        score += 0.7
    score += 0.4 * max((_term_overlap_score(query_terms, field) for field in fields), default=0.0)
    return min(2.0, score)


def _folder_component(query_terms: set[str], note: sqlite3.Row) -> float:
    folder = str(note["folder"] or "")
    status = str(note["status"] or "")
    note_type = str(note["type"] or "")
    score = 0.7 * _term_overlap_score(query_terms, folder)
    score += 0.2 * _term_overlap_score(query_terms, status)
    score += 0.2 * _term_overlap_score(query_terms, note_type)
    return min(1.0, score)


def _link_component(conn: sqlite3.Connection, note_path: str, query_terms: set[str]) -> float:
    incoming = conn.execute(
        """
        SELECT l.wikilink_target, l.source_path, n.title AS source_title
        FROM links l
        LEFT JOIN notes n ON n.path = l.source_path
        WHERE l.resolved_target_path = ?
        LIMIT 25
        """,
        (note_path,),
    ).fetchall()
    outgoing = conn.execute(
        """
        SELECT wikilink_target, resolved_target_path
        FROM links
        WHERE source_path = ?
        LIMIT 25
        """,
        (note_path,),
    ).fetchall()
    score = 0.0
    if incoming:
        score += min(0.4, len(incoming) * 0.08)
    texts = []
    for row in [*incoming, *outgoing]:
        texts.extend(str(value or "") for value in row)
    score += 0.6 * max((_term_overlap_score(query_terms, text) for text in texts), default=0.0)
    return min(1.0, score)


def _best_chunk(conn: sqlite3.Connection, note_path: str, query_terms: set[str]) -> dict[str, Any]:
    rows = conn.execute(
        """
        SELECT heading_path, line_start, line_end, chunk_text
        FROM chunks
        WHERE note_path = ?
        ORDER BY line_start
        """,
        (note_path,),
    ).fetchall()
    if not rows:
        return {"heading_path": "", "line_start": 1, "line_end": 1, "chunk_text": "", "score": 0.0}
    best: dict[str, Any] | None = None
    best_score = -1.0
    for row in rows:
        text = f"{row['heading_path']}\n{row['chunk_text']}"
        score = _term_overlap_score(query_terms, text)
        if score > best_score:
            best_score = score
            best = {
                "heading_path": row["heading_path"],
                "line_start": int(row["line_start"]),
                "line_end": int(row["line_end"]),
                "chunk_text": row["chunk_text"],
                "score": score,
            }
    assert best is not None
    return best
