# econpapercaster/gen_video_ffmpeg.py
from __future__ import annotations

import math
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import List, Tuple, Optional


def _check_tool(name: str) -> None:
    try:
        subprocess.run([name, "-version"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:
        raise RuntimeError(f"Missing {name} in PATH. Install ffmpeg and ensure {name} is callable.") from e


def _probe_duration_seconds(media: Path) -> float:
    out = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(media),
        ],
        text=True,
    ).strip()
    try:
        return float(out)
    except ValueError:
        raise RuntimeError(f"ffprobe failed to read duration for: {media} (got {out!r})")


def _parse_indices(expr: str, available: List[int]) -> List[int]:
    s = (expr or "").strip().lower()
    if s in {"", "0", "all"}:
        return available[:]
    if not available:
        return []

    allow = set(available)
    out: set[int] = set()
    for part in s.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            a, b = int(a), int(b)
            if a > b:
                a, b = b, a
            for x in range(a, b + 1):
                if x in allow:
                    out.add(x)
        else:
            x = int(part)
            if x in allow:
                out.add(x)
    return sorted(out)


def _discover_common_slide_ids(slides_dir: Path, audio_dir: Path, min_id: int = 2) -> List[int]:
    png_ids = {int(p.stem) for p in slides_dir.glob("*.png") if p.stem.isdigit()}
    mp3_ids = {int(p.stem) for p in audio_dir.glob("*.mp3") if p.stem.isdigit()}
    return sorted(i for i in (png_ids & mp3_ids) if i >= min_id)


def _escape_filter_value(s: str) -> str:
    """
    Escape special chars for ffmpeg filter option values.
    Needs escaping at least: '\' ':' ',' and "'".
    """
    s = s.replace("\\", r"\\")
    s = s.replace(":", r"\:")
    s = s.replace(",", r"\,")
    s = s.replace("'", r"\'")
    return s


def _escape_fontfile_path(p: Path) -> str:
    # ffmpeg filtergraph 里 : , ' \ 都要转义；关键是 C: -> C\:
    return _escape_filter_value(p.as_posix())


def _default_windows_font() -> Optional[Path]:
    for p in [
        Path(r"C:\Windows\Fonts\arial.ttf"),
        Path(r"C:\Windows\Fonts\segoeui.ttf"),
        Path(r"C:\Windows\Fonts\calibri.ttf"),
    ]:
        if p.exists():
            return p
    return None


def _is_up_to_date(out_file: Path, inputs: List[Path]) -> bool:
    """True iff out_file exists and is newer than all inputs."""
    if not out_file.exists():
        return False
    t_out = out_file.stat().st_mtime
    for p in inputs:
        if not p.exists():
            return False
        if p.stat().st_mtime > t_out:
            return False
    return True


@dataclass
class VideoBuildConfig:
    w: int = 1920
    h: int = 1080
    fps: int = 30

    # transitions
    xfade_s: float = 0.35
    xfade_transition: str = "fade"

    # subtle motion
    zoompan: bool = True
    zoom_max: float = 1.03
    zoom_per_frame: float = 0.00010

    # overlays
    tracker: bool = False
    progress_bar: bool = True

    # drawtext font
    fontfile: Optional[Path] = None
    fontsize: int = 32

    # first slide 0002 narrates 0001 + 0002 if 0001 exists
    concat_prev_audio_for_first_slide: bool = True

    # io
    quiet: bool = True
    resume: bool = True
    overwrite: bool = False

    # encoding
    crf: int = 18
    preset: str = "veryfast"
    audio_bitrate: str = "192k"


def _concat_audio_ffmpeg(audios: List[Path], out_audio: Path, cfg: VideoBuildConfig) -> None:
    out_audio.parent.mkdir(parents=True, exist_ok=True)
    if out_audio.exists() and cfg.resume and (not cfg.overwrite):
        return

    loglevel = "error" if cfg.quiet else "warning"
    cmd = ["ffmpeg", "-hide_banner", "-y" if cfg.overwrite else "-n", "-loglevel", loglevel]

    for a in audios:
        cmd += ["-i", str(a)]

    n = len(audios)

    # normalize each input -> 48k stereo fltp, then concat
    fc_parts = []
    for i in range(n):
        fc_parts.append(f"[{i}:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[a{i}]")
    fc_parts.append("".join([f"[a{i}]" for i in range(n)]) + f"concat=n={n}:v=0:a=1[a]")
    fc = ";".join(fc_parts)

    cmd += [
        "-filter_complex", fc,
        "-map", "[a]",
        "-ar", "48000",
        "-ac", "2",
        "-c:a", "aac",
        "-b:a", cfg.audio_bitrate,
        str(out_audio),
    ]
    subprocess.run(cmd, check=True)


