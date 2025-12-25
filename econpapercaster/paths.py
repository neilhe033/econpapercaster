# econpapercaster/paths.py
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ProjectPaths:
    root: Path
    pages_dir: Path       # 1_pages
    slides_dir: Path      # 2_slides
    text_dir: Path        # 3_pages   (pages.jsonl)
    scripts_dir: Path     # 4_scripts (script.tsv + pages/*.json)
    audio_dir: Path       # 5_audio
    video_dir: Path       # 6_video
    subs_dir: Path        # 7_subtitles


def _slugify(name: str) -> str:
    s = name.strip()
    s = re.sub(r"\s+", "_", s)
    s = re.sub(r"[^A-Za-z0-9._-]+", "", s)
    return s or "paper"


def make_project_paths(out_dir: Path, pdf_path: Path, reuse_existing: bool = True) -> ProjectPaths:
    out_dir = out_dir.expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    base = _slugify(pdf_path.stem)
    root = out_dir / base

    if not reuse_existing:
        if root.exists():
            k = 1
            while (out_dir / f"{base}-{k}").exists():
                k += 1
            root = out_dir / f"{base}-{k}"

    return ProjectPaths(
        root=root,
        pages_dir=root / "1_pages",
        slides_dir=root / "2_slides",
        text_dir=root / "3_pages",
        scripts_dir=root / "4_scripts",
        audio_dir=root / "5_audio",
        video_dir=root / "6_video",
        subs_dir=root / "7_subtitles",
    )


def ensure_dirs(p: ProjectPaths) -> None:
    p.root.mkdir(parents=True, exist_ok=True)
    p.pages_dir.mkdir(parents=True, exist_ok=True)
    p.slides_dir.mkdir(parents=True, exist_ok=True)
    p.text_dir.mkdir(parents=True, exist_ok=True)
    p.scripts_dir.mkdir(parents=True, exist_ok=True)
    p.audio_dir.mkdir(parents=True, exist_ok=True)
    p.video_dir.mkdir(parents=True, exist_ok=True)
    p.subs_dir.mkdir(parents=True, exist_ok=True)
