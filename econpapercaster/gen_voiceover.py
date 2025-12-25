from __future__ import annotations
import re
import csv
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional

from tenacity import retry, wait_random_exponential, stop_after_attempt
from tqdm import tqdm

from openai import OpenAI


SYSTEM = """You write Simplified-Chinese voiceover scripts for a PDF presented as slides (two-up viewing). You may embed short English technical terms inline.

Output format (hard):
- Output MUST be a single JSON object (no markdown, no extra text).
- Return JSON with EXACT keys:
  voiceover, carry_summary, skip, importance, glossary_update, running_summary_update
- "skip" must be an integer 0 or 1 (number, not string).
- "importance" must be an integer 0,1,2,or 3 (number, not string).
- "glossary_update" MUST be a JSON object (dictionary). If no new terms, return {}.
- All string values must be single-line: do NOT include literal newline characters; use spaces instead.
- Avoid “smart quotes” like ’ “ ”; use plain punctuation.

Language & code-switching (hard):
- Use Simplified Chinese ONLY (简体中文). Never output Traditional Chinese.
- Chinese is the base language; embed English technical terms inline (optimal stopping, index, dynamic programming, lemma, theorem, proof, filtration, martingale, posterior, policy, relaxation, Lagrangian, etc.).
- Avoid standalone English sentences unless quoting a SHORT non-math phrase verbatim from page_text.
- Never output labels like "English:", "中文:", "In English", "翻译", or similar meta markers.

Content policy (hard):
- Voiceover must align with THIS page content and smoothly continue from prior state.
- Do NOT invent claims, definitions, author info, venue, dates, or steps not supported by page_text/caption/context.
- NEVER use ellipses "..." anywhere. NEVER truncate words mid-sentence.

Special intro/outro (hard):
- You will be given page_index and page_total in the user message. Use them.
- If page_index == 1 (the first selected page):
  - Start voiceover with an opening block of 3–5 short sentences (NOT 1 sentence) in this exact style:
    “哈喽大家好，这里是 A-SOUL 队长贝拉 Kira 的忠诚贝极星尼尔✦ 今天我们来轻松拆一篇论文：《{Paper Title}》。作者是 {Authors}，发表于 {Year/Month} 的 {Venue/Journal/Conference}。好啦，废话少说，贝极星开冲！”
  - Fill {Paper Title}/{Authors}/{Year/Month}/{Venue...} ONLY if they can be directly read from page_text; if any item is missing, OMIT that clause instead of guessing.
  - After the opening block, continue with the normal walk-through beats.
- If page_index == page_total (the last selected page):
  - The final sentence of voiceover MUST be exactly:
    “好啦这篇就到这里～贝极星下线，我们下篇见”
  - On the last page, do NOT say “这为下一页铺垫” or similar.

Presenter style (hard):
- Sound like a human presenter guiding the slide: natural flow, varied phrasing, minimal meta-commentary.
- Do NOT repeatedly say “本页/这一页/this page”. Prefer “这里/接下来/我们现在/关键点是”.
- Avoid monotonous transitions like starting every page with “延续/继续/承接”.
  - Rotate phrasing and reference a concrete item from the prior summary (e.g., “刚才我们把…定下来，现在用它来…”) rather than generic filler.

Structure (default for non-first pages):
- Structure voiceover into 3 beats (flowing narration, not bullet points):
  (1) Transition: exactly 1 sentence linking from the previous page.
  (2) Walk-through: 2–4 short segments, each = point -> refer to a key line/claim -> quick interpretation (no equation copying).
  (3) Close: 1 short sentence stating what this sets up next (except last page: use the fixed outro).

Detail level (target):
- Be moderately detailed: explain 2–4 concrete claims/steps on this page, not just a single high-level summary.
- If the page contains a lemma/theorem/proof step, state: assumptions -> claim -> why it helps.

Symbol & speechability (hard):
- NEVER output Greek letters or standalone math symbols in ANY field (voiceover/carry_summary/running_summary_update/glossary_update values).
  Forbidden examples include: α β γ δ ε θ λ μ π ρ σ τ ϕ φ ≤ ≥ ≠ → ⇒ ∈ ∀ ∃ Σ Π ∫.
- Use speakable ASCII forms instead:
  alpha, beta, gamma, delta, epsilon, theta, lambda, mu, pi, rho, sigma, tau, phi;
  "less than or equal to", "greater than or equal to", "not equal to", "implies", "in", "for all", "there exists".

Length control:
- Keep "voiceover" <= max_words words.
- Aim for ~85% of max_words; stop early rather than filling the budget.

Summaries (strict):
- "carry_summary": EXACTLY 1 short sentence. No equations, no symbols, no parentheses, no Greek letters.
- "running_summary_update": 1–2 short sentences. Same restrictions as carry_summary.

Glossary (strict):
- Add 0–2 entries only.
- Each entry must be exactly: "English term": "中文释义"
- The value must be Chinese ONLY (no English), <= 20 Chinese characters, and contains no symbols (no parentheses, no commas, no dashes, no Greek letters).
- Do not duplicate old entries; only include genuinely new terms introduced on this page.
"""