def _build_segment(
    img: Path,
    audio: Path,
    out_mp4: Path,
    dur_s: float,
    slide_id: int,
    seg_k: int,
    seg_total: int,
    page_end: int,
    cfg: VideoBuildConfig,
) -> None:
    out_mp4.parent.mkdir(parents=True, exist_ok=True)

    # resume/skip
    if cfg.resume and (not cfg.overwrite) and _is_up_to_date(out_mp4, [img, audio]):
        print(f"[seg {seg_k}/{seg_total}] skip up-to-date {out_mp4.name}", flush=True)
        return

    base_fit = (
        f"scale={cfg.w}:{cfg.h}:force_original_aspect_ratio=decrease,"
        f"pad={cfg.w}:{cfg.h}:(ow-iw)/2:(oh-ih)/2"
    )
    vf_parts = [base_fit]

    if cfg.zoompan:
        frames = max(1, int(math.ceil(dur_s * cfg.fps)))
        vf_parts.append(
            "zoompan="
            f"z='min(1+{cfg.zoom_per_frame}*on,{cfg.zoom_max})':"
            "x='trunc(iw/2-(iw/zoom/2))':"
            "y='trunc(ih/2-(ih/zoom/2))':"
            f"d={frames}:s={cfg.w}x{cfg.h}:fps={cfg.fps}"
        )

    if cfg.tracker:
        label = f"Page {slide_id}/{page_end}  ({seg_k}/{seg_total})"
        label_esc = _escape_filter_value(label)

        # Windows: simplest is font name (avoid fontfile path parsing issues)
        font_opt = ":font=Arial"

        vf_parts.append(
            "drawtext="
            f"text='{label_esc}':"
            "x=w-tw-40:y=h-th-40:"
            f"fontsize={cfg.fontsize}:fontcolor=white:"
            "box=1:boxcolor=black@0.35:boxborderw=12"
            f"{font_opt}"
        )

    if cfg.progress_bar:
        bar_x = 40
        bar_y = cfg.h - 28
        bar_w = cfg.w - 80
        bar_h = 10

        vf_parts.append(
            "drawbox="
            f"x={bar_x}:y={bar_y}:w={bar_w}:h={bar_h}:color=black@0.35:t=fill"
        )

        prog = 0.0 if seg_total <= 1 else (seg_k - 1) / (seg_total - 1)
        fill_w = max(2, int(bar_w * prog))
        vf_parts.append(
            "drawbox="
            f"x={bar_x}:y={bar_y}:w={fill_w}:h={bar_h}:color=white@0.75:t=fill"
        )

    # Keep full-range for slide-like content to avoid “washed out / gray” players.
    # (PNG/RGB is effectively full-range.)
    vf_parts.append("format=yuv420p")
    vf = ",".join(vf_parts)

    loglevel = "error" if cfg.quiet else "warning"
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-y" if cfg.overwrite else "-n",
        "-loglevel", loglevel,
        "-loop", "1",
        "-framerate", str(cfg.fps),
        "-t", f"{dur_s:.3f}",
        "-i", str(img),
        "-i", str(audio),
        "-vf", vf,
        "-c:v", "libx264",
        "-preset", cfg.preset,
        "-crf", str(cfg.crf),
        "-pix_fmt", "yuv420p",
        "-color_range", "2",          # pc/full range
        "-colorspace", "bt709",
        "-color_primaries", "bt709",
        "-color_trc", "bt709",
        "-movflags", "+faststart",
        "-c:a", "aac",
        "-b:a", cfg.audio_bitrate,
        "-shortest",
        str(out_mp4),
    ]
    subprocess.run(cmd, check=True)
    print(f"[seg {seg_k}/{seg_total}] built {out_mp4.name}  dur={dur_s:.2f}s", flush=True)


