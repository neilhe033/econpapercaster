# econpapercaster/gen_audio_edge.py
from __future__ import annotations

import asyncio
import csv
from pathlib import Path

import edge_tts


async def _tts_one(text: str, out_path: Path, voice: str, rate: str, volume: str) -> None:
    comm = edge_tts.Communicate(text=text, voice=voice, rate=rate, volume=volume)
    await comm.save(str(out_path))


async def main_async(
    in_tsv: str,
    out_audio_dir: str,
    voice: str = "zh-CN-XiaoxiaoNeural",
    rate: str = "+0%",
    volume: str = "+0%",
    audio_ext: str = "mp3",
    concurrency: int = 3,
    resume: bool = True,
    overwrite: bool = False,
) -> None:
    in_path = Path(in_tsv)
    out_dir = Path(out_audio_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    sem = asyncio.Semaphore(concurrency)

    async def run_row(page: int, voiceover: str) -> None:
        out_path = out_dir / f"{page:04d}.{audio_ext}"
        if resume and out_path.exists() and (not overwrite):
            return
        async with sem:
            await _tts_one(voiceover, out_path, voice=voice, rate=rate, volume=volume)
            print(f"[5] audio p{page} -> {out_path}")

    tasks: list[asyncio.Task] = []
    with in_path.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f, delimiter="\t")
        for row in reader:
            page = int(row["page"])
            skip = int(row.get("skip") or "0")
            voiceover = (row.get("voiceover") or "").strip()
            if skip == 1 or not voiceover:
                continue
            tasks.append(asyncio.create_task(run_row(page, voiceover)))

    await asyncio.gather(*tasks)


def main(
    in_tsv: str,
    out_audio_dir: str,
    voice: str = "zh-CN-XiaoxiaoNeural",
    rate: str = "+0%",
    volume: str = "+0%",
    audio_ext: str = "mp3",
    concurrency: int = 3,
    resume: bool = True,
    overwrite: bool = False,
) -> None:
    asyncio.run(
        main_async(
            in_tsv=in_tsv,
            out_audio_dir=out_audio_dir,
            voice=voice,
            rate=rate,
            volume=volume,
            audio_ext=audio_ext,
            concurrency=concurrency,
            resume=resume,
            overwrite=overwrite,
        )
    )
