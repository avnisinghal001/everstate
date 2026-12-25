"""Transcript import parsing (JSON, JSONL, plain text), including format auto-detection."""

import pytest

from everstate.transcripts import MAX_TURNS, Turn, parse


def test_json_list_object_and_content_parts():
    assert parse('[{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}]') == (
        [Turn("user", "hi"), Turn("assistant", "hello")], "json")
    assert parse('{"messages": [{"role": "human", "text": "x"}]}') == ([Turn("user", "x")], "json")
    parts = '[{"type": "USER_INPUT", "content": [{"type": "text", "text": "a"}, {"text": "b"}]}]'
    assert parse(parts) == ([Turn("user", "a\nb")], "json")
    assert parse('{"role": "user", "text": "single"}') == ([Turn("user", "single")], "json")


def test_jsonl_and_text_fallbacks():
    assert parse('{"role": "user", "text": "one"}\n\n{"role": "model", "text": "two"}') == (
        [Turn("user", "one"), Turn("assistant", "two")], "jsonl")
    assert parse("user: hello\ncontinued\nassistant: ok\nAI: also ok") == (
        [Turn("user", "hello\ncontinued"), Turn("assistant", "ok"), Turn("assistant", "also ok")], "text")
    assert parse("no prefix at all") == ([Turn("user", "no prefix at all")], "text")
    assert parse('{"broken": ') == ([Turn("user", '{"broken":')], "text")      # auto never raises on bad JSON


def test_explicit_formats_are_strict_and_empty_is_rejected():
    for fmt in ("json", "jsonl"):
        with pytest.raises(ValueError, match=fmt.upper()):
            parse("not json", fmt)
    assert parse('{"role": "user", "text": "x"}', "text")[1] == "text"
    with pytest.raises(ValueError, match="empty"):
        parse("   ")


def test_turns_are_capped_and_empty_items_skipped():
    turns, _ = parse("\n".join(f"user: t{i}" for i in range(MAX_TURNS + 10)))
    assert len(turns) == MAX_TURNS
    assert parse('[{"role": "user", "text": ""}, {"role": "user", "text": "kept"}]')[0] == [Turn("user", "kept")]
