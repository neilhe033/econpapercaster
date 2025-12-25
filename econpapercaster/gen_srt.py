from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Dict, List, Tuple


def _ffprobe_duration_seconds(p: Path) -> float:
    # requires ffprobe in PATH (ffmpeg install)
    cmd = [
        "ffprobe",
        "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(p),
    ]
    out = subprocess.check_output(cmd, text=True).strip()
    return float(out)


def _text_len_no_spaces(s: str) -> int:
    return len(re.sub(r"\s+", "", s))


def _normalize_spaces(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip())


def _split_into_phrases(text: str) -> List[str]:
    text = _normalize_spaces(text)
    if not text:
        return []
    # prefer sentence boundaries; then commas if too long
    parts = re.split(r"(?<=[。！？!?；;])\s*", text)
    parts = [p.strip() for p in parts if p and p.strip()]
    out: List[str] = []
    for p in parts:
        if _text_len_no_spaces(p) <= 60:
            out.append(p)
        else:
            sub = re.split(r"(?<=[，,])\s*", p)
            out.extend([x.strip() for x in sub if x and x.strip()])
    return out


def _wrap_two_lines(s: str, max_chars: int) -> str:
    s = _normalize_spaces(s)
    if _text_len_no_spaces(s) <= max_chars:
        return s
    # greedy split into two lines
    no_space = re.sub(r"\s+", "", s)
    if len(no_space) <= 2 * max_chars:
        a = no_space[:max_chars]
        b = no_space[max_chars:]
        return a + "\n" + b
    # too long: hard cut to two lines of max_chars (rest dropped)
    a = no_space[:max_chars]
    b = no_space[max_chars: 2 * max_chars]
    return a + "\n" + b


def _make_captions(text: str, max_chars: int) -> List[str]:
    phrases = _split_into_phrases(text)
    if not phrases:
        return []

    caps: List[str] = []
    buf = ""
    buf_len = 0
    cap_limit = 2 * max_chars  # allow up to 2 lines worth before wrapping
    for ph in phrases:
        ph_len = _text_len_no_spaces(ph)
        if not buf:
            buf = ph
            buf_len = ph_len
            continue
        # try to merge
        if buf_len + ph_len <= cap_limit:
            buf = buf + " " + ph
            buf_len += ph_len
        else:
            caps.append(_wrap_two_lines(buf, max_chars=max_chars))
            buf = ph
            buf_len = ph_len

    if buf:
        caps.append(_wrap_two_lines(buf, max_chars=max_chars))

    # drop empties
    return [c for c in caps if c.strip()]


def _allocate_times(total_dur: float, caps: List[str]) -> List[float]:
    # duration per caption, proportional to char count, with a soft minimum
    if not caps:
        return []
    weights = [max(1, _text_len_no_spaces(c.replace("\n", ""))) for c in caps]
    wsum = float(sum(weights))
    raw = [total_dur * (w / wsum) for w in weights]

    min_d = 0.80
    dur = raw[:]
    deficit = 0.0
    for i, d in enumerate(dur):
        if d < min_d:
            deficit += (min_d - d)
            dur[i] = min_d

    if deficit > 1e-6:
        avail = sum(max(0.0, d - min_d) for d in dur)
        if avail > 1e-6:
            for i, d in enumerate(dur):
                extra = max(0.0, d - min_d)
                if extra > 0:
                    take = deficit * (extra / avail)
                    dur[i] = d - take

    # renormalize to match total_dur exactly
    s = sum(dur)
    if s > 1e-9:
        scale = total_dur / s
        dur = [d * scale for d in dur]
    return dur


def _fmt_srt_time(t: float) -> str:
    if t < 0:
        t = 0.0
    ms = int(round(t * 1000.0))
    hh = ms // 3600000
    ms -= hh * 3600000
    mm = ms // 60000
    ms -= mm * 60000
    ss = ms // 1000
    ms -= ss * 1000
    return f"{hh:02d}:{mm:02d}:{ss:02d},{ms:03d}"


def _load_voiceover_from_pages_json(pages_json_dir: Path, page_id: int) -> str:
    p = pages_json_dir / f"{page_id:04d}.json"
    if not p.exists():
        return ""
    obj = json.loads(p.read_text(encoding="utf-8"))
    return _normalize_spaces(obj.get("voiceover", "") or "")


def _pick_audio_file(audio_dir: Path, page_id: int) -> Path | None:
    for ext in ["mp3", "wav", "m4a"]:
        p = audio_dir / f"{page_id:04d}.{ext}"
        if p.exists():
            return p
    return None


def _slide_ids_from_dir(slides_dir: Path) -> List[int]:
    ids = []
    for p in slides_dir.glob("*.png"):
        stem = p.stem
        if stem.isdigit():
            ids.append(int(stem))
    return sorted(ids)


def main(
    slides_dir: str,
    audio_dir: str,
    pages_json_dir: str,
    out_srt: str,
    overlap: float = 0.25,
    max_chars: int = 22,
) -> None:
    slides_dir_p = Path(slides_dir)
    audio_dir_p = Path(audio_dir)
    pages_json_dir_p = Path(pages_json_dir)
    out_srt_p = Path(out_srt)
    out_srt_p.parent.mkdir(parents=True, exist_ok=True)

    slide_ids = _slide_ids_from_dir(slides_dir_p)
    if not slide_ids:
        raise FileNotFoundError(f"No slide PNGs found in {slides_dir_p}")

    # build subtitles in the same order as slides
    srt_lines: List[str] = []
    idx = 1
    t0 = 0.0

    for sid in slide_ids:
        vo = _load_voiceover_from_pages_json(pages_json_dir_p, sid)
        af = _pick_audio_file(audio_dir_p, sid)
        if not af:
            # no audio => skip subtitle chunk
            continue

        dur = _ffprobe_duration_seconds(af)
        if dur <= 0.05:
            continue

        caps = _make_captions(vo, max_chars=max_chars)
        if not caps:
            # still advance time, because audio exists
            t0 = t0 + max(0.0, dur - max(0.0, min(overlap, dur * 0.4)))
            continue

        # if you used acrossfade/xfade, next segment starts earlier by overlap
        ov = max(0.0, min(overlap, dur * 0.4))
        alloc_total = max(0.10, dur - 0.10)  # keep a tiny tail margin
        seg_durs = _allocate_times(alloc_total, caps)

        cur = t0
        for c, d in zip(caps, seg_durs):
            start = cur
            end = cur + d
            if end <= start + 0.05:
                continue
            srt_lines.append(str(idx))
            srt_lines.append(f"{_fmt_srt_time(start)} --> {_fmt_srt_time(end)}")
            srt_lines.append(c)
            srt_lines.append("")  # blank line
            idx += 1
            cur = end

        t0 = t0 + max(0.0, dur - ov)

    out_srt_p.write_text("\n".join(srt_lines), encoding="utf-8")