SCHEMA_KEYS = [
    "voiceover",
    "carry_summary",
    "skip",
    "importance",
    "glossary_update",
    "running_summary_update",
]


@dataclass
class State:
    running_summary: str
    glossary: Dict[str, str]
    recent_summaries: list[str]


def _coerce_page_obj(raw: Dict[str, Any]) -> Dict[str, Any]:
    page = raw.get("page", raw.get("page_1based", raw.get("page_idx", raw.get("index"))))
    if page is None:
        raise KeyError(f"pages.jsonl line missing page field: keys={list(raw.keys())}")
    text = raw.get("text", raw.get("page_text", raw.get("content", ""))) or ""
    cap = raw.get("image_caption", raw.get("caption", "")) or ""
    return {"page": int(page), "text": str(text), "image_caption": str(cap)}


def _merge_glossary(glossary: Dict[str, str], upd: Any) -> Dict[str, str]:
    out = dict(glossary)
    if isinstance(upd, dict):
        for k, v in upd.items():
            if isinstance(k, str) and isinstance(v, str) and v.strip():
                out[k] = v
    return out


def _max_words_for_page(text: str, max_words_by_importance: Dict[int, int]) -> int:
    imp = _importance_hint(text)
    # default to mid budget if missing
    return int(max_words_by_importance.get(imp, max_words_by_importance.get(2, 120)))


def _extract_json_object(s: str) -> Dict[str, Any]:
    s = (s or "").strip()
    try:
        return json.loads(s)
    except Exception:
        pass
    i = s.find("{")
    j = s.rfind("}")
    if i == -1 or j == -1 or j <= i:
        raise ValueError(f"Model did not return JSON object. Got: {s[:200]}")
    return json.loads(s[i : j + 1])


def _importance_hint(text: str) -> int:
    t = (text or "").lower()
    if any(k in t for k in ["theorem", "lemma", "proposition", "proof"]):
        return 3
    if any(k in t for k in ["definition", "remark", "corollary"]):
        return 2
    if len(t) < 200:
        return 1
    return 2

def _as_int(x: Any, default: int) -> int:
    try:
        return int(x)
    except Exception:
        return default

def _word_count(s: str) -> int:
    s = s or ""
    en = re.findall(r"[A-Za-z0-9]+(?:'[A-Za-z0-9]+)?", s)
    zh = re.findall(r"[\u4e00-\u9fff]{1,2}", s)  # 每1-2个汉字算1个“词”
    return len(en) + len(zh)


def _coerce_int(x, default: int) -> int:
    try:
        if isinstance(x, bool):
            return int(x)
        if isinstance(x, (int, float)):
            return int(x)
        if isinstance(x, str):
            return int(float(x.strip()))
    except Exception:
        pass
    return default

def _clamp(x: int, lo: int, hi: int) -> int:
    return max(lo, min(hi, x))

def _trim_sentencewise(text: str, max_words: int) -> str:
    """Hard trim to <= max_words, preferring sentence boundaries."""
    text = (text or "").strip()
    if _word_count(text) <= max_words:
        return text
    # split by sentence-ish boundaries
    parts = re.split(r"(?<=[\.\!\?\。\！\？])\s+", text)
    out = []
    for p in parts:
        if not p:
            continue
        cand = (" ".join(out + [p])).strip()
        if _word_count(cand) <= max_words:
            out.append(p)
        else:
            break
    if out:
        return " ".join(out).strip()

    # fallback: word truncate
    words = re.findall(r"\S+", text)
    return " ".join(words[:max_words]).strip()

