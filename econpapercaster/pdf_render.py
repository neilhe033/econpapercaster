from __future__ import annotations
from pathlib import Path
import fitz  # PyMuPDF
from tqdm import tqdm


def pdf_num_pages(pdf_path: Path) -> int:
    doc = fitz.open(str(pdf_path))
    n = len(doc)
    doc.close()
    return n


def render_pages_to_png(pdf_path: Path, out_dir: Path, pages_1based: list[int], dpi: int = 250) -> dict[int, Path]:
    pdf_path = pdf_path.expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    doc = fitz.open(str(pdf_path))
    max_pages = len(doc)

    zoom = dpi / 72.0
    mat = fitz.Matrix(zoom, zoom)

    out: dict[int, Path] = {}
    pbar = tqdm(
        pages_1based,
        total=len(pages_1based),
        desc="[1] Rendering pages",
        unit="page",
        bar_format="{desc} {n_fmt}/{total_fmt} | last={postfix} | {elapsed}<{remaining}",
    )
    for p in pbar:
        if p < 1 or p > max_pages:
            continue
        pix = doc[p - 1].get_pixmap(matrix=mat, alpha=False)
        fn = out_dir / f"{p:04d}.png"
        pix.save(str(fn))
        out[p] = fn
        pbar.set_postfix_str(str(p))

    doc.close()
    return out