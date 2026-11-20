"""Colab の結果（マイドライブ/azkims_whisper/out/*.json）を data/whisper/out に移す。

in に音声が残っていれば知らせる（Colab がまだ終わっていないか、途中で止まった）。
使い方: pull.py
"""

import shutil
import sys

from drive import ROOT, work_dir

sys.stdout.reconfigure(encoding="utf-8")

if __name__ == "__main__":
    d = work_dir()
    dest = ROOT / "data" / "whisper" / "out"
    dest.mkdir(parents=True, exist_ok=True)
    for f in sorted((d / "out").glob("*.json")):
        shutil.move(f, dest / f.name)
        print("移しました:", f.name)
    left = sorted(p.name for p in (d / "in").iterdir())
    print("in に残っている音声:", left or "なし")
