"""AI conversation summaries from the shared AI-Context folder.

Supported layout::

    <AI-Context>/conversations/<source>/<YYYY-MM-DD>-<topic>.md

``<source>`` is ``chatgpt``, ``dsh``, ``muse`` today; any new folder is picked
up automatically, so adding a new AI tool needs no code change.  A summary is a
day-level record: the file may describe several conversations, so we never
invent a clock time for it.
"""

from __future__ import annotations

import re
from pathlib import Path

from app.repository import Event, upsert_events
from app.timeutil import normalize_day

from .base import SyncResult
from .md import clean_text, sections, split_front_matter

SOURCE = "ai_context"
PRIORITY = 20

SYSTEM_LABELS = {"chatgpt": "ChatGPT", "dsh": "DSH", "muse": "Muse"}
DATE_PREFIX = re.compile(r"^(\d{4}-\d{2}-\d{2})")
H1 = re.compile(r"^#\s+(.+)$", re.MULTILINE)
SUMMARY_HEADINGS = ("要点", "概要", "要約", "サマリ", "まとめ", "summary", "結論")
DECISION_HEADINGS = ("決定事項", "決定", "decisions")
OPEN_HEADINGS = ("未決事項", "未解決", "open questions", "todo")
META_PREFIXES = ("記録元", "日付", "記録日", "source", "date", "作成日", "範囲", "状態")


def _normalise_heading(value: str) -> str:
    return re.sub(r"[\s#*`_]+", "", value).lower()


def _matches(heading: str, candidates: tuple[str, ...]) -> bool:
    normalised = _normalise_heading(heading)
    return any(_normalise_heading(candidate) in normalised for candidate in candidates)


def _bullets(content: str, limit: int = 6) -> list[str]:
    bullets: list[str] = []
    for raw in content.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith(("-", "*", "・")):
            text = clean_text(line.lstrip("-*・ ").strip())
            if text:
                bullets.append(text)
        elif bullets and not line.startswith("#"):
            # Continuation of the previous bullet.
            bullets[-1] = clean_text(f"{bullets[-1]} {line}")
        if len(bullets) >= limit:
            break
    return bullets


def _plain_lines(content: str, limit: int = 4) -> list[str]:
    lines: list[str] = []
    for raw in content.splitlines():
        text = clean_text(raw.lstrip("-*・ ").strip())
        if not text or text.startswith("#"):
            continue
        if any(text.startswith(prefix) for prefix in META_PREFIXES):
            continue
        lines.append(text)
        if len(lines) >= limit:
            break
    return lines


def _topic_from_name(path: Path) -> str:
    stem = DATE_PREFIX.sub("", path.stem).lstrip("-_ ")
    return stem.replace("_", " ") or path.stem


def parse_conversation(text: str, path: Path, conversation_root: Path, source_dir: str) -> Event | None:
    meta, body = split_front_matter(text)
    h1_match = H1.search(body)
    heading = clean_text(h1_match.group(1)) if h1_match else ""

    day = normalize_day(meta.get("date")) or normalize_day(path.stem[:10])
    if not day and heading:
        day = normalize_day(heading[:10])
    if not day:
        return None

    title = heading or _topic_from_name(path)
    if not title or re.fullmatch(r"\d{4}-\d{2}-\d{2}", title):
        title = _topic_from_name(path)

    section_list = sections(body)
    summary_parts: list[str] = []
    decisions: list[str] = []
    open_questions: list[str] = []

    for level, section_heading, content in section_list:
        if level != 2:
            continue
        if _matches(section_heading, SUMMARY_HEADINGS):
            summary_parts.extend(_bullets(content, limit=5))
        elif _matches(section_heading, DECISION_HEADINGS):
            decisions.extend(_bullets(content, limit=4))
        elif _matches(section_heading, OPEN_HEADINGS):
            open_questions.extend(_bullets(content, limit=4))

    if not summary_parts:
        # Fall back to the first prose section, skipping front-matter-like
        # metadata bullets (記録元 / 日付 ...).
        for level, _heading, content in section_list:
            if level != 2:
                continue
            summary_parts = _plain_lines(content, limit=3)
            if summary_parts:
                break
    if not summary_parts:
        summary_parts = _plain_lines(body, limit=3)

    seen: set[str] = set()
    unique_summary = []
    for part in summary_parts:
        if part not in seen:
            seen.add(part)
            unique_summary.append(part)
    summary = " / ".join(unique_summary)[:400]

    relative = path.relative_to(conversation_root).as_posix()
    metadata = {
        "system": source_dir,
        "system_label": SYSTEM_LABELS.get(source_dir, source_dir),
        "file": path.name,
        "sections": [heading_text for level, heading_text, _ in section_list if level == 2],
        "decisions": decisions[:4],
        "open_questions": open_questions[:4],
        "characters": len(text),
    }

    return Event(
        source=SOURCE,
        external_id=f"ai:{relative}",
        event_type="conversation_summary",
        day=day,
        title=title[:160],
        summary=summary,
        occurred_at=None,
        time_known=False,
        metadata=metadata,
        source_ref=f"conversations/{relative}",
        priority=PRIORITY,
    )


def _in_range(day: str | None, since: str | None, until: str | None) -> bool:
    if not day:
        return False
    if since and day < since:
        return False
    if until and day > until:
        return False
    return True


def sync_ai_context(conn, cfg, since: str | None, until: str | None) -> SyncResult:
    result = SyncResult(source=SOURCE, status="ok", since=since, until=until)
    root = cfg.ai_context_dir
    conversations = root / "conversations"
    if not root.exists():
        result.status = "failed"
        result.error = f"AI-Context フォルダが見つかりません: {root}"
        return result
    if not conversations.is_dir():
        result.status = "failed"
        result.error = f"conversations フォルダが見つかりません: {conversations}"
        return result

    events: list[Event] = []
    for path in sorted(conversations.glob("*/*.md")):
        if not path.is_file():
            continue
        source_dir = path.parent.name
        match = DATE_PREFIX.match(path.name)
        file_day = normalize_day(match.group(1)) if match else None
        if file_day and not _in_range(file_day, since, until):
            continue
        result.seen += 1
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            result.warnings.append(f"{path.name}: {exc}")
            continue
        try:
            event = parse_conversation(text, path, conversations, source_dir)
        except Exception as exc:  # noqa: BLE001 - one bad file must not stop the sync
            result.warnings.append(f"{path.name}: {exc}")
            continue
        if event is None:
            result.warnings.append(f"{path.name}: 日付を特定できませんでした")
            continue
        if not _in_range(event.day, since, until):
            continue
        events.append(event)

    stats = upsert_events(conn, events)
    conn.commit()
    result.written = stats.written
    result.unchanged = stats.unchanged
    result.skipped = stats.skipped
    if result.warnings:
        result.status = "partial" if events else "failed"
        result.error = result.error or f"{len(result.warnings)} 件のファイルを読み飛ばしました"
    return result


def sync(conn, cfg, since: str | None = None, until: str | None = None) -> SyncResult:
    return sync_ai_context(conn, cfg, since, until)
