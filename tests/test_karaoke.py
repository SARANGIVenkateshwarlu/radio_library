"""Checks for the Library karaoke follow-mode player (app/karaoke.py)."""
from __future__ import annotations

import base64
import re
import sys
import tempfile
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import karaoke  # noqa: E402

SEGMENTS = [
    {"block": 0, "start": 0.0, "end": 3.0, "corrected": "你剛才提到",
     "jyutping": "nei5 gong1 coi4 tai4 dou3",
     "english": "You just mentioned <script>alert(1)</script>"},
    {"block": 0, "start": 3.6, "end": 5.0, "corrected": "想對比",
     "jyutping": "soeng2 deoi3 bei2", "english": "want to compare"},
]


def test_timings() -> None:
    t = karaoke._timings(10.0, 13.0, 3)
    assert t == [(10.0, 11.0), (11.0, 12.0), (12.0, 13.0)], t
    assert karaoke._timings(0.0, 4.0, 0) == []


def test_player_structure() -> None:
    html = karaoke.build_player(SEGMENTS, b"\xff\xfb\x90\x00")
    n_chars = sum(len(re.findall(r"[\u3400-\u9fff]", s["corrected"]))
                  for s in SEGMENTS)
    n_syls = sum(len(s["jyutping"].split()) for s in SEGMENTS)
    assert html.count('class="c"') == n_chars, (html.count('class="c"'), n_chars)
    assert html.count('class="s"') == n_syls, (html.count('class="s"'), n_syls)
    assert html.count('class="row"') == len(SEGMENTS)
    assert "data:audio/mpeg;base64," in html
    assert '<audio id="au"' in html
    assert html.count('class="block"') == 1  # both segments are in block 1


def test_phrase_group_ranges() -> None:
    assert karaoke._group_ranges(0, 3) == []
    assert karaoke._group_ranges(3, 3) == [[0, 1, 2]]
    assert karaoke._group_ranges(5, 3) == [[0, 1, 2], [3, 4]]
    # a trailing single character joins the previous group
    assert karaoke._group_ranges(4, 3) == [[0, 1, 2, 3]]
    assert karaoke._group_ranges(7, 3) == [[0, 1, 2], [3, 4, 5, 6]]
    assert karaoke._group_ranges(3, 1) == [[0], [1], [2]]


def test_phrase_groups_in_html() -> None:
    counts = [len(re.findall(r"[\u3400-\u9fff]", s["corrected"]))
              for s in SEGMENTS]
    for chunk, expected in ((1, sum(counts)),
                            (2, 3 + 2),   # word-aware groups
                            (3, 2 + 1),
                            (4, 2 + 1)):
        html = karaoke.build_player(SEGMENTS, b"\x00", chunk=chunk)
        keys = set(re.findall(r'data-r="(\d+)" data-g="(\d+)"', html))
        assert len(keys) == expected, (chunk, len(keys), expected, keys)
        # phrase-level: every span in a group shares the group's time window
        wins = {}
        for r, g, t0, t1 in re.findall(
                r'data-r="(\d+)" data-g="(\d+)" data-t0="([\d.]+)" '
                r'data-t1="([\d.]+)"', html):
            wins.setdefault((r, g), set()).add((t0, t1))
        assert all(len(v) == 1 for v in wins.values()), wins


def test_english_words_are_grouped() -> None:
    html = karaoke.build_player(SEGMENTS, b"\x00", chunk=3)
    n_words = sum(len(s["english"].split()) for s in SEGMENTS)
    assert html.count('class="e"') == n_words
    assert "stopPropagation" in html  # click a phrase to seek


def test_word_aware_groups() -> None:
    assert karaoke._word_groups("你剛才提到", 3) == [[0, 1, 2], [3, 4]]
    assert karaoke._word_groups("我們食飯", 3) == [[0, 1], [2, 3]]
    # a trailing single-character word joins the previous phrase
    assert karaoke._word_groups("今日天氣好好", 3) == [[0, 1], [2, 3, 4, 5]]


def test_syllables_align_across_punctuation() -> None:
    seg = [{"block": 0, "start": 0.0, "end": 4.0, "corrected": "我，你",
            "jyutping": "ngo5 ， nei5", "english": "me, you"}]
    html = karaoke.build_player(seg, b"\x00", chunk=1)
    pairs = re.findall(
        r'<span class="s" data-r="\d+" data-g="(\d+)"[^>]*>([^<]+)</span>',
        html)
    got = {syl: int(g) for g, syl in pairs}
    assert got == {"ngo5": 0, "nei5": 1}, got
    assert '<span class="s">，</span>' in html


def test_timings_are_monotonic_and_inside_segments() -> None:
    html = karaoke.build_player(SEGMENTS, b"\x00", chunk=1)
    pairs = [(float(a), float(b)) for a, b in re.findall(
        r'<span class="c" data-r="\d+" data-g="\d+" data-t0="([\d.]+)" '
        r'data-t1="([\d.]+)"', html)]
    counts = [len(re.findall(r"[\u3400-\u9fff]", s["corrected"]))
              for s in SEGMENTS]
    assert len(pairs) == sum(counts), (len(pairs), counts)
    starts = [a for a, _b in pairs]
    assert starts == sorted(starts), starts
    i = 0
    for s, n in zip(SEGMENTS, counts):
        for t0, t1 in pairs[i:i + n]:
            assert s["start"] <= t0 < t1 <= s["end"], (s["corrected"], t0, t1)
        i += n


def test_user_text_is_escaped() -> None:
    html = karaoke.build_player(SEGMENTS, b"\x00")
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "<script>alert(1)</script>" not in html
    # the player's own script must still be intact
    assert "<script>" in html and "timeupdate" in html


def test_hide_english_and_empty_audio() -> None:
    html = karaoke.build_player(SEGMENTS, None, show_english=False)
    assert 'class="no-en"' in html
    assert "base64," in html  # empty payload is still valid


def test_preview_audio_caches(tmp_path: Path | None = None) -> None:
    src = Path(tempfile.mkdtemp()) / "clip.wav"
    with wave.open(str(src), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * 1600)  # 0.1 s of silence

    old = karaoke.PREVIEW_DIR
    karaoke.PREVIEW_DIR = Path(tempfile.mkdtemp())
    try:
        first = karaoke.preview_audio("test-rec", str(src))
        second = karaoke.preview_audio("test-rec", str(src))
        assert first and second and first == second
        assert karaoke.preview_audio("test-rec", "missing.mp3") is None
    finally:
        karaoke.PREVIEW_DIR = old


def main() -> int:
    tests = [
        test_timings,
        test_phrase_group_ranges,
        test_word_aware_groups,
        test_player_structure,
        test_phrase_groups_in_html,
        test_english_words_are_grouped,
        test_syllables_align_across_punctuation,
        test_timings_are_monotonic_and_inside_segments,
        test_user_text_is_escaped,
        test_hide_english_and_empty_audio,
        test_preview_audio_caches,
    ]
    for test in tests:
        test()
        print(f"  ok: {test.__name__}")
    print(f"\nAll {len(tests)} karaoke checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
