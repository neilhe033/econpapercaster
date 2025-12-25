# econpapercaster.py
from __future__ import annotations

from pathlib import Path

from econpapercaster.ranges import parse_indices_1based
from econpapercaster.paths import make_project_paths, ensure_dirs
from econpapercaster.pdf_render import pdf_num_pages, render_pages_to_png
from econpapercaster.slides import build_two_up_slides
from econpapercaster.deck import build_pptx_from_slides, load_script_tsv
from econpapercaster.page_text import export_pages_jsonl
from econpapercaster.gen_voiceover import main as gen_voiceover_main
from econpapercaster.gen_audio_edge import main as gen_audio_edge_main
from econpapercaster.gen_video_ffmpeg import main as gen_video_ffmpeg_main
from econpapercaster.gen_srt import main as gen_srt_main


def parse_steps(steps: str, max_step: int) -> list[int]:
    s = steps.strip().lower()
    if s in {"", "0", "all"}:
        return list(range(1, max_step + 1))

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
            out.update(range(a, b + 1))
        else:
            out.add(int(part))

    out = {x for x in out if 1 <= x <= max_step}
    return sorted(out)


def run(
    pdf: str | Path,
    out: str | Path,
    pages: str = "0",
    steps: str = "0",
    dpi: int = 300,
    gutter: int = 64,
    out_w: int = 1920,
    out_h: int = 1080,
    margin: int = 40,
    crop_white: bool = True,
    # step 2b
    make_pptx: bool = True,
    pptx_with_notes: bool = False,
    # step 4
    openai_api_key: str | None = None,
    openai_model: str = "gpt-5",
    openai_temperature: float | None = None,

    # step 6
    video_fps: int = 30,
    video_fade: float = 0.25,
    video_crf: int = 18,
    video_preset: str = "veryfast",

) -> None:
    pdf_path = Path(pdf).expanduser().resolve()
    out_dir = Path(out).expanduser().resolve()

    n_pages = pdf_num_pages(pdf_path)
    target_pages = parse_indices_1based(pages, n_pages)

    step_list = parse_steps(steps, 7)

    proj = make_project_paths(out_dir, pdf_path, reuse_existing=True)
    ensure_dirs(proj)

    # ---- step 1 ----
    if 1 in step_list:
        render_pages_to_png(pdf_path, proj.pages_dir, target_pages, dpi=dpi)
        print(f"[1] pages -> {proj.pages_dir}")
    else:
        if (2 in step_list) and (not any(proj.pages_dir.glob("*.png"))):
            raise FileNotFoundError(f"Step 2 needs PNG pages in {proj.pages_dir}. Run step 1 first.")

    # ---- step 2 ----
    if 2 in step_list:
        slides = build_two_up_slides(
            pdf_path=pdf_path,
            pages_dir=proj.pages_dir,
            slides_dir=proj.slides_dir,
            target_pages_1based=target_pages,
            dpi=dpi,
            gutter=gutter,
            out_w=out_w,
            out_h=out_h,
            margin=margin,
            crop_white=crop_white,
        )
        print(f"[2] slides ({len(slides)}) -> {proj.slides_dir}")

        if make_pptx:
            notes_map = None
            if pptx_with_notes:
                tsv = proj.scripts_dir / "script.tsv"
                if tsv.exists():
                    notes_map = load_script_tsv(tsv)
                else:
                    print(f"[2b] pptx_with_notes=True but missing {tsv}; build PPTX without notes")

            out_pptx = proj.slides_dir / "slides.pptx"
            build_pptx_from_slides(
                slides_dir=proj.slides_dir,
                out_pptx=out_pptx,
                notes_map=notes_map,
            )
            print(f"[2b] pptx -> {out_pptx}")

    # ---- step 3 ----
    if 3 in step_list:
        out_jsonl = proj.text_dir / "pages.jsonl"
        export_pages_jsonl(
            pdf_path=pdf_path,
            out_jsonl=out_jsonl,
            pages_1based=target_pages,
            overwrite=True,
        )
        print(f"[3] page text -> {out_jsonl}")

    # ---- step 4 ----
    if 4 in step_list:
        if not openai_api_key:
            raise ValueError("Step 4 requires openai_api_key (set it in main()).")

        in_jsonl = proj.text_dir / "pages.jsonl"
        out_tsv = proj.scripts_dir / "script.tsv"
        if not in_jsonl.exists():
            raise FileNotFoundError(f"Missing {in_jsonl}. Run step 3 first.")

        kwargs = dict(
            in_jsonl=str(in_jsonl),
            out_tsv=str(out_tsv),
            api_key=openai_api_key,
            model=openai_model,
            k_prev_summaries=4,
            out_pages_dir=str(proj.scripts_dir / "pages"),
            resume=True,
            overwrite_pages=False,
            max_words_by_importance={0: 0, 1: 70, 2: 130, 3: 220},
            soft_word_limit=True,
            max_overage_words=25,
            max_overage_ratio=1.10,
            trim_if_needed=True,
            reasoning_effort="low",
            pages_1based=target_pages,  # <-- NEW
        )

        # gpt-5: don't pass temperature at all
        if openai_temperature is not None:
            kwargs["temperature"] = openai_temperature

        gen_voiceover_main(**kwargs)
        print(f"[4] script -> {out_tsv}")
        print(f"[4] per-page json -> {proj.scripts_dir / 'pages'}")
        print(f"[4] state -> {proj.scripts_dir / 'state.json'}")
        print(f"[4] summary -> {proj.scripts_dir / 'summary.md'}")
        print(f"[4] glossary -> {proj.scripts_dir / 'glossary.json'}")


    # ---- step 5 ----
    if 5 in step_list:
        in_tsv = proj.scripts_dir / "script.tsv"
        if not in_tsv.exists():
            raise FileNotFoundError(f"Missing {in_tsv}. Run step 4 first.")

        out_audio_dir = proj.root / "5_audio"
        gen_audio_edge_main(
            in_tsv=str(in_tsv),
            out_audio_dir=str(out_audio_dir),
            voice="zh-CN-XiaoyiNeural",
            rate="+0%",
            volume="+0%",
            audio_ext="mp3",
            concurrency=3,
            resume=True,
            overwrite=False,
        )
        print(f"[5] audio -> {out_audio_dir}")
    # ---- step 6 ----
    if 6 in step_list:
        slides_dir = proj.slides_dir
        audio_dir = proj.root / "5_audio"

        if not any(Path(slides_dir).glob("*.png")):
            raise FileNotFoundError(f"Missing slide images in {slides_dir}. Run step 2 first.")
        if not audio_dir.exists():
            raise FileNotFoundError(f"Missing audio dir {audio_dir}. Run step 5 first.")

        out_video_dir = proj.root / "6_video"
        out_video_dir.mkdir(parents=True, exist_ok=True)
        out_mp4 = out_video_dir / "final.mp4"

        gen_video_ffmpeg_main(
            slides_dir=str(slides_dir),
            audio_dir=str(audio_dir),
            out_mp4=str(out_mp4),
            slides="0",                 # 0/all => 自动用 0002..max
            width=out_w,
            height=out_h,
            fps=video_fps,
            fade=video_fade,
            transition="fade",          # 可改 "smoothleft"/"circleopen" 等
            zoompan=False,
            tracker=False,
            progress_bar=True,
            resume=True,
            overwrite=False,
            crf=video_crf,
            preset=video_preset,
            audio_bitrate="192k",
            fontfile=None,              # 默认会自动找 C:\Windows\Fonts\arial.ttf 等
        )

        print(f"[6] video -> {out_mp4}")
    # ---- step 7 ----
    if 7 in step_list:
        slides_dir = proj.slides_dir
        audio_dir = proj.root / "5_audio"
        pages_json_dir = proj.scripts_dir / "pages"

        if not any(Path(slides_dir).glob("*.png")):
            raise FileNotFoundError(f"Missing slide images in {slides_dir}. Run step 2 first.")
        if not audio_dir.exists():
            raise FileNotFoundError(f"Missing audio dir {audio_dir}. Run step 5 first.")
        if not pages_json_dir.exists():
            raise FileNotFoundError(f"Missing per-page json dir {pages_json_dir}. Run step 4 first.")

        out_sub_dir = proj.root / "7_subtitles"
        out_sub_dir.mkdir(parents=True, exist_ok=True)
        out_srt = out_sub_dir / "final.srt"

        gen_srt_main(
            slides_dir=str(slides_dir),
            audio_dir=str(audio_dir),
            pages_json_dir=str(pages_json_dir),
            out_srt=str(out_srt),
            overlap=video_fade,     # 如果你的视频/音频没做 acrossfade，把这里改成 0
            max_chars=22,           # 每行字数上限（中文）
        )
        print(f"[7] subtitles -> {out_srt}")

    print(f"Project root: {proj.root}")