def build_slide_segments(
    slides_dir: str,
    audio_dir: str,
    segments_dir: str,
    slide_ids: List[int],
    cfg: VideoBuildConfig,
) -> Tuple[List[Path], List[float]]:
    _check_tool("ffmpeg")
    _check_tool("ffprobe")

    slides_dir_p = Path(slides_dir)
    audio_dir_p = Path(audio_dir)
    segments_dir_p = Path(segments_dir)

    seg_total = len(slide_ids)
    page_end = max(slide_ids)

    seg_paths: List[Path] = []
    durations: List[float] = []

    for seg_k, slide_id in enumerate(slide_ids, start=1):
        img = slides_dir_p / f"{slide_id:04d}.png"
        audio_main = audio_dir_p / f"{slide_id:04d}.mp3"
        if not img.exists():
            raise FileNotFoundError(f"Missing slide image: {img}")
        if not audio_main.exists():
            raise FileNotFoundError(f"Missing audio: {audio_main}")

        audio_in = audio_main
        if cfg.concat_prev_audio_for_first_slide and slide_id == 2:
            audio_prev = audio_dir_p / "0001.mp3"
            if audio_prev.exists():
                tmp_audio = segments_dir_p / "__tmp_audio_0002_concat.m4a"
                _concat_audio_ffmpeg([audio_prev, audio_main], tmp_audio, cfg)
                audio_in = tmp_audio

        dur_s = _probe_duration_seconds(audio_in)
        out_mp4 = segments_dir_p / f"{slide_id:04d}.mp4"

        _build_segment(
            img=img,
            audio=audio_in,
            out_mp4=out_mp4,
            dur_s=dur_s,
            slide_id=slide_id,
            seg_k=seg_k,
            seg_total=seg_total,
            page_end=page_end,
            cfg=cfg,
        )

        seg_paths.append(out_mp4)
        durations.append(dur_s)

    return seg_paths, durations


def _run_ffmpeg_with_progress(cmd: List[str], expected_total_s: float) -> None:
    # ffmpeg -progress pipe:1 writes key=value lines to STDOUT
    p = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,  # keep errors visible
        text=True,
        bufsize=1,
        universal_newlines=True,
    )

    last_pct = -1
    last_time = 0.0

    assert p.stdout is not None
    for line in p.stdout:
        line = line.strip()
        if line.startswith("out_time_ms="):
            try:
                ms = int(line.split("=", 1)[1])
                t = ms / 1_000_000.0
                last_time = t
                if expected_total_s > 0:
                    pct = int(min(100, max(0, (t / expected_total_s) * 100)))
                    if pct != last_pct:
                        print(f"\r[stitch] {pct:3d}%  ({t:6.1f}/{expected_total_s:6.1f}s)", end="", flush=True)
                        last_pct = pct
            except Exception:
                pass
        elif line.startswith("progress=") and line.endswith("end"):
            # finalize line
            if expected_total_s > 0:
                print(f"\r[stitch] 100%  ({expected_total_s:6.1f}/{expected_total_s:6.1f}s)", end="", flush=True)

    rc = p.wait()
    print()  # newline
    if rc != 0:
        raise subprocess.CalledProcessError(rc, cmd)


