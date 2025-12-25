# econpapercaster/page_text.py
from __future__ import annotations

import json
from pathlib import Path
from typing import Sequence


def export_pages_jsonl(
    pdf_path: str | Path,
    out_jsonl: str | Path,
    pages_1based: Sequence[int],
    overwrite: bool = False,
) -> Path:
    """
    Export per-page plain text into JSONL:
      {"page": <1-based>, "text": "...", "image_caption": ""}
    """
    pdf_path = Path(pdf_path).expanduser().resolve()
    out_jsonl = Path(out_jsonl).expanduser().resolve()
    out_jsonl.parent.mkdir(parents=True, exist_ok=True)

    if out_jsonl.exists() and not overwrite:
        return out_jsonl

    try:
        import fitz  # PyMuPDF
        _export_with_pymupdf(pdf_path, out_jsonl, pages_1based, fitz)
        return out_jsonl
    except ModuleNotFoundError:
        pass

    try:
        import pdfplumber
        _export_with_pdfplumber(pdf_path, out_jsonl, pages_1based, pdfplumber)
        return out_jsonl
    except ModuleNotFoundError as e:
        raise ModuleNotFoundError(
            "Need one of: PyMuPDF (fitz) or pdfplumber to export page text."
        ) from e


def _export_with_pymupdf(pdf_path: Path, out_jsonl: Path, pages_1based: Sequence[int], fitz_mod) -> None:
    doc = fitz_mod.open(str(pdf_path))
    try:
        with open(out_jsonl, "w", encoding="utf-8") as f:
            for p in pages_1based:
                if p < 1 or p > len(doc):
                    continue
                page = doc[p - 1]
                text = page.get_text("text") or ""
                f.write(json.dumps({"page": int(p), "text": text, "image_caption": ""}, ensure_ascii=False) + "\n")
    finally:
        doc.close()


def _export_with_pdfplumber(pdf_path: Path, out_jsonl: Path, pages_1based: Sequence[int], pdfplumber_mod) -> None:
    with pdfplumber_mod.open(str(pdf_path)) as pdf:
        with open(out_jsonl, "w", encoding="utf-8") as f:
            for p in pages_1based:
                if p < 1 or p > len(pdf.pages):
                    continue
                page = pdf.pages[p - 1]
                text = page.extract_text() or ""
                f.write(json.dumps({"page": int(p), "text": text, "image_caption": ""}, ensure_ascii=False) + "\n")
