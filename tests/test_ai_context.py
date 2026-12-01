from __future__ import annotations

from pathlib import Path

from sync.ai_context import parse_conversation, sync_ai_context

CHATGPT = """# ChatGPT 会話引き継ぎ：2026-11-22〜28

- 記録元: ChatGPT
- 範囲: 2026-11-22 〜 2026-11-28

## 1. 共通メモリの運用

- Google Drive に AI-Context を作成した。
- ChatGPT から Markdown を書き込めることを確認した。

## 2. 次にやること

- DSH から読み取れるか確認する。
"""

DSH = """# 2026-11-30 LifeGraph の設計

- 記録元: DSH

## 要点

- 3ソースを1つのタイムラインに統合する。
- 日次データは時刻を捏造せず日単位で持つ。

## 決定事項と理由

- Garmin は Drive の Markdown を正とする。直接同期より情報が多いため。

## 未決事項

- 通知連携は今回の範囲外。
"""

MUSE = """# 2026-11-29 の会話まとめ

- 記録元: Muse

## 要点

- ストア公開の準備を進めた。

## 決定事項

- 無料枠を優先する。
"""


def _write_tree(root: Path) -> Path:
    conversations = root / "conversations"
    for name in ("chatgpt", "dsh", "muse", "newtool"):
        (conversations / name).mkdir(parents=True)
    (conversations / "chatgpt" / "2026-11-22--28.md").write_text(CHATGPT, encoding="utf-8")
    (conversations / "dsh" / "2026-11-30-lifegraph.md").write_text(DSH, encoding="utf-8")
    (conversations / "muse" / "2026-11-29-会話まとめ.md").write_text(MUSE, encoding="utf-8")
    (conversations / "newtool" / "2026-11-28-memo.md").write_text(
        "# 2026-11-28 新しいツールのメモ\n\n## 要点\n\n- 拡張できることを確認。\n",
        encoding="utf-8",
    )
    return conversations


def test_parse_conversation_extracts_sections_and_day_only():
    root = Path("/tmp/AI-Context/conversations")
    event = parse_conversation(
        DSH,
        root / "dsh" / "2026-11-30-lifegraph.md",
        root,
        "dsh",
    )
    assert event is not None
    assert event.day == "2026-11-30"
    assert event.occurred_at is None
    assert event.time_known is False
    assert event.title == "2026-11-30 LifeGraph の設計"
    assert "3ソースを1つのタイムラインに統合する。" in event.summary
    assert event.metadata["decisions"] == [
        "Garmin は Drive の Markdown を正とする。直接同期より情報が多いため。"
    ]
    assert event.metadata["open_questions"] == ["通知連携は今回の範囲外。"]
    assert event.metadata["system"] == "dsh"
    assert event.source_ref == "conversations/dsh/2026-11-30-lifegraph.md"


def test_parse_chatgpt_falls_back_to_first_section():
    root = Path("/tmp/AI-Context/conversations")
    event = parse_conversation(
        CHATGPT, root / "chatgpt" / "2026-11-22--28.md", root, "chatgpt"
    )
    assert event is not None
    assert event.day == "2026-11-22"
    assert event.title == "ChatGPT 会話引き継ぎ：2026-11-22〜28"
    assert "Google Drive に AI-Context を作成した。" in event.summary


def test_sync_ingests_every_folder_and_is_idempotent(conn, tmp_path, make_config):
    ai_root = tmp_path / "AI-Context"
    _write_tree(ai_root)
    config = make_config(ai_context_dir=ai_root)

    first = sync_ai_context(conn, config, "2026-11-01", "2026-11-30")
    assert first.status == "ok"
    assert first.seen == 4
    assert first.written == 4

    second = sync_ai_context(conn, config, "2026-11-01", "2026-11-30")
    assert second.written == 0
    assert second.unchanged == 4

    sources = {
        row["source"]
        for row in conn.execute("SELECT DISTINCT source FROM events").fetchall()
    }
    assert sources == {"ai_context"}
    systems = [
        row["metadata"]
        for row in conn.execute("SELECT metadata FROM events").fetchall()
    ]
    assert len(systems) == 4
    assert any('"system": "dsh"' in value for value in systems)


def test_sync_updates_an_edited_summary(conn, tmp_path, make_config):
    ai_root = tmp_path / "AI-Context"
    conversations = _write_tree(ai_root)
    config = make_config(ai_context_dir=ai_root)
    sync_ai_context(conn, config, "2026-11-01", "2026-11-30")

    path = conversations / "dsh" / "2026-11-30-lifegraph.md"
    path.write_text(DSH.replace("3ソースを1つ", "4ソースを1つ"), encoding="utf-8")
    result = sync_ai_context(conn, config, "2026-11-01", "2026-11-30")
    assert result.written == 1
    assert result.unchanged == 3


def test_sync_filters_by_file_date(conn, tmp_path, make_config):
    ai_root = tmp_path / "AI-Context"
    _write_tree(ai_root)
    config = make_config(ai_context_dir=ai_root)
    result = sync_ai_context(conn, config, "2026-11-29", "2026-11-30")
    assert result.seen == 2
    assert result.written == 2


def test_sync_missing_root_fails_without_raising(conn, tmp_path, make_config):
    result = sync_ai_context(conn, make_config(ai_context_dir=tmp_path / "missing"), None, None)
    assert result.status == "failed"
    assert "見つかりません" in (result.error or "")


def test_bad_file_is_reported_but_others_import(conn, tmp_path, make_config):
    ai_root = tmp_path / "AI-Context"
    conversations = _write_tree(ai_root)
    (conversations / "dsh" / "no-date.md").write_text("日付のないメモ", encoding="utf-8")
    result = sync_ai_context(conn, make_config(ai_context_dir=ai_root), "2026-11-01", "2026-11-30")
    assert result.status == "partial"
    assert len(result.warnings) == 1
    assert result.written == 4
