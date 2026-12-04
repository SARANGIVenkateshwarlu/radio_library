"""Karaoke follow-mode player for saved recordings.

``st.audio`` cannot report its playback position back to Python, so synced
highlighting needs a self-contained HTML component: an ``<audio>`` element, the
timed transcript and a little JS that moves the highlight — one component per
recording, no server endpoint.

Highlighting is **phrase-level**: each ASR segment is split into short groups of
2–4 syllables (one syllable per Chinese character), and the group's characters,
Jyutping syllables and English words light up together, so the learner sees a
small meaningful chunk instead of a single fast-moving syllable.

Timing: each segment already carries ``start``/``end``; character times are
interpolated evenly inside the segment, and a phrase spans its first to last
character. No extra ASR pass is needed. Playback speed uses the browser's
``playbackRate`` (pitch preserved).
"""
from __future__ import annotations

import base64
import html
import re
import subprocess
from pathlib import Path

from . import config

PREVIEW_DIR = config.METADATA_DIR / "player"
_CJK = re.compile(r"[\u3400-\u9fff]")
_SYL = re.compile(r"^[a-z]+[1-6]$")


def preview_audio(recording_id: str, audio_file: str | None,
                  bitrate: str = "64k") -> bytes | None:
    """A small mono MP3 copy for embedding (cached under ``metadata/player``).

    Falls back to the original file (or ``None`` if it is missing) when ffmpeg
    is unavailable, so the player still works without a transcode.
    """
    src = Path(audio_file or "")
    if not src.exists():
        return None
    try:
        PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
        dst = PREVIEW_DIR / f"{recording_id}.mp3"
        if dst.exists() and dst.stat().st_mtime >= src.stat().st_mtime:
            return dst.read_bytes()
        subprocess.run(
            [config.FFMPEG_BINARY, "-y", "-v", "error", "-i", str(src),
             "-ac", "1", "-ar", "24000", "-b:a", bitrate, str(dst)],
            check=True, timeout=300,
        )
        return dst.read_bytes()
    except Exception:
        try:
            return src.read_bytes()
        except OSError:
            return None


def _timings(start: float, end: float, n: int) -> list[tuple[float, float]]:
    """Evenly interpolate ``n`` character windows inside a segment."""
    if n <= 0:
        return []
    span = max(0.0, float(end) - float(start))
    return [(start + span * i / n, start + span * (i + 1) / n) for i in range(n)]


def _group_ranges(n: int, size: int) -> list[list[int]]:
    """Split ``n`` characters into contiguous phrase groups of ~``size``.

    A trailing one-character group is merged into the previous group so the
    learner never tracks a lone syllable.
    """
    if n <= 0:
        return []
    size = max(1, int(size))
    groups = [list(range(i, min(i + size, n))) for i in range(0, n, size)]
    if size > 1 and len(groups) > 1 and len(groups[-1]) == 1:
        groups[-2].extend(groups.pop())
    return groups


def _word_groups(text: str, size: int) -> list[list[int]] | None:
    """Group **whole words** (dictionary segmentation) into short phrases.

    Keeps phrase boundaries on word edges (對比 / 而家 / 政府好) instead of
    cutting mid-word. Returns ``None`` when segmentation is unavailable or does
    not line up with the characters, so the caller falls back to fixed groups.
    """
    total = len(_CJK.findall(text))
    if total == 0 or size <= 0:
        return None
    try:
        import pycantonese

        words = pycantonese.segment(text)
    except Exception:
        return None

    spans, idx = [], 0
    for word in words:
        n = len(_CJK.findall(word))
        if n:
            spans.append((idx, idx + n - 1))
            idx += n
    if idx != total:
        return None

    groups: list[list[int]] = []
    cur: list[int] | None = None
    for a, b in spans:
        if cur is None:
            cur = [a, b]
        elif (cur[1] - cur[0] + 1) + (b - a + 1) <= size:
            cur[1] = b
        else:
            groups.append(list(range(cur[0], cur[1] + 1)))
            cur = [a, b]
    if cur is not None:
        groups.append(list(range(cur[0], cur[1] + 1)))
    if len(groups) > 1 and len(groups[-1]) == 1:
        groups[-2].extend(groups.pop())
    return groups


