"""Small Markdown helpers for the garmin-mcp export format.

We deliberately avoid a YAML/Markdown dependency: the generated files use a
flat front matter block and pipe tables, which is cheap to parse and keeps the
test environment light.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")
_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")


@dataclass
class Table:
    headers: list[str]
    rows: list[list[str]]

    def as_map(self) -> dict[str, str]:
        """Map the first column to the second (Metric/Value tables)."""
        result: dict[str, str] = {}
        for row in self.rows:
            if len(row) >= 2 and row[0]:
                result[row[0].strip()] = row[1].strip()
        return result

    def rows_as_dicts(self) -> list[dict[str, str]]:
        return [
            {header: (row[index] if index < len(row) else "") for index, header in enumerate(self.headers)}
            for row in self.rows
        ]


def split_front_matter(text: str) -> tuple[dict[str, str], str]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            meta: dict[str, str] = {}
            for line in lines[1:index]:
                if ":" not in line:
                    continue
                key, value = line.split(":", 1)
                meta[key.strip()] = value.strip().strip('"').strip("'")
            return meta, "\n".join(lines[index + 1 :])
    return {}, text


def sections(body: str) -> list[tuple[int, str, str]]:
    """Return ``(level, heading, content)`` for every heading in the body."""
    result: list[tuple[int, str, str]] = []
    current_level: int | None = None
    current_heading = ""
    buffer: list[str] = []
    for line in body.splitlines():
        match = _HEADING.match(line)
        if match:
            if current_level is not None:
                result.append((current_level, current_heading, "\n".join(buffer).strip()))
            current_level = len(match.group(1))
            current_heading = match.group(2).strip()
            buffer = []
        else:
            buffer.append(line)
    if current_level is not None:
        result.append((current_level, current_heading, "\n".join(buffer).strip()))
    return result


def find_section(body: str, name: str) -> str | None:
    target = name.strip().lower()
    for _level, heading, content in sections(body):
        if heading.strip().lower() == target:
            return content
    return None


def parse_tables(content: str) -> list[Table]:
    lines = content.splitlines()
    tables: list[Table] = []
    index = 0
    while index < len(lines):
        line = lines[index].strip()
        if not line.startswith("|"):
            index += 1
            continue
        block: list[str] = []
        while index < len(lines) and lines[index].strip().startswith("|"):
            block.append(lines[index].strip())
            index += 1
        if len(block) < 2:
            continue
        separator = block[1]
        if not re.fullmatch(r"\|[\s:|\-]+\|?", separator):
            continue
        headers = split_row(block[0])
        rows = [split_row(row) for row in block[2:]]
        rows = [row for row in rows if any(cell for cell in row)]
        tables.append(Table(headers=headers, rows=rows))
    return tables


def split_row(line: str) -> list[str]:
    text = line.strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|") and not text.endswith("\\|"):
        text = text[:-1]
    cells: list[str] = []
    buffer: list[str] = []
    escaped = False
    for char in text:
        if escaped:
            buffer.append(char)
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == "|":
            cells.append("".join(buffer).strip())
            buffer = []
        else:
            buffer.append(char)
    cells.append("".join(buffer).strip())
    return cells


def first_table(content: str | None) -> Table | None:
    if not content:
        return None
    tables = parse_tables(content)
    return tables[0] if tables else None


def number(value: str | None) -> float | None:
    if value is None:
        return None
    text = value.replace(",", "")
    match = _NUMBER.search(text)
    if not match:
        return None
    try:
        return float(match.group(0))
    except ValueError:
        return None


def integer(value: str | None) -> int | None:
    parsed = number(value)
    return int(round(parsed)) if parsed is not None else None


def duration_seconds(value: str | None) -> int | None:
    """Parse Garmin's ``H:MM:SS`` or ``M:SS`` duration strings."""
    if not value:
        return None
    text = value.strip()
    if not re.fullmatch(r"\d+(?::\d{1,2}){1,2}", text):
        return None
    parts = [int(part) for part in text.split(":")]
    if len(parts) == 3:
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    if len(parts) == 2:
        return parts[0] * 60 + parts[1]
    return None


def duration_hours(value: str | None) -> float | None:
    seconds = duration_seconds(value)
    return round(seconds / 3600, 2) if seconds is not None else None


def km(value: str | None) -> float | None:
    parsed = number(value)
    return round(parsed, 3) if parsed is not None else None


def pair(value: str | None) -> tuple[float, float] | None:
    if not value:
        return None
    parts = re.findall(r"-?\d+(?:\.\d+)?", value.replace(",", ""))
    if len(parts) < 2:
        return None
    return float(parts[0]), float(parts[1])


def clean_text(value: str | None) -> str:
    if not value:
        return ""
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", value)
    text = text.replace("`", "").replace("**", "").replace("__", "")
    return re.sub(r"\s+", " ", text).strip()


def format_duration(seconds: int | None) -> str:
    if not seconds or seconds <= 0:
        return "—"
    hours, rest = divmod(int(seconds), 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"
