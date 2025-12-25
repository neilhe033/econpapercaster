from __future__ import annotations

from pathlib import Path

from PIL import Image
from tqdm import tqdm

from .pdf_render import render_pages_to_png


def _autocrop_whitespace(img: Image.Image, thr: int = 245, pad: int = 10) -> Image.Image:
    """
    Auto-crop near-white margins.
    thr: pixels >= thr treated as white.
    pad: extra pixels kept around content.
    """
    g = img.convert("L")
    # mask: 255 where content (non-white), 0 where white
    mask = g.point(lambda p: 255 if p < thr else 0, mode="L")
    bbox = mask.getbbox()
    if not bbox:
        return img

    x0, y0, x1, y1 = bbox
    x0 = max(0, x0 - pad)
    y0 = max(0, y0 - pad)
    x1 = min(img.width, x1 + pad)
    y1 = min(img.height, y1 + pad)
    return img.crop((x0, y0, x1, y1))


def _fit_contain(img: Image.Image, box_w: int, box_h: int) -> Image.Image:
    """Resize to fit inside (box_w, box_h) preserving aspect ratio."""
    w, h = img.size
    s = min(box_w / w, box_h / h)
    new_w = max(1, int(w * s))
    new_h = max(1, int(h * s))
    return img.resize((new_w, new_h), Image.Resampling.LANCZOS)


def make_two_up_slide_fixed(
    left_png: Path,
    right_png: Path,
    out_png: Path,
    out_w: int = 1920,
    out_h: int = 1080,
    gutter: int = 48,
    margin: int = 40,
    crop_white: bool = True,
    crop_thr: int = 250,
    crop_pad: int = 4,
    bg=(255, 255, 255),
) -> None:
    L = Image.open(left_png).convert("RGB")
    R = Image.open(right_png).convert("RGB")

    if crop_white:
        L = _autocrop_whitespace(L, thr=crop_thr, pad=crop_pad)
        R = _autocrop_whitespace(R, thr=crop_thr, pad=crop_pad)

    canvas = Image.new("RGB", (out_w, out_h), bg)

    avail_w = out_w - 2 * margin - gutter
    slot_w = avail_w // 2
    slot_h = out_h - 2 * margin

    Lf = _fit_contain(L, slot_w, slot_h)
    Rf = _fit_contain(R, slot_w, slot_h)

    # left slot origin
    lx = margin + (slot_w - Lf.width) // 2
    ly = margin + (slot_h - Lf.height) // 2
    # right slot origin
    rx0 = margin + slot_w + gutter
    rx = rx0 + (slot_w - Rf.width) // 2
    ry = margin + (slot_h - Rf.height) // 2

    canvas.paste(Lf, (lx, ly))
    canvas.paste(Rf, (rx, ry))

    out_png.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_png, format="PNG", optimize=False)


def build_two_up_slides(
    pdf_path: Path,
    pages_dir: Path,
    slides_dir: Path,
    target_pages_1based: list[int],
    dpi: int = 250,
    gutter: int = 48,
    out_w: int = 1920,
    out_h: int = 1080,
    margin: int = 40,
    crop_white: bool = True,
) -> dict[int, Path]:
    slides_dir.mkdir(parents=True, exist_ok=True)
    pages_dir.mkdir(parents=True, exist_ok=True)

    # Pass 1: compute which single-page PNGs are needed (p and p-1)
    needed_pages: set[int] = set()
    pbar = tqdm(
        target_pages_1based,
        total=len(target_pages_1based),
        desc="[2] Planning needed page PNGs",
        unit="page",
        bar_format="{desc} {n_fmt}/{total_fmt} | last={postfix} | {elapsed}<{remaining}",
    )
    for p in pbar:
        if p <= 1:
            continue
        needed_pages.add(p)
        needed_pages.add(p - 1)
        pbar.set_postfix_str(str(p))

    # Render any missing page PNGs
    missing = [p for p in sorted(needed_pages) if not (pages_dir / f"{p:04d}.png").exists()]
    if missing:
        render_pages_to_png(pdf_path, pages_dir, missing, dpi=dpi)

    # Pass 2: build two-up slides
    out: dict[int, Path] = {}
    pbar2 = tqdm(
        target_pages_1based,
        total=len(target_pages_1based),
        desc="[2] Writing slide PNGs",
        unit="slide",
        bar_format="{desc} {n_fmt}/{total_fmt} | last={postfix} | {elapsed}<{remaining}",
    )
    for p in pbar2:
        if p <= 1:
            continue

        left_png = pages_dir / f"{p-1:04d}.png"
        right_png = pages_dir / f"{p:04d}.png"
        if not left_png.exists() or not right_png.exists():
            continue

        out_png = slides_dir / f"{p:04d}.png"
        make_two_up_slide_fixed(
            left_png,
            right_png,
            out_png,
            out_w=out_w,
            out_h=out_h,
            gutter=gutter,
            margin=margin,
            crop_white=crop_white,
        )
        out[p] = out_png
        pbar2.set_postfix_str(str(p))

    return out