def _segment_rows(segments: list[dict], chunk: int) -> str:
    out: list[str] = []
    last_block = None
    for ri, s in enumerate(segments):
        block = s.get("block", 0)
        if block != last_block:
            last_block = block
            out.append(f'<div class="block">Block {block + 1}</div>')
        text = s.get("corrected") or s.get("cantonese") or ""
        jyut = s.get("jyutping") or ""
        english = s.get("english") or ""
        start = float(s.get("start", 0.0))
        end = float(s.get("end", start + 1.0))
        if end <= start:
            end = start + 1.0

        chars = _CJK.findall(text)
        times = _timings(start, end, len(chars))
        groups = None if chunk <= 1 else _word_groups(text, chunk)
        if groups is None:
            groups = _group_ranges(len(chars), chunk)
        spans = [(times[g[0]][0], times[g[-1]][1]) for g in groups] \
            or [(start, end)]
        char_group: dict[int, int] = {}
        for gi, g in enumerate(groups):
            for ci in g:
                char_group[ci] = gi

        def attrs(gi: int) -> str:
            if gi < 0 or gi >= len(spans):
                return ""
            t0, t1 = spans[gi]
            return (f' data-r="{ri}" data-g="{gi}" '
                    f'data-t0="{t0:.3f}" data-t1="{t1:.3f}"')

        zh_parts, ci = [], 0
        for ch in text:
            esc = html.escape(ch)
            if _CJK.match(ch):
                zh_parts.append(f'<span class="c"{attrs(char_group.get(ci, 0))}>'
                                f'{esc}</span>')
                ci += 1
            elif groups:
                gi = char_group.get(ci - 1, 0)
                zh_parts.append(f'<span class="x"{attrs(gi)}>{esc}</span>')
            else:
                zh_parts.append(f'<span class="x">{esc}</span>')

        sylls = jyut.split()
        # Align real Jyutping syllables to Chinese characters in order; the
        # jyutping string also contains punctuation/〔?〕/Latin tokens, which
        # must not shift the mapping.
        valid = [j for j, syl in enumerate(sylls) if _SYL.match(syl)]
        syl_char = {j: k for k, j in enumerate(valid) if k < len(chars)}
        syl_parts = []
        for j, syl in enumerate(sylls):
            gi = None
            if chars and groups and j in syl_char:
                gi = char_group.get(syl_char[j], 0)
            elif not chars:
                gi = 0
            attrs_s = ""
            if gi is not None:
                t0, t1 = spans[gi]
                attrs_s = (f' data-r="{ri}" data-g="{gi}" '
                           f'data-t0="{t0:.3f}" data-t1="{t1:.3f}"')
            syl_parts.append(f'<span class="s"{attrs_s}>{html.escape(syl)}</span>')

        words = english.split()
        en_parts = []
        ngroups = max(1, len(groups))
        for wi, word in enumerate(words):
            gi = min(ngroups - 1, int(wi * ngroups / len(words))) if words else 0
            en_parts.append(f'<span class="e"{attrs(gi)}>{html.escape(word)}</span>')

        out.append(
            f'<div class="row" data-start="{start:.3f}" data-end="{end:.3f}">'
            f'<div class="zh">{"".join(zh_parts)}</div>'
            f'<div class="jy">{" ".join(syl_parts)}</div>'
            f'<div class="en">{" ".join(en_parts)}</div>'
            f'</div>')
    return "\n".join(out)


