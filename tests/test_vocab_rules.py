"""Deterministic checks for the project's vocab / Jyutping rules.

No network or model needed::

    python tests/test_vocab_rules.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.jyutping_tool import authoritative_jyutping, to_jyutping  # noqa: E402
from app.llm import is_pronoun  # noqa: E402
from app.nodes import _dedupe_vocab  # noqa: E402


def test_vocab_dedupe_across_segments() -> None:
    segs = [
        {"vocabulary": [{"word": "出去玩"}, {"word": "我"},
                        {"word": "出去玩"}]},
        {"vocabulary": [{"word": "出去玩"}, {"word": "落雨"},
                        {"word": "落雨"}]},
    ]
    words = [[v["word"] for v in s["vocabulary"]]
             for s in _dedupe_vocab(segs)]
    assert words == [["出去玩"], ["落雨"]], words


def test_pronouns_are_filtered() -> None:
    for w in ("我", "你", "佢", "我哋", "佢哋", "大家"):
        assert is_pronoun(w), f"{w} should be a pronoun"
    for w in ("出去玩", "落雨", "沖涼"):
        assert not is_pronoun(w), f"{w} should not be a pronoun"


def test_hk_speech_readings() -> None:
    expected = {
        "識": "sik1", "食": "sik6",
        "買": "maai5", "賣": "maai6",
        "史": "si2", "時": "si4",
        "骯髒": "ong1 zong1",
    }
    for word, jyut in expected.items():
        got = to_jyutping(word)
        assert got == jyut, f"{word}: {got} != {jyut}"

    # Mandarin-influenced readings must never be taught.
    for bad in ("zang1", "kong3"):
        assert bad not in to_jyutping("幾咁骯髒"), bad


def test_authoritative_jyutping_ignores_llm() -> None:
    assert authoritative_jyutping("骯髒", "ong1 zang1") == "ong1 zong1"
    assert authoritative_jyutping("食", "si6") == "sik6"


def main() -> int:
    tests = [
        test_vocab_dedupe_across_segments,
        test_pronouns_are_filtered,
        test_hk_speech_readings,
        test_authoritative_jyutping_ignores_llm,
    ]
    for test in tests:
        test()
        print(f"  ok: {test.__name__}")
    print(f"\nAll {len(tests)} vocab-rule checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
