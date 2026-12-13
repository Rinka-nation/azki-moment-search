"""Whisper の試行の比較表（2026-11-19）。字幕（原文・AI修正）と Whisper の文字を、1 分ごとに並べる。

入力: data/whisper/out/{video_id}.{model}.json（Colab の結果）と data/azkims.sqlite。
出力: output/whisper_{video_id}.md（各行に、その時刻へのリンク）。
使い方: compare.py VIDEO_ID [区切りの秒=60]
"""

from contextlib import closing
import json
import sqlite3
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[2]


def bucket(rows, sec):
    out = {}
    for start_ms, text in rows:
        out.setdefault(start_ms // 1000 // sec, []).append(text)
    return out


if __name__ == "__main__":
    vid = sys.argv[1]
    sec = int(sys.argv[2]) if len(sys.argv) > 2 else 60
    with closing(sqlite3.connect(f"file:{ROOT / 'data/azkims.sqlite'}?mode=ro", uri=True)) as con:
        title = con.execute("SELECT title FROM streams WHERE video_id = ?", (vid,)).fetchone()[0]
        utt = con.execute(
            "SELECT start_ms, text_raw, COALESCE(text_ai, text) FROM utterances WHERE video_id = ? ORDER BY start_ms",
            (vid,),
        ).fetchall()
    cols = {
        "字幕（原文）": bucket([(m, r) for m, r, _ in utt], sec),
        "字幕（辞書・AI修正の後）": bucket([(m, s) for m, _, s in utt], sec),
    }
    meta = []
    out_dir = ROOT / "data" / "whisper" / "out"
    whisper_files = sorted(
        {p for pattern in (f"{vid}.json", f"{vid}.*.json") for p in out_dir.glob(pattern)}
    )
    for path in whisper_files:
        d = json.loads(path.read_text(encoding="utf-8"))
        cols[f"Whisper {d['model']}"] = bucket(
            [(s["start_ms"], s["text"]) for s in d["segments"]], sec
        )
        chars = sum(len(s["text"]) for s in d["segments"])
        meta.append(
            f"- Whisper {d['model']}: {d['sec']} 秒で {round(d['audio_sec'] / 60)} 分の音声"
            f"（実時間の {d['audio_sec'] / max(d['sec'], 1):.0f} 倍）、区切り {len(d['segments'])}、{chars} 文字"
        )
    raw_chars = sum(len(r) for _, r, _ in utt)
    lines = [
        f"# Whisper の試行: {title}",
        "",
        f"- 字幕: 発言 {len(utt)}、{raw_chars} 文字",
        *meta,
        "",
        f"{sec} 秒ごとに並べています。時刻はその区間の始まりへのリンクです。",
        "",
    ]
    last = max(max(c) for c in cols.values() if c)
    for b in range(last + 1):
        if not any(b in c for c in cols.values()):
            continue
        t = b * sec
        lines.append(f"## [{t // 60}:{t % 60:02d}](https://www.youtube.com/watch?v={vid}&t={t}s)")
        lines.append("")
        for name, c in cols.items():
            lines.append(f"- **{name}**: {' '.join(c.get(b, [])) or '（なし）'}")
        lines.append("")
    out = ROOT / "output" / f"whisper_{vid}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines), encoding="utf-8")
    print(out)