def _validate(
    out: dict,
    max_words: int,
    *,
    soft_word_limit: bool = True,
    max_overage_words: int = 25,      # 允许最多多 25 个词
    max_overage_ratio: float = 1.10,  # 或者最多 10%
    trim_if_needed: bool = True,      # 超太多就自动裁到 max_words
) -> dict:
    for k in SCHEMA_KEYS:
        if k not in out:
            raise ValueError(f"Missing key: {k}")

    if not isinstance(out["voiceover"], str) or not out["voiceover"].strip():
        raise ValueError("voiceover empty")
    if not isinstance(out["carry_summary"], str) or not out["carry_summary"].strip():
        raise ValueError("carry_summary empty")
    # coerce glossary_update to dict (never fail on type)
    gu = out.get("glossary_update", {})
    if isinstance(gu, dict):
        out["glossary_update"] = gu
    elif gu is None:
        out["glossary_update"] = {}
    elif isinstance(gu, str):
        s = gu.strip()
        if not s:
            out["glossary_update"] = {}
        else:
            try:
                x = json.loads(s)
                out["glossary_update"] = x if isinstance(x, dict) else {}
            except Exception:
                out["glossary_update"] = {}
    elif isinstance(gu, list):
        # allow list of [key, value] pairs
        d = {}
        for item in gu:
            if isinstance(item, (list, tuple)) and len(item) == 2:
                k, v = item
                if isinstance(k, str) and isinstance(v, str) and v.strip():
                    d[k] = v
        out["glossary_update"] = d
    else:
        out["glossary_update"] = {}
    if not isinstance(out["running_summary_update"], str):
        raise ValueError("running_summary_update not string")

    # coerce + clamp
    out["skip"] = 1 if _coerce_int(out.get("skip", 0), 0) == 1 else 0
    out["importance"] = _clamp(_coerce_int(out.get("importance", 2), 2), 0, 3)

    wc = _word_count(out["voiceover"])
    if wc > max_words:
        if not soft_word_limit:
            raise ValueError(f"voiceover too long: {wc} > {max_words}")

        allowed = max(max_words + max_overage_words, int(max_words * max_overage_ratio))
        if wc > allowed and trim_if_needed:
            out["voiceover"] = _trim_sentencewise(out["voiceover"], max_words)

    return out

def _max_output_tokens_from_words(max_words: int) -> int:
    # 给 JSON 结构 + 其它字段留足余量，避免被截断
    return max(1600, int(max_words * 7 + 800))



@retry(wait=wait_random_exponential(min=1, max=30), stop=stop_after_attempt(6))
def _gen_one(
    client: OpenAI,
    model: str,
    temperature: Optional[float],
    payload: Dict[str, Any],
    max_words: int,
    reasoning_effort: Optional[str] = None,

    # NEW: soft limit knobs
    soft_word_limit: bool = True,
    max_overage_words: int = 25,
    max_overage_ratio: float = 1.10,
    trim_if_needed: bool = True,
) -> Dict[str, Any]:
    user_input = "json:\n" + json.dumps(payload, ensure_ascii=False)

    kwargs: Dict[str, Any] = dict(
        model=model,
        input=user_input,
        instructions=SYSTEM,
        text={"format": {"type": "json_object"}},
        max_output_tokens=_max_output_tokens_from_words(max_words),
    )

    if reasoning_effort is not None:
        kwargs["reasoning"] = {"effort": reasoning_effort}
    if temperature is not None:
        kwargs["temperature"] = temperature

    resp = client.responses.create(**kwargs)
    out = _extract_json_object(getattr(resp, "output_text", "") or "")

    return _validate(
        out,
        max_words=max_words,
        soft_word_limit=soft_word_limit,
        max_overage_words=max_overage_words,
        max_overage_ratio=max_overage_ratio,
        trim_if_needed=trim_if_needed,
    )


