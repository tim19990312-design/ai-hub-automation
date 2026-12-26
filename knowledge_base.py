from __future__ import annotations

import hashlib
import os
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable

DEFAULT_DB_PATH = "expert_knowledge.db"
DEFAULT_POSTS_DIR = "expert_posts"

WEEKLY_MAX_ITEMS = 10
SINGLE_MAX_ITEMS = 8
MAX_CONTEXT_CHARS = 9000

# Domain keyword expansion map to improve Chinese financial recall
KEYWORD_EXPANSIONS: dict[str, list[str]] = {
    "轉換價": ["頸線", "突破", "價平", "價內", "轉換價值", "parity"],
    "頸線": ["轉換價", "突破", "站上", "亮燈", "5%"],
    "前高": ["破前高", "回落", "權證", "補漲", "突破", "短線"],
    "權證": ["認購", "流動性", "價平", "剩餘天數", "短線", "破前高", "槓桿"],
    "cbas": ["選擇權", "權利金", "槓桿", "百元報價", "拆解", "tcri"],
    "強贖": ["130%", "贖回", "終止掛牌", "強制贖回", "賣回", "下櫃"],
    "溢價": ["溢價率", "折價", "套利", "收斂"],
    "籌碼": ["餘額", "流通在外", "大戶", "申報轉讓", "發行量", "成交量"],
    "ai": ["伺服器", "散熱", "ccl", "pcb", "光通訊", "封裝", "半導體", "機器人"],
    "台燿": ["6274", "ccl", "銅箔基板", "ai"],
    "雙鴻": ["3324", "水冷", "散熱", "ai"],
    "群聯": ["8299", "nand", "ssd", "控制ic", "ai"],
    "啟碁": ["6285", "網通", "低軌衛星", "wifi"],
    "大聯大": ["3702", "通路", "半導體"],
    "華新科": ["2492", "被動元件", "mlcc"],
    "致茂": ["2360", "量測", "測試設備", "半導體", "ai"],
    "利空": ["砍單", "遞延", "匯損", "下修", "衰退", "處置", "注意股"],
}


def _now_tw_iso() -> str:
    tz = timezone(timedelta(hours=8))
    return datetime.now(tz).isoformat(timespec="seconds")


def init_db(db_path: str | Path = DEFAULT_DB_PATH) -> sqlite3.Connection:
    """Initialize SQLite expert knowledge database and return connection."""
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS expert_notes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_key TEXT UNIQUE NOT NULL,
            title TEXT NOT NULL,
            content TEXT NOT NULL,
            tags TEXT DEFAULT '',
            content_hash TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.commit()
    return conn


def _extract_title_and_tags(raw_text: str, fallback_title: str) -> tuple[str, str, str]:
    lines = [line.rstrip() for line in raw_text.splitlines()]
    title = fallback_title
    tags = ""
    body_lines: list[str] = []

    for idx, line in enumerate(lines):
        stripped = line.strip()
        if idx == 0 and stripped.startswith("#"):
            title = stripped.lstrip("#").strip() or fallback_title
            continue
        if stripped.startswith(("標籤：", "標籤:", "Tags:", "tags:")):
            tags = stripped.split(":", 1)[-1].split("：", 1)[-1].strip()
            continue
        body_lines.append(line)

    body = "\n".join(body_lines).strip() or raw_text.strip()
    return title, tags, body


def add_note(
    title: str,
    content: str,
    tags: str = "",
    source_key: str | None = None,
    db_path: str | Path = DEFAULT_DB_PATH,
) -> int:
    """Insert or update an expert note in SQLite."""
    clean_title = title.strip() or "未命名筆記"
    clean_content = content.strip()
    if not clean_content:
        raise ValueError("Note content cannot be empty.")

    content_hash = hashlib.sha256(
        f"{clean_title}\n{tags}\n{clean_content}".encode("utf-8")
    ).hexdigest()
    key = source_key or f"manual:{content_hash[:16]}"
    now = _now_tw_iso()

    with init_db(db_path) as conn:
        conn.execute(
            """
            INSERT INTO expert_notes (source_key, title, content, tags, content_hash, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(source_key) DO UPDATE SET
                title = excluded.title,
                content = excluded.content,
                tags = excluded.tags,
                content_hash = excluded.content_hash,
                updated_at = excluded.updated_at
            """,
            (key, clean_title, clean_content, tags.strip(), content_hash, now, now),
        )
        row = conn.execute(
            "SELECT id FROM expert_notes WHERE source_key = ?", (key,)
        ).fetchone()
        conn.commit()
        return int(row["id"]) if row else 0


def sync_expert_posts(
    posts_dir: str | Path = DEFAULT_POSTS_DIR,
    db_path: str | Path = DEFAULT_DB_PATH,
) -> int:
    """Synchronize all .txt/.md files in expert_posts/ into SQLite (stateless CI friendly)."""
    directory = Path(posts_dir)
    if not directory.exists() or not directory.is_dir():
        init_db(db_path).close()
        return 0

    synced = 0
    files = sorted(
        [
            p
            for p in directory.iterdir()
            if p.is_file()
            and p.suffix.lower() in {".txt", ".md"}
            and p.name.upper() != "README.MD"
        ]
    )
    for file_path in files:
        raw = file_path.read_text(encoding="utf-8", errors="replace").strip()
        if not raw:
            continue
        title, tags, body = _extract_title_and_tags(raw, file_path.stem)
        add_note(
            title=title,
            content=body,
            tags=tags,
            source_key=f"file:{file_path.name}",
            db_path=db_path,
        )
        synced += 1
    return synced


