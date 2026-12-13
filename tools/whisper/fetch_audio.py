"""Whisper の試行用に、1 本の音声を低い音質で取る（2026-11-19 霧島リンカさんの判断。AGENTS.md の YouTube の例外）。

Cookie なし・速度制限つき・1 本だけ。音声は data/whisper/audio/ に置き、文字にしたら消す。
--drive を付けると、取った音声をマイドライブ/azkims_whisper/in に移す（Colab のノートブックがそこから読む）。
使い方: fetch_audio.py VIDEO_ID [--drive]
"""

import shutil
import sys
from pathlib import Path

from yt_dlp import YoutubeDL

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "data" / "whisper" / "audio"

if __name__ == "__main__":
    vid = sys.argv[1]
    OUT.mkdir(parents=True, exist_ok=True)
    opts = {
        "format": "139/worstaudio",  # m4a 約 49kbps。Whisper は 16kHz に落として使う
        "outtmpl": str(OUT / "%(id)s.%(ext)s"),
        "ratelimit": 1_000_000,  # 1MB/s
        "js_runtimes": {"node": {}},
        "retries": 3,
        "noprogress": True,
    }
    with YoutubeDL(opts) as ydl:
        info = ydl.extract_info(f"https://www.youtube.com/watch?v={vid}", download=True)
        src = Path(ydl.prepare_filename(info))
    if not src.exists():
        found = sorted(OUT.glob(f"{vid}.*"))
        if not found:
            raise FileNotFoundError(f"取得した音声が見つかりません: {OUT / vid}.*")
        src = found[0]
    if "--drive" in sys.argv:
        from drive import work_dir

        shutil.move(src, work_dir() / "in" / src.name)
        print("マイドライブに移しました:", src.name)