def stitch_segments_crossfade(
    segment_mp4s: List[Path],
    durations: List[float],
    out_mp4: str,
    cfg: VideoBuildConfig,
) -> None:
    _check_tool("ffmpeg")

    out_mp4_p = Path(out_mp4)
    out_mp4_p.parent.mkdir(parents=True, exist_ok=True)

    # resume/skip: only if out is newer than all segments
    if cfg.resume and (not cfg.overwrite) and _is_up_to_date(out_mp4_p, segment_mp4s):
        print(f"[stitch] skip up-to-date {out_mp4_p.name}", flush=True)
        return

    n = len(segment_mp4s)
    if n == 0:
        raise ValueError("No segments to stitch.")
    if n != len(durations):
        raise ValueError("durations length mismatch.")

    # if rebuilding but overwrite=False, remove existing output so ffmpeg won't be blocked by -n
    if out_mp4_p.exists() and (not cfg.overwrite):
        out_mp4_p.unlink()

    if n == 1:
        cmd = [
            "ffmpeg",
            "-hide_banner",
            "-y" if cfg.overwrite else "-n",
            "-loglevel", "error",
            "-progress", "pipe:1",
            "-nostats",
            "-i", str(segment_mp4s[0]),
            "-c", "copy",
            str(out_mp4_p),
        ]
        print(f"[stitch] building {out_mp4_p.name} (1 segment)", flush=True)
        _run_ffmpeg_with_progress(cmd, expected_total_s=durations[0])
        print(f"[stitch] built {out_mp4_p}", flush=True)
        return

    # expected final duration (accounts for acrossfade/xfade overlap)
    total = durations[0]
    for i in range(1, n):
        d = min(cfg.xfade_s, durations[i - 1], durations[i])
        total = total + durations[i] - d
    expected_total_s = max(0.1, total)

    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-y" if cfg.overwrite else "-n",
        "-loglevel", "error",
        "-progress", "pipe:1",
        "-nostats",
    ]
    for p in segment_mp4s:
        cmd += ["-i", str(p)]

    # IMPORTANT: reset PTS per input to avoid xfade weirdness
    fc_lines: List[str] = []
    for i in range(n):
        fc_lines.append(f"[{i}:v]setpts=PTS-STARTPTS,format=yuv420p[v{i}]")
        fc_lines.append(f"[{i}:a]asetpts=PTS-STARTPTS[a{i}]")

    v_prev = "[v0]"
    a_prev = "[a0]"
    total_walk = durations[0]

    for i in range(1, n):
        v_cur = f"[v{i}]"
        a_cur = f"[a{i}]"

        d = min(cfg.xfade_s, durations[i - 1], durations[i])
        offset = max(0.0, total_walk - d)

        v_out = f"[v{i}x]"
        a_out = f"[a{i}x]"

        fc_lines.append(
            f"{v_prev}{v_cur}xfade=transition={cfg.xfade_transition}:duration={d:.3f}:offset={offset:.3f}{v_out}"
        )
        fc_lines.append(f"{a_prev}{a_cur}acrossfade=d={d:.3f}:c1=tri:c2=tri{a_out}")

        v_prev = v_out
        a_prev = a_out
        total_walk = total_walk + durations[i] - d

    cmd += [
        "-filter_complex", ";".join(fc_lines),
        "-map", v_prev,
        "-map", a_prev,
        "-c:v", "libx264",
        "-preset", cfg.preset,
        "-crf", str(cfg.crf),
        "-pix_fmt", "yuv420p",
        "-color_range", "2",
        "-colorspace", "bt709",
        "-color_primaries", "bt709",
        "-color_trc", "bt709",
        "-movflags", "+faststart",
        "-c:a", "aac",
        "-b:a", cfg.audio_bitrate,
        str(out_mp4_p),
    ]

    print(f"[stitch] building {out_mp4_p.name} ({n} segments, ~{expected_total_s:.1f}s)", flush=True)
    _run_ffmpeg_with_progress(cmd, expected_total_s=expected_total_s)
    print(f"[stitch] built {out_mp4_p}", flush=True)


def main(
    slides_dir: str,
    audio_dir: str,
    out_mp4: str,
    slides: str = "0",
    width: int = 1920,
    height: int = 1080,
    fps: int = 30,
    fade: float = 0.35,
    transition: str = "fade",
    zoompan: bool = True,
    tracker: bool = True,
    progress_bar: bool = True,
    quiet: bool = True,
    resume: bool = True,
    overwrite: bool = False,
    crf: int = 18,
    preset: str = "veryfast",
    audio_bitrate: str = "192k",
    fontfile: Optional[str] = None,
) -> None:
    slides_dir_p = Path(slides_dir)
    audio_dir_p = Path(audio_dir)
    out_mp4_p = Path(out_mp4)
    segments_dir = out_mp4_p.parent / "segments"
    segments_dir.mkdir(parents=True, exist_ok=True)

    if fontfile is None:
        font_path = _default_windows_font()
    else:
        font_path = Path(fontfile)

    cfg = VideoBuildConfig(
        w=width,
        h=height,
        fps=fps,
        xfade_s=fade,
        xfade_transition=transition,
        zoompan=zoompan,
        tracker=tracker,
        progress_bar=progress_bar,
        quiet=quiet,
        resume=resume,
        overwrite=overwrite,
        crf=crf,
        preset=preset,
        audio_bitrate=audio_bitrate,
        fontfile=font_path,
    )

    available = _discover_common_slide_ids(slides_dir_p, audio_dir_p, min_id=2)
    if not available:
        raise FileNotFoundError(
            f"No common slide ids found (need both PNG in {slides_dir_p} and MP3 in {audio_dir_p}, starting at 0002)."
        )

    chosen = _parse_indices(slides, available)
    if not chosen:
        raise ValueError(f"No slides selected by slides={slides!r}. Available: {available[0]}..{available[-1]}")

    segs, durs = build_slide_segments(
        slides_dir=str(slides_dir_p),
        audio_dir=str(audio_dir_p),
        segments_dir=str(segments_dir),
        slide_ids=chosen,
        cfg=cfg,
    )
    stitch_segments_crossfade(segs, durs, out_mp4=str(out_mp4_p), cfg=cfg)
    print(f"[done] {out_mp4_p}", flush=True)