def _tokenize_query(query: str) -> list[str]:
    """Tokenize Chinese/alphanumeric search query and expand domain synonyms."""
    raw = str(query or "").lower()
    base_tokens = re.findall(r"[a-z0-9]{2,}|[\u4e00-\u9fff]{2,}", raw)
    # Also include 2-char Chinese sliding n-grams from long Chinese phrases
    for phrase in re.findall(r"[\u4e00-\u9fff]{3,}", raw):
        for i in range(len(phrase) - 1):
            base_tokens.append(phrase[i : i + 2])

    expanded: list[str] = []
    seen: set[str] = set()
    for tok in base_tokens:
        if tok not in seen:
            expanded.append(tok)
            seen.add(tok)
        for key, synonyms in KEYWORD_EXPANSIONS.items():
            if key in tok or tok in key:
                for syn in synonyms:
                    s_low = syn.lower()
                    if s_low not in seen:
                        expanded.append(s_low)
                        seen.add(s_low)
    return expanded


def search_relevant_notes(
    query_terms: str | Iterable[str],
    limit: int = WEEKLY_MAX_ITEMS,
    max_chars: int = MAX_CONTEXT_CHARS,
    db_path: str | Path = DEFAULT_DB_PATH,
    posts_dir: str | Path = DEFAULT_POSTS_DIR,
) -> list[dict[str, str | int | float]]:
    """Return top-ranked expert notes matching query terms within item & char limits."""
    sync_expert_posts(posts_dir=posts_dir, db_path=db_path)

    if isinstance(query_terms, str):
        query_text = query_terms
    else:
        query_text = " ".join(str(t) for t in query_terms if t)

    tokens = _tokenize_query(query_text)

    with init_db(db_path) as conn:
        rows = conn.execute(
            "SELECT id, source_key, title, content, tags, updated_at FROM expert_notes ORDER BY updated_at DESC, id DESC"
        ).fetchall()

    if not rows:
        return []

    scored: list[tuple[float, dict[str, str | int | float]]] = []
    for row in rows:
        title = str(row["title"])
        tags = str(row["tags"] or "")
        content = str(row["content"])
        hay_title = title.lower()
        hay_tags = tags.lower()
        hay_body = content.lower()

        score = 0.0
        for tok in tokens:
            if tok in hay_title:
                score += 4.0
            if tok in hay_tags:
                score += 3.0
            if tok in hay_body:
                score += 1.0 + min(hay_body.count(tok), 3) * 0.4

        # Small baseline score so curated principles still appear when query is broad
        if score == 0.0:
            score = 0.1

        scored.append(
            (
                score,
                {
                    "id": int(row["id"]),
                    "source_key": str(row["source_key"]),
                    "title": title,
                    "tags": tags,
                    "content": content,
                    "score": round(score, 2),
                },
            )
        )

    scored.sort(key=lambda item: item[0], reverse=True)

    selected: list[dict[str, str | int | float]] = []
    used_chars = 0
    for _, note in scored[: max(limit * 2, limit)]:
        if len(selected) >= limit:
            break
        block = f"[{note['title']}] ({note['tags']})\n{note['content']}"
        remaining = max_chars - used_chars
        if remaining <= 120:
            break
        if len(block) > remaining:
            note_copy = dict(note)
            note_copy["content"] = str(note["content"])[: max(80, remaining - 80)] + "…"
            selected.append(note_copy)
            used_chars = max_chars
            break
        selected.append(note)
        used_chars += len(block) + 4

    return selected


def format_knowledge_prompt(
    query_terms: str | Iterable[str],
    mode: str = "weekly",
    db_path: str | Path = DEFAULT_DB_PATH,
    posts_dir: str | Path = DEFAULT_POSTS_DIR,
) -> str:
    """Format retrieved expert notes into a prompt-ready block (weekly<=10, single<=8, <=9000 chars)."""
    limit = SINGLE_MAX_ITEMS if mode == "single" else WEEKLY_MAX_ITEMS
    notes = search_relevant_notes(
        query_terms=query_terms,
        limit=limit,
        max_chars=MAX_CONTEXT_CHARS,
        db_path=db_path,
        posts_dir=posts_dir,
    )
    if not notes:
        return "（目前知識庫無特定專家筆記，請依量化數據與公開重訊客觀推論。）"

    parts: list[str] = []
    for idx, note in enumerate(notes, start=1):
        tag_str = f"｜標籤：{note['tags']}" if note["tags"] else ""
        parts.append(f"### 專家筆記 {idx}：{note['title']}{tag_str}\n{note['content']}")

    combined = "\n\n".join(parts)
    if len(combined) > MAX_CONTEXT_CHARS:
        combined = combined[: MAX_CONTEXT_CHARS - 20] + "\n…（已達 9,000 字上限截斷）"
    return combined