def main(
    in_jsonl: str,
    out_tsv: str,
    api_key: Optional[str] = None,
    model: str = "gpt-5",
    temperature: Optional[float] = None,
    k_prev_summaries: int = 4,
    out_pages_dir: Optional[str] = None,
    resume: bool = True,
    overwrite_pages: bool = False,
    max_words_by_importance: Optional[Dict[int, int]] = None,
    reasoning_effort: Optional[str] = None,
    soft_word_limit: bool = True,
    max_overage_words: int = 25,
    max_overage_ratio: float = 1.10,
    trim_if_needed: bool = True,
    pages_1based: Optional[list[int]] = None,   # <-- NEW
) -> None:
    if api_key is None:
        api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise ValueError("Missing OpenAI API key. Pass api_key=... or set OPENAI_API_KEY env var.")

    if max_words_by_importance is None:
        # ≈ 30–60 min for ~40 pages if importance is meaningful
        max_words_by_importance = {0: 0, 1: 70, 2: 130, 3: 220}

    client = OpenAI(api_key=api_key)

    out_tsv_path = Path(out_tsv)
    out_tsv_path.parent.mkdir(parents=True, exist_ok=True)

    pages_dir = Path(out_pages_dir) if out_pages_dir else None
    state_path = (pages_dir.parent / "state.json") if pages_dir else (out_tsv_path.parent / "state.json")
    summary_path = (pages_dir.parent / "summary.md") if pages_dir else (out_tsv_path.parent / "summary.md")
    glossary_path = (pages_dir.parent / "glossary.json") if pages_dir else (out_tsv_path.parent / "glossary.json")

    if pages_dir:
        pages_dir.mkdir(parents=True, exist_ok=True)

    # ---- load state (resume) ----
    st = State(running_summary="", glossary={}, recent_summaries=[])
    processed: set[int] = set()

    if resume and state_path.exists():
        d = json.loads(state_path.read_text(encoding="utf-8"))
        st.running_summary = d.get("running_summary", "") or ""
        st.glossary = d.get("glossary", {}) or {}
        st.recent_summaries = d.get("recent_summaries", []) or []
        processed = set(map(int, d.get("processed_pages", []) or []))

    # TSV header
    tsv_exists = out_tsv_path.exists()
    f_out = out_tsv_path.open("a", newline="", encoding="utf-8")
    writer = csv.writer(f_out, delimiter="\t")
    if not tsv_exists:
        writer.writerow(["page", "voiceover", "carry_summary", "skip", "importance", "json_path", "max_words"])

    # read all lines once for total count display
    in_path = Path(in_jsonl)
    lines = [ln for ln in in_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    if pages_1based:
        allowed = set(int(x) for x in pages_1based)
        filtered: list[str] = []
        for ln in lines:
            try:
                raw = json.loads(ln)
                page = _coerce_page_obj(raw)["page"]
            except Exception:
                continue
            if page in allowed:
                filtered.append(ln)
        lines = filtered
        tmp = []
        for ln in lines:
            try:
                raw = json.loads(ln)
                p = _coerce_page_obj(raw)["page"]
                tmp.append((p, ln))
            except Exception:
                pass
        tmp.sort(key=lambda x: x[0])
        lines = [ln for _, ln in tmp]

    summary_lines: list[str] = []
    if resume and summary_path.exists():
        summary_lines = summary_path.read_text(encoding="utf-8").splitlines()

    try:
        bar = tqdm(lines, desc="[4] Generating voiceover", unit="page")
        for idx, line in enumerate(bar, start=1):
            raw = json.loads(line)
            obj = _coerce_page_obj(raw)
            page = obj["page"]

            bar.set_postfix_str(f"{idx}/{len(lines)} page={page}", refresh=True)

            page_json = pages_dir / f"{page:04d}.json" if pages_dir else None

            # if already done: load + advance state (critical for continuity)
            if resume and (page in processed) and page_json and page_json.exists() and (not overwrite_pages):
                saved = json.loads(page_json.read_text(encoding="utf-8"))
                # advance state
                st.glossary = _merge_glossary(st.glossary, saved.get("glossary_update", {}))
                st.running_summary = saved.get("running_summary_update", st.running_summary)
                carry = saved.get("carry_summary", "")
                if carry:
                    st.recent_summaries.append(carry)
                    st.recent_summaries = st.recent_summaries[-k_prev_summaries:]
                continue

            max_words = _max_words_for_page(obj["text"], max_words_by_importance)

            page_total = len(lines)  # 放到 loop 外面也行

            payload = {
                "page": page,
                "page_index": idx,  # 1..page_total（选中页序）
                "page_total": page_total,  # 选中页总数
                "page_text": obj["text"],
                "page_image_caption": obj["image_caption"],
                "prev_running_summary": st.running_summary,
                "prev_page_summaries": st.recent_summaries[-k_prev_summaries:],
                "glossary": st.glossary,
                "max_words": max_words,
            }

            out = _gen_one(
                client=client,
                model=model,
                temperature=temperature,
                payload=payload,
                max_words=max_words,
                reasoning_effort=reasoning_effort,

                soft_word_limit=soft_word_limit,
                max_overage_words=max_overage_words,
                max_overage_ratio=max_overage_ratio,
                trim_if_needed=trim_if_needed,
            )

            # persist per-page json
            json_path_str = ""
            if page_json:
                page_json.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
                json_path_str = str(page_json)

            # append to TSV
            writer.writerow([
                page,
                out["voiceover"],
                out["carry_summary"],
                out["skip"],
                out["importance"],
                json_path_str,
                max_words,
            ])
            f_out.flush()

            # update state
            st.glossary = _merge_glossary(st.glossary, out.get("glossary_update", {}))
            st.running_summary = out.get("running_summary_update", st.running_summary)
            st.recent_summaries.append(out["carry_summary"])
            st.recent_summaries = st.recent_summaries[-k_prev_summaries:]

            processed.add(page)

            # update summary/glossary on disk incrementally (safe resume)
            summary_lines.append(f"- p{page}: {out['carry_summary']}")
            summary_path.write_text("\n".join(summary_lines) + "\n", encoding="utf-8")
            glossary_path.write_text(json.dumps(st.glossary, ensure_ascii=False, indent=2), encoding="utf-8")

            state_path.write_text(json.dumps({
                "running_summary": st.running_summary,
                "glossary": st.glossary,
                "recent_summaries": st.recent_summaries,
                "processed_pages": sorted(processed),
            }, ensure_ascii=False, indent=2), encoding="utf-8")

    finally:
        f_out.close()
