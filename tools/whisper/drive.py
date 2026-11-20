"""Google ドライブ（パソコン版）の作業フォルダ。Colab のノートブックと同じアカウントのマイドライブを使う。

マイドライブ/azkims_whisper/in   … 音声（Colab が文字にしたら消す）
マイドライブ/azkims_whisper/out  … 結果の JSON（pull で data/whisper/out に移す）
場所は AZKIMS_DRIVE_DIR（マイドライブのフォルダ）で指定できる。無ければドライブ文字から探す。
"""

import os
import string
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def my_drive() -> Path:
    env = os.environ.get("AZKIMS_DRIVE_DIR")
    if env:
        return Path(env)
    for letter in string.ascii_uppercase:
        for name in ("マイドライブ", "My Drive"):
            p = Path(f"{letter}:/{name}")
            if p.is_dir():
                return p
    raise SystemExit(
        "Google ドライブ（パソコン版）のマイドライブが見つかりません。AZKIMS_DRIVE_DIR で指定してください"
    )


def work_dir() -> Path:
    d = my_drive() / "azkims_whisper"
    for sub in ("in", "out"):
        (d / sub).mkdir(parents=True, exist_ok=True)
    return d
