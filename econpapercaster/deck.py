from __future__ import annotations

import csv
import re
from pathlib import Path
from typing import Dict, Optional

from pptx import Presentation
from pptx.util import Inches

_NUM_RE = re.compile(r"(\d+)")


def _page_from_filename(p: Path) -> int:
    m = _NUM_RE.search(p.stem)
    return int(m.group(1)) if m else 0


def load_script_tsv(tsv_path: Path) -> Dict[int, str]:
    """
    TSV header should contain at least:
      page    voiceover
    Returns: page -> voiceover
    """
    out: Dict[int, str] = {}
    if not tsv_path.exists():
        return out

    with open(tsv_path, "r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f, delimiter="\t")
        for row in reader:
            try:
                page = int((row.get("page") or "").strip())
            except Exception:
                continue
            text = (row.get("voiceover") or row.get("text") or "").strip()
            if text:
                out[page] = text
    return out


def build_pptx_from_slides(
    slides_dir: Path,
    out_pptx: Path,
    notes_map: Optional[Dict[int, str]] = None,
    width_in: float = 13.333,  # 16:9
    height_in: float = 7.5,
) -> Path:
    slides_dir = slides_dir.resolve()
    out_pptx = out_pptx.resolve()
    out_pptx.parent.mkdir(parents=True, exist_ok=True)

    pngs = sorted(slides_dir.glob("*.png"), key=_page_from_filename)

    prs = Presentation()
    prs.slide_width = Inches(width_in)
    prs.slide_height = Inches(height_in)
    blank = prs.slide_layouts[6]

    for png in pngs:
        page = _page_from_filename(png)

        slide = prs.slides.add_slide(blank)

        # ✅ Correct API: add_picture
        slide.shapes.add_picture(
            str(png),
            0,
            0,
            width=prs.slide_width,
            height=prs.slide_height,
        )

        if notes_map is not None:
            note = notes_map.get(page, "")
            if note:
                slide.notes_slide.notes_text_frame.text = note

    prs.save(str(out_pptx))
    return out_pptx
