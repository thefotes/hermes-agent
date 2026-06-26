"""Read-only Obsidian vault SQLite/FTS5 indexer.

The indexer never writes to the vault. All durable state is kept in a
Hermes-owned SQLite database, defaulting to the default Hermes root's
``state/obsidian-index/obsidian.sqlite`` path.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

import yaml

from hermes_constants import get_default_hermes_root

DEFAULT_VAULT_PATH = Path("/home/pfoti/Documents/obsidian-vault")
SENSITIVE_FOLDERS = ("Fertility Journey", "Health")
_FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.DOTALL)
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_WIKILINK_RE = re.compile(r"!?(?<!\\)\[\[([^\]\n]+)\]\]")
_TAG_RE = re.compile(r"(?<![\w/])#([A-Za-z0-9_/-]+)")


@dataclass(frozen=True)
class ParsedNote:
    path: str
    title: str
    frontmatter: dict[str, Any]
    aliases: list[str]
    tags: list[str]
    folder: str
    note_type: str
    status: str
    size: int
    mtime: float
    sha256: str
    git_head: str
    sensitivity: str
    headings: list[dict[str, Any]]
    chunks: list[dict[str, Any]]
    links: list[str]


def default_index_db_path() -> Path:
    """Return the default index database path.

    The Obsidian vault is user-global rather than profile-local, so the Phase 1
    index is anchored under the default Hermes root even when a worker profile
    is executing the build.
    """

    return get_default_hermes_root() / "state" / "obsidian-index" / "obsidian.sqlite"


def resolve_index_db_path(path: str | Path | None = None) -> Path:
    if path:
        return Path(path).expanduser()
    return default_index_db_path()


def _json_dumps(value: Any) -> str:
    # PyYAML returns native date/datetime objects for common Obsidian
    # frontmatter values such as ``date: 2026-06-26``. Persist them as stable
    # strings rather than rejecting an otherwise indexable note.
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _as_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return []
        # Obsidian users often write comma-separated aliases/tags in YAML.
        return [part.strip() for part in stripped.split(",") if part.strip()]
    return [str(value).strip()] if str(value).strip() else []


def _extract_frontmatter(text: str) -> tuple[dict[str, Any], int]:
    match = _FRONTMATTER_RE.match(text)
    if not match:
        return {}, 0
    raw = match.group(1)
    try:
        parsed = yaml.safe_load(raw) or {}
    except yaml.YAMLError:
        parsed = {"_parse_error": raw}
    if not isinstance(parsed, dict):
        parsed = {"value": parsed}
    frontmatter_end_line = text[: match.end()].count("\n")
    return parsed, frontmatter_end_line


def _normalize_tag(tag: str) -> str:
    return tag.strip().lstrip("#")


def _note_title(relative_path: str, frontmatter: dict[str, Any], headings: list[dict[str, Any]]) -> str:
    fm_title = frontmatter.get("title")
    if fm_title:
        return str(fm_title).strip().strip('"')
    for heading in headings:
        if heading["level"] == 1:
            return str(heading["text"])
    return Path(relative_path).stem


def _sensitivity_for(relative_path: str) -> str:
    parts = Path(relative_path).parts
    for folder in SENSITIVE_FOLDERS:
        if parts and parts[0].casefold() == folder.casefold():
            return "sensitive"
    return "normal"


def _git_head(vault_path: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(vault_path), "rev-parse", "HEAD"],
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if result.returncode != 0:
        return ""
    return result.stdout.strip()


def _iter_markdown(vault_path: Path) -> Iterable[Path]:
    yield from sorted(path for path in vault_path.rglob("*.md") if path.is_file())


def _hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _hash_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _parse_headings(lines: list[str], frontmatter_end_line: int) -> list[dict[str, Any]]:
    headings: list[dict[str, Any]] = []
    current_h1 = ""
    current_h2 = ""
    for index, line in enumerate(lines, start=1):
        if index <= frontmatter_end_line:
            continue
        match = _HEADING_RE.match(line.rstrip())
        if not match:
            continue
        level = len(match.group(1))
        text = match.group(2).strip()
        if level == 1:
            current_h1 = text
            current_h2 = ""
        elif level == 2:
            current_h2 = text
        path_parts = [part for part in (current_h1, current_h2) if part]
        if level > 2:
            path_parts.append(text)
        headings.append(
            {
                "level": level,
                "text": text,
                "line": index,
                "path": " > ".join(path_parts) if path_parts else text,
            }
        )
    return headings


def _chunk_sections(lines: list[str], headings: list[dict[str, Any]], frontmatter_end_line: int) -> list[dict[str, Any]]:
    section_heads = [h for h in headings if h["level"] in (1, 2)]
    if not section_heads:
        start = frontmatter_end_line + 1
        body = "\n".join(lines[start - 1 :]).strip()
        if not body:
            return []
        return [
            {
                "heading_path": "",
                "line_start": start,
                "line_end": len(lines),
                "chunk_text": body,
                "chunk_hash": _hash_text(body),
            }
        ]

    chunks: list[dict[str, Any]] = []
    for pos, heading in enumerate(section_heads):
        start = int(heading["line"])
        end = int(section_heads[pos + 1]["line"]) - 1 if pos + 1 < len(section_heads) else len(lines)
        text = "\n".join(lines[start - 1 : end]).strip()
        if not text:
            continue
        chunks.append(
            {
                "heading_path": str(heading["path"]),
                "line_start": start,
                "line_end": end,
                "chunk_text": text,
                "chunk_hash": _hash_text(text),
            }
        )
    return chunks


def _extract_links(text: str) -> list[str]:
    targets: list[str] = []
    seen: set[str] = set()
    for match in _WIKILINK_RE.finditer(text):
        raw = match.group(1).strip()
        target = raw.split("|", 1)[0].split("#", 1)[0].strip()
        if target and target not in seen:
            targets.append(target)
            seen.add(target)
    return targets


def parse_note(path: Path, vault_path: Path, git_head: str = "") -> ParsedNote:
    vault_path = vault_path.resolve()
    data = path.read_bytes()
    text = data.decode("utf-8", errors="replace")
    relative = path.resolve().relative_to(vault_path).as_posix()
    stat = path.stat()
    frontmatter, frontmatter_end_line = _extract_frontmatter(text)
    lines = text.splitlines()
    headings = _parse_headings(lines, frontmatter_end_line)
    fm_tags = [_normalize_tag(t) for t in _as_list(frontmatter.get("tags"))]
    inline_tags = [_normalize_tag(m.group(1)) for m in _TAG_RE.finditer(text)]
    tags = sorted({tag for tag in [*fm_tags, *inline_tags] if tag})
    aliases = _as_list(frontmatter.get("aliases") or frontmatter.get("alias"))
    title = _note_title(relative, frontmatter, headings)
    return ParsedNote(
        path=relative,
        title=title,
        frontmatter=frontmatter,
        aliases=aliases,
        tags=tags,
        folder=Path(relative).parent.as_posix() if Path(relative).parent.as_posix() != "." else "",
        note_type=str(frontmatter.get("type") or ""),
        status=str(frontmatter.get("status") or ""),
        size=stat.st_size,
        mtime=stat.st_mtime,
        sha256=_hash_bytes(data),
        git_head=git_head,
        sensitivity=_sensitivity_for(relative),
        headings=headings,
        chunks=_chunk_sections(lines, headings, frontmatter_end_line),
        links=_extract_links(text),
    )


_SCHEMA = """
CREATE TABLE IF NOT EXISTS notes (
    path TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '',
    frontmatter_json TEXT NOT NULL DEFAULT '{}',
    aliases_json TEXT NOT NULL DEFAULT '[]',
    tags_json TEXT NOT NULL DEFAULT '[]',
    folder TEXT NOT NULL DEFAULT '',
    type TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT '',
    size INTEGER NOT NULL DEFAULT 0,
    mtime REAL NOT NULL DEFAULT 0,
    sha256 TEXT NOT NULL DEFAULT '',
    git_head TEXT NOT NULL DEFAULT '',
    sensitivity TEXT NOT NULL DEFAULT 'normal',
    deleted INTEGER NOT NULL DEFAULT 0,
    indexed_at REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    note_path TEXT NOT NULL REFERENCES notes(path) ON DELETE CASCADE,
    heading_path TEXT NOT NULL DEFAULT '',
    line_start INTEGER NOT NULL,
    line_end INTEGER NOT NULL,
    chunk_text TEXT NOT NULL,
    chunk_hash TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS links (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_path TEXT NOT NULL REFERENCES notes(path) ON DELETE CASCADE,
    wikilink_target TEXT NOT NULL,
    resolved_target_path TEXT
);

CREATE VIRTUAL TABLE IF NOT EXISTS notes_fts USING fts5(
    path UNINDEXED,
    title,
    aliases,
    tags,
    headings,
    chunk_text,
    frontmatter
);

CREATE INDEX IF NOT EXISTS idx_notes_deleted ON notes(deleted);
CREATE INDEX IF NOT EXISTS idx_notes_sha256 ON notes(sha256);
CREATE INDEX IF NOT EXISTS idx_chunks_note_path ON chunks(note_path);
CREATE INDEX IF NOT EXISTS idx_links_source_path ON links(source_path);
CREATE INDEX IF NOT EXISTS idx_links_target ON links(resolved_target_path);
"""


class ObsidianIndex:
    """SQLite-backed index for an Obsidian vault."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = resolve_index_db_path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path), timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.executescript(_SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def rebuild(self, vault_path: str | Path = DEFAULT_VAULT_PATH) -> dict[str, Any]:
        self._clear()
        return self.update(vault_path=vault_path)

    def update(self, vault_path: str | Path = DEFAULT_VAULT_PATH) -> dict[str, Any]:
        started = time.perf_counter()
        vault = Path(vault_path).expanduser().resolve()
        if not vault.exists() or not vault.is_dir():
            raise FileNotFoundError(f"Obsidian vault not found: {vault}")

        git_head = _git_head(vault)
        current_files = {path.resolve().relative_to(vault).as_posix(): path for path in _iter_markdown(vault)}
        existing = {
            row["path"]: row
            for row in self.conn.execute("SELECT path, mtime, sha256, deleted FROM notes").fetchall()
        }

        resolver = self._build_resolver(vault, current_files)
        inserted = updated = unchanged = 0
        for rel_path, file_path in current_files.items():
            data = file_path.read_bytes()
            stat = file_path.stat()
            sha = _hash_bytes(data)
            row = existing.get(rel_path)
            if row and int(row["deleted"]) == 0 and row["sha256"] == sha and float(row["mtime"]) == stat.st_mtime:
                unchanged += 1
                continue
            parsed = parse_note(file_path, vault, git_head=git_head)
            self._upsert_note(parsed, resolver)
            if row:
                updated += 1
            else:
                inserted += 1

        deleted = 0
        for rel_path, row in existing.items():
            if rel_path not in current_files and int(row["deleted"]) == 0:
                self._mark_deleted(rel_path)
                deleted += 1

        self.conn.commit()
        counts = self.counts()
        return {
            "db_path": str(self.db_path),
            "vault_path": str(vault),
            "inserted": inserted,
            "updated": updated,
            "unchanged": unchanged,
            "deleted": deleted,
            **counts,
            "elapsed_seconds": round(time.perf_counter() - started, 3),
        }

    def counts(self) -> dict[str, int]:
        return {
            "notes": int(self.conn.execute("SELECT COUNT(*) FROM notes WHERE deleted = 0").fetchone()[0]),
            "deleted_notes": int(self.conn.execute("SELECT COUNT(*) FROM notes WHERE deleted = 1").fetchone()[0]),
            "chunks": int(self.conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]),
            "links": int(self.conn.execute("SELECT COUNT(*) FROM links").fetchone()[0]),
            "fts_rows": int(self.conn.execute("SELECT COUNT(*) FROM notes_fts").fetchone()[0]),
        }

    def search(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT n.path, n.title, n.tags_json, n.aliases_json, n.sensitivity,
                   n.mtime, bm25(notes_fts) AS score, notes_fts.chunk_text AS snippet
            FROM notes_fts
            JOIN notes n ON n.path = notes_fts.path
            WHERE notes_fts MATCH ? AND n.deleted = 0
            ORDER BY score
            LIMIT ?
            """,
            (query, limit),
        ).fetchall()
        return [
            {
                "path": row["path"],
                "title": row["title"],
                "tags": json.loads(row["tags_json"] or "[]"),
                "aliases": json.loads(row["aliases_json"] or "[]"),
                "sensitivity": row["sensitivity"],
                "mtime": row["mtime"],
                "score": row["score"],
                "snippet": (row["snippet"] or "")[:500],
            }
            for row in rows
        ]

    def _clear(self) -> None:
        self.conn.execute("DELETE FROM notes_fts")
        self.conn.execute("DELETE FROM links")
        self.conn.execute("DELETE FROM chunks")
        self.conn.execute("DELETE FROM notes")
        self.conn.commit()

    def _upsert_note(self, note: ParsedNote, resolver: dict[str, str]) -> None:
        indexed_at = time.time()
        self.conn.execute(
            """
            INSERT INTO notes (
                path, title, frontmatter_json, aliases_json, tags_json, folder,
                type, status, size, mtime, sha256, git_head, sensitivity, deleted, indexed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
            ON CONFLICT(path) DO UPDATE SET
                title=excluded.title,
                frontmatter_json=excluded.frontmatter_json,
                aliases_json=excluded.aliases_json,
                tags_json=excluded.tags_json,
                folder=excluded.folder,
                type=excluded.type,
                status=excluded.status,
                size=excluded.size,
                mtime=excluded.mtime,
                sha256=excluded.sha256,
                git_head=excluded.git_head,
                sensitivity=excluded.sensitivity,
                deleted=0,
                indexed_at=excluded.indexed_at
            """,
            (
                note.path,
                note.title,
                _json_dumps(note.frontmatter),
                _json_dumps(note.aliases),
                _json_dumps(note.tags),
                note.folder,
                note.note_type,
                note.status,
                note.size,
                note.mtime,
                note.sha256,
                note.git_head,
                note.sensitivity,
                indexed_at,
            ),
        )
        self.conn.execute("DELETE FROM chunks WHERE note_path = ?", (note.path,))
        self.conn.execute("DELETE FROM links WHERE source_path = ?", (note.path,))
        self.conn.execute("DELETE FROM notes_fts WHERE path = ?", (note.path,))

        for chunk in note.chunks:
            self.conn.execute(
                """
                INSERT INTO chunks (note_path, heading_path, line_start, line_end, chunk_text, chunk_hash)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    note.path,
                    chunk["heading_path"],
                    chunk["line_start"],
                    chunk["line_end"],
                    chunk["chunk_text"],
                    chunk["chunk_hash"],
                ),
            )

        for target in note.links:
            self.conn.execute(
                """
                INSERT INTO links (source_path, wikilink_target, resolved_target_path)
                VALUES (?, ?, ?)
                """,
                (note.path, target, _resolve_target(target, resolver)),
            )

        headings_text = "\n".join(str(h["path"]) for h in note.headings)
        chunk_text = "\n".join(str(c["chunk_text"]) for c in note.chunks)
        frontmatter_text = " ".join(
            str(note.frontmatter.get(key, "")) for key in ("summary", "type", "status", "created", "modified")
        )
        self.conn.execute(
            """
            INSERT INTO notes_fts (path, title, aliases, tags, headings, chunk_text, frontmatter)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                note.path,
                note.title,
                " ".join(note.aliases),
                " ".join(note.tags),
                headings_text,
                chunk_text,
                frontmatter_text,
            ),
        )

    def _mark_deleted(self, path: str) -> None:
        self.conn.execute("UPDATE notes SET deleted = 1, indexed_at = ? WHERE path = ?", (time.time(), path))
        self.conn.execute("DELETE FROM chunks WHERE note_path = ?", (path,))
        self.conn.execute("DELETE FROM links WHERE source_path = ?", (path,))
        self.conn.execute("DELETE FROM notes_fts WHERE path = ?", (path,))

    def _build_resolver(self, vault: Path, files: dict[str, Path]) -> dict[str, str]:
        resolver: dict[str, str] = {}
        for rel_path, file_path in files.items():
            stem = Path(rel_path).stem
            resolver.setdefault(stem.casefold(), rel_path)
            resolver.setdefault(rel_path.casefold(), rel_path)
            resolver.setdefault(str(Path(rel_path).with_suffix("" )).casefold(), rel_path)
            try:
                note = parse_note(file_path, vault)
            except OSError:
                continue
            for alias in note.aliases:
                resolver.setdefault(alias.casefold(), rel_path)
        return resolver


def _resolve_target(target: str, resolver: dict[str, str]) -> str | None:
    normalized = target.strip().replace("\\", "/")
    if not normalized:
        return None
    candidates = [normalized, f"{normalized}.md", Path(normalized).stem]
    for candidate in candidates:
        resolved = resolver.get(candidate.casefold())
        if resolved:
            return resolved
    return None


def build_index(
    vault_path: str | Path = DEFAULT_VAULT_PATH,
    db_path: str | Path | None = None,
    *,
    rebuild: bool = False,
) -> dict[str, Any]:
    index = ObsidianIndex(db_path)
    try:
        return index.rebuild(vault_path) if rebuild else index.update(vault_path)
    finally:
        index.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only Obsidian vault SQLite/FTS5 indexer")
    parser.add_argument("action", choices=("update", "rebuild", "counts", "search"))
    parser.add_argument("--vault", default=str(DEFAULT_VAULT_PATH))
    parser.add_argument("--db", default="")
    parser.add_argument("--query", default="")
    parser.add_argument("--limit", type=int, default=10)
    args = parser.parse_args(argv)

    index = ObsidianIndex(args.db or None)
    try:
        if args.action == "update":
            payload = index.update(args.vault)
        elif args.action == "rebuild":
            payload = index.rebuild(args.vault)
        elif args.action == "counts":
            payload = index.counts()
        else:
            if not args.query:
                parser.error("search requires --query")
            payload = {"results": index.search(args.query, args.limit)}
    finally:
        index.close()
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
