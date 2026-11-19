"""AZKi Song Database の曲の一覧を 1 回だけ取り、data/songs/songdb.json に置く（2026-11-19）。

相手は個人のサイト（Vercel）。/api/songs は 1 回で全曲を返す（CDN のキャッシュつき、約 300KB）。
週 1 回の取得には入れず、歌の入った配信が増えたときなどに手で実行する。build はこの写しだけを読む。
使い方: .venv/Scripts/python tools/songs/fetch_songdb.py
"""

import json
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
URL = "https://azki-song-db.mitsugogo.tech/api/songs?hl=ja"

if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    req = urllib.request.Request(URL, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        songs = json.loads(r.read().decode("utf-8"))
    if not isinstance(songs, list) or not songs or "video_id" not in songs[0]:
        raise SystemExit("形が変わっています。写しは置き換えません")
    dest = ROOT / "data" / "songs" / "songdb.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(songs, ensure_ascii=False), encoding="utf-8")
    print(dest.relative_to(ROOT), len(songs), "曲")