def build_player(segments: list[dict], audio_bytes: bytes | None,
                 *, show_english: bool = True, chunk: int = 3,
                 title: str = "") -> str:
    """Return a self-contained karaoke player (HTML + CSS + JS).

    ``chunk`` is the target number of syllables per highlighted phrase
    (1 = every syllable, 3–4 = short phrases).
    """
    rows = _segment_rows(segments or [], chunk)
    b64 = base64.b64encode(audio_bytes or b"").decode("ascii")
    body_class = "" if show_english else "no-en"
    safe_title = html.escape(title)
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{safe_title or "Karaoke follow"}</title>
<style>
  :root {{ --ink:#2a2a2a; --paper:#fbf7ef; --warm:#f1eadb;
           --accent:#7c2d12; --muted:#7a6a55; --line:#e4d9c6; }}
  * {{ box-sizing: border-box; }}
  body {{ margin:0; background:var(--paper); color:var(--ink);
          font-family: Georgia, "Times New Roman", "Noto Serif CJK SC", serif;
          padding:10px 12px 4px; }}
  .player {{ max-width:1100px; margin:0 auto; }}
  .controls {{ display:flex; flex-wrap:wrap; align-items:center; gap:10px;
               background:var(--warm); border:1px solid var(--line);
               border-radius:10px; padding:8px 10px; position:sticky; top:0;
               z-index:3; }}
  .controls button {{ border:0; background:var(--accent); color:#fff;
                      width:38px; height:34px; border-radius:8px; font-size:16px;
                      cursor:pointer; }}
  #seek {{ flex:1 1 220px; accent-color:var(--accent); min-width:140px; }}
  .time {{ font-family: ui-monospace, Consolas, monospace; font-size:12px;
           color:var(--muted); white-space:nowrap; }}
  .controls select {{ border:1px solid var(--line); border-radius:8px;
                      background:#fff; padding:4px 6px; font-size:13px; }}
  .controls label {{ font-size:13px; color:var(--muted); display:flex;
                     align-items:center; gap:5px; cursor:pointer; }}
  #rows {{ max-height:420px; overflow-y:auto; margin-top:10px;
           border:1px solid var(--line); border-radius:10px; background:#fff; }}
  .block {{ font-size:12px; letter-spacing:.04em; text-transform:uppercase;
            color:var(--muted); background:var(--warm); padding:5px 12px;
            border-bottom:1px solid var(--line); }}
  .row {{ display:grid; grid-template-columns:1.1fr 1.5fr 1.5fr; gap:14px;
          padding:8px 12px; border-bottom:1px solid #f3ecde; cursor:pointer;
          align-items:start; }}
  .row:hover {{ background:#fcf8f1; }}
  .row.active {{ background:#f7efe1; }}
  .zh {{ font-size:19px; line-height:1.75; }}
  .jy {{ font-family: ui-monospace, Consolas, "Noto Sans Mono", monospace;
         font-size:14px; line-height:1.8; color:var(--accent); }}
  .en {{ font-size:14px; line-height:1.65; color:#57534e; }}
  .c, .s, .x, .e {{ border-radius:4px; padding:0 1px;
                    transition:background .08s, color .08s; cursor:pointer; }}
  .c.on, .s.on, .x.on, .e.on {{ background:var(--accent); color:#fff; }}
  .x {{ white-space:pre-wrap; }}
  body.no-en .row {{ grid-template-columns:1.1fr 1.5fr; }}
  body.no-en .en {{ display:none; }}
  @media (max-width: 720px) {{ .row {{ grid-template-columns:1fr; gap:2px; }} }}
</style></head>
<body class="{body_class}"><div class="player">
  <audio id="au" preload="metadata" src="data:audio/mpeg;base64,{b64}"></audio>
  <div class="controls">
    <button id="pp" title="Play / pause">▶</button>
    <input id="seek" type="range" min="0" max="1000" value="0" step="1">
    <span class="time" id="tlabel">0:00 / 0:00</span>
    <select id="rate" title="Speed">
      <option value="0.5">0.5×</option><option value="0.75">0.75×</option>
      <option value="1" selected>1×</option><option value="1.25">1.25×</option>
      <option value="1.5">1.5×</option>
    </select>
    <label><input type="checkbox" id="follow" checked> Follow</label>
  </div>
  <div id="rows">{rows}</div>
</div>
<script>
(function () {{
  const au = document.getElementById('au');
  const box = document.getElementById('rows');
  const seek = document.getElementById('seek');
  const tlabel = document.getElementById('tlabel');
  const pp = document.getElementById('pp');
  const rate = document.getElementById('rate');
  const follow = document.getElementById('follow');
  const rows = Array.from(document.querySelectorAll('.row'));
  const groups = new Map();
  document.querySelectorAll('.c, .x, .s, .e').forEach(function (el) {{
    const key = el.dataset.r + ':' + el.dataset.g;
    let g = groups.get(key);
    if (!g) {{
      g = {{ els: [], t0: +el.dataset.t0 || 0, t1: +el.dataset.t1 || 0,
             r: +el.dataset.r }};
      groups.set(key, g);
    }}
    g.els.push(el);
  }});
  const glist = Array.from(groups.values()).sort(function (a, b) {{
    return a.t0 - b.t0;
  }});
  let activeRow = null, activeEls = [], lastScroll = 0;

  function fmt(t) {{
    if (!isFinite(t)) return '0:00';
    t = Math.max(0, Math.floor(t));
    return Math.floor(t / 60) + ':' + String(t % 60).padStart(2, '0');
  }}
  function find(t) {{
    let lo = 0, hi = glist.length - 1, ans = -1;
    while (lo <= hi) {{
      const m = (lo + hi) >> 1;
      if (glist[m].t0 <= t) {{ ans = m; lo = m + 1; }} else hi = m - 1;
    }}
    return ans;
  }}
  function setActive(i) {{
    activeEls.forEach(function (el) {{ el.classList.remove('on'); }});
    activeEls = [];
    if (i < 0) {{
      if (activeRow) activeRow.classList.remove('active');
      activeRow = null;
      return;
    }}
    const g = glist[i];
    g.els.forEach(function (el) {{
      el.classList.add('on');
      activeEls.push(el);
    }});
    const row = rows[g.r];
    if (row && row !== activeRow) {{
      if (activeRow) activeRow.classList.remove('active');
      row.classList.add('active');
      activeRow = row;
      lastScroll = 0;  // new line: allow an immediate scroll
    }}
    if (follow.checked) {{
      const now = performance.now();
      if (now - lastScroll > 700) {{
        const anchor = g.els.find(function (el) {{
          return el.classList.contains('c');
        }}) || g.els[0];
        const r = anchor.getBoundingClientRect();
        const b = box.getBoundingClientRect();
        if (r.top < b.top + 12 || r.bottom > b.bottom - 24) {{
          lastScroll = now;
          const delta = (r.top - b.top) - box.clientHeight * 0.35;
          const behavior = Math.abs(delta) > box.clientHeight * 1.5
            ? 'auto' : 'smooth';
          box.scrollTo({{ top: box.scrollTop + delta, behavior: behavior }});
        }}
      }}
    }}
  }}
  au.addEventListener('timeupdate', function () {{
    const t = au.currentTime;
    setActive(find(t));
    tlabel.textContent = fmt(t) + ' / ' + fmt(au.duration || 0);
    if (au.duration) seek.value = Math.round(1000 * t / au.duration);
  }});
  au.addEventListener('play', function () {{ pp.textContent = '⏸'; }});
  au.addEventListener('pause', function () {{ pp.textContent = '▶'; }});
  pp.addEventListener('click', function () {{
    if (au.paused) {{ au.play(); }} else {{ au.pause(); }}
  }});
  seek.addEventListener('input', function () {{
    if (au.duration) au.currentTime = au.duration * seek.value / 1000;
  }});
  rate.addEventListener('change', function () {{
    au.playbackRate = parseFloat(rate.value);
  }});
  document.querySelectorAll('.c, .x, .s, .e').forEach(function (el) {{
    el.addEventListener('click', function (ev) {{
      ev.stopPropagation();
      const g = groups.get(el.dataset.r + ':' + el.dataset.g);
      if (g) {{ au.currentTime = g.t0; au.play(); }}
    }});
  }});
  rows.forEach(function (row) {{
    row.addEventListener('click', function () {{
      au.currentTime = parseFloat(row.dataset.start) || 0;
      au.play();
    }});
  }});
}})();
</script>
</body></html>"""