def main() -> None:
    OPENAI_API_KEY = ""
    PDF_DIR = Path(r"C:\Users\x6162\OneDrive\Desktop\ToBeRead")
    OUT_DIR = Path(r"C:\Users\x6162\OneDrive\Desktop\VidMaterials")

    # 全局默认（每个 paper 可覆盖）
    default_model = "gpt-5-mini"
    default_temp = None

    jobs = [
        {
            "pdf": "Actions-and-signals_2025_Journal-of-Economic-Theory.pdf",
            "pages": "1-24",
            "steps": "1-6",
            "model": "gpt-5",
        },
        {
            "pdf": "Auctions-with-tokens--Monetary-policy-as-a-mechanis_2025_Journal-of-Economic.pdf",
            "pages": "1-13",
            "steps": "1-6",
            "model": "gpt-5",
        },
        {
            "pdf": "Bad-reputation-due-to-incompetent-expert_2025_Journal-of-Economic-Theory.pdf",
            "pages": "1-31",
            "steps": "1-6",
            "model": "gpt-5",
        },
        {
            "pdf": "Credible-sets_2025_Journal-of-Economic-Theory.pdf",
            "pages": "1-15",
            "steps": "1-6",
            "model": "gpt-5",
        },


        {
            "pdf": "Credit-conditions--inflation--and-unemploymen_2025_Journal-of-Economic-Theor.pdf",
            "pages": "1-22",
            "steps": "1-6",
            "model": "gpt-5",
        },

    ]

    for j in jobs:
        pdf_path = (PDF_DIR / j["pdf"]).expanduser().resolve()

        run(
            pdf=pdf_path,
            out=OUT_DIR,
            pages=j.get("pages", "0"),
            steps=j.get("steps", "0"),
            make_pptx=j.get("make_pptx", True),
            pptx_with_notes=j.get("pptx_with_notes", False),

            openai_api_key=OPENAI_API_KEY,
            openai_model=j.get("model", default_model),
            openai_temperature=j.get("temperature", default_temp),

            # 允许每篇覆盖渲染/视频参数（可选）
            dpi=j.get("dpi", 300),
            gutter=j.get("gutter", 64),
            out_w=j.get("out_w", 1920),
            out_h=j.get("out_h", 1080),
            margin=j.get("margin", 40),
            crop_white=j.get("crop_white", True),

            video_fps=j.get("video_fps", 30),
            video_fade=j.get("video_fade", 0.25),
            video_crf=j.get("video_crf", 18),
            video_preset=j.get("video_preset", "veryfast"),
        )


if __name__ == "__main__":
    main()
