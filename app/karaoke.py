"""Karaoke follow-mode player for saved recordings.

``st.audio`` cannot report its playback position back to Python, so synced
highlighting needs a self-contained HTML component: an ``<audio>`` element, the
timed transcript and a little JS that moves the highlight — one component per
recording, no server endpoint.

Timing: each ASR segment already carries ``start``/``end``. Cantonese has one
syllable per character, so character (and therefore Jyutping-syllable) times are
interpolated evenly inside the segment. That needs no extra ASR pass and is
stable enough to follow normal speech. Playback speed uses the browser's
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


def _segment_rows(segments: list[dict]) -> str:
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
        zh_parts, ci = [], 0
        for ch in text:
            esc = html.escape(ch)
            if _CJK.match(ch):
                t0, t1 = times[ci]
                zh_parts.append(
                    f'<span class="c" data-r="{ri}" data-u="{ci}" '
                    f'data-t0="{t0:.3f}" data-t1="{t1:.3f}">{esc}</span>')
                ci += 1
            else:
                zh_parts.append(f'<span class="x">{esc}</span>')

        sylls = jyut.split()
        syl_parts = []
        for j, syl in enumerate(sylls):
            u = min(len(chars) - 1, int(j * len(chars) / len(sylls))) \
                if chars and sylls else 0
            syl_parts.append(
                f'<span class="s" data-r="{ri}" data-u="{u}">'
                f'{html.escape(syl)}</span>')

        out.append(
            f'<div class="row" data-start="{start:.3f}" data-end="{end:.3f}">'
            f'<div class="zh">{"".join(zh_parts)}</div>'
            f'<div class="jy">{" ".join(syl_parts)}</div>'
            f'<div class="en">{html.escape(english)}</div>'
            f'</div>')
    return "\n".join(out)


def build_player(segments: list[dict], audio_bytes: bytes | None,
                 *, show_english: bool = True, title: str = "") -> str:
    """Return a self-contained karaoke player (HTML + CSS + JS)."""
    rows = _segment_rows(segments or [])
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
  .c, .s {{ border-radius:4px; padding:0 1px; transition:background .08s,
            color .08s; }}
  .c.on {{ background:var(--accent); color:#fff; }}
  .s.on {{ background:var(--accent); color:#fff; }}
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
  const sylMap = new Map(Array.from(document.querySelectorAll('.s'))
    .map(el => [el.dataset.r + ':' + el.dataset.u, el]));
  const idx = Array.from(document.querySelectorAll('.c'))
    .map(el => ({{ el, t0: +el.dataset.t0, t1: +el.dataset.t1,
                 r: +el.dataset.r, u: +el.dataset.u }}))
    .sort((a, b) => a.t0 - b.t0);
  let activeRow = null, activeEls = [], lastScroll = 0;

  function fmt(t) {{
    if (!isFinite(t)) return '0:00';
    t = Math.max(0, Math.floor(t));
    return Math.floor(t / 60) + ':' + String(t % 60).padStart(2, '0');
  }}
  function find(t) {{
    let lo = 0, hi = idx.length - 1, ans = -1;
    while (lo <= hi) {{
      const m = (lo + hi) >> 1;
      if (idx[m].t0 <= t) {{ ans = m; lo = m + 1; }} else hi = m - 1;
    }}
    return ans;
  }}
  function setActive(i) {{
    activeEls.forEach(el => el.classList.remove('on'));
    activeEls = [];
    if (i < 0) {{
      if (activeRow) activeRow.classList.remove('active');
      activeRow = null;
      return;
    }}
    const u = idx[i];
    u.el.classList.add('on');
    activeEls.push(u.el);
    const sy = sylMap.get(u.r + ':' + u.u);
    if (sy) {{ sy.classList.add('on'); activeEls.push(sy); }}
    const row = rows[u.r];
    if (row && row !== activeRow) {{
      if (activeRow) activeRow.classList.remove('active');
      row.classList.add('active');
      activeRow = row;
      lastScroll = 0;   // new line: allow an immediate scroll
    }}
    if (follow.checked) {{
      // keep the active character in view; throttle so smooth scrolling can
      // settle instead of being restarted by every timeupdate
      const now = performance.now();
      if (now - lastScroll > 700) {{
        const r = u.el.getBoundingClientRect();
        const b = box.getBoundingClientRect();
        if (r.top < b.top + 12 || r.bottom > b.bottom - 24) {{
          lastScroll = now;
          const delta = (r.top - b.top) - box.clientHeight * 0.35;
          // instant for a big jump (seek), smooth for small follow steps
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
  rows.forEach(function (row) {{
    row.addEventListener('click', function () {{
      au.currentTime = parseFloat(row.dataset.start) || 0;
      au.play();
    }});
  }});
}})();
</script>
</body></html>"""
