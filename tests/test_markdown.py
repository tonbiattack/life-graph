from __future__ import annotations

from sync.md import (
    clean_text,
    duration_hours,
    duration_seconds,
    first_table,
    integer,
    km,
    parse_tables,
    sections,
    split_front_matter,
    split_row,
)


def test_split_front_matter_returns_meta_and_body():
    meta, body = split_front_matter("---\ndate: 2026-11-30\nsource: garmin\n---\n# 2026-11-30\n")
    assert meta == {"date": "2026-11-30", "source": "garmin"}
    assert body.startswith("# 2026-11-30")


def test_split_front_matter_without_block_is_all_body():
    meta, body = split_front_matter("# Hello\n")
    assert meta == {}
    assert body == "# Hello\n"


def test_sections_and_find_section():
    body = "# Title\n\n## Day\n\n| a | b |\n| --- | --- |\n| 1 | 2 |\n\n## Sleep\n\nx\n"
    result = sections(body)
    assert result[0] == (1, "Title", "")
    assert result[1][1] == "Day"
    assert "| 1 | 2 |" in result[1][2]
    assert result[2][1] == "Sleep"


def test_split_row_handles_escaped_pipe():
    assert split_row("| a \\| b | c |") == ["a | b", "c"]


def test_parse_tables_and_map():
    content = "| Metric | Value |\n| --- | --- |\n| Steps | 8,412 |\n| Sleep | 7:12:00 |\n"
    table = first_table(content)
    assert table is not None
    assert table.as_map() == {"Steps": "8,412", "Sleep": "7:12:00"}
    assert parse_tables("no table") == []


def test_garmin_numbers_and_durations():
    assert integer("8,412") == 8412
    assert integer("—") is None
    assert km("5.20 km") == 5.2
    assert duration_seconds("7:12:00") == 7 * 3600 + 12 * 60
    assert duration_seconds("30:00") == 1800
    assert duration_hours("7:12:00") == 7.2
    assert duration_seconds("0:30:00") == 1800
    assert duration_seconds("n/a") is None


def test_clean_text_strips_links_and_markup():
    assert clean_text("**太字** と [リンク](https://example.com)") == "太字 と リンク"
