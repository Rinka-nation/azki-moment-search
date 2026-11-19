"""歌の DB に無い配信で「ここが歌かも」という候補を出す（2026-11-19）。確かめて data/songs/manual.tsv に書くための下書き。

手がかりは 2 つ（どちらも字幕だけ。音声は使わない）:
- 字幕の [音楽] の印の連なり（間 25 秒以内、4 個以上、60 秒以上）。ゲームの BGM でも出るので、それだけでは決めない。
- 曲の前後の決まった言い方（聞いてください・お届けします・お届けしました など）。
既に区間のある配信（歌の DB・manual.tsv）は出さない。
出力: output/song_candidates.md（時刻は YouTube のその位置へのリンク）。
使い方: candidates.py [タイトルの正規表現=アズラジ|耐久|試聴会|生放送]
"""

import json
import re
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
from azkims import songs

PHRASES = re.compile(
    r"聞いてください|聴いてください|お届けしたい|お届けします|お届けしました|歌いたいと思います|一曲|1曲"
)
GAP_S, MIN_MARKS, MIN_SPAN_S = 25, 4, 60


def music_spans(path: Path) -> list[tuple[int, int]]:
    events = json.loads(path.read_text(encoding="utf-8")).get("events", [])
    marks = sorted(
        e["tStartMs"] // 1000
        for e in events
        if any("[音楽]" in s.get("utf8", "") for s in e.get("segs") or [])
    )
    spans, cur = [], []
    for t in marks:
        if cur and t - cur[-1] > GAP_S:
            spans.append(cur)
            cur = []
        cur.append(t)
    spans.append(cur)
    return [(c[0], c[-1]) for c in spans if len(c) >= MIN_MARKS and c[-1] - c[0] >= MIN_SPAN_S]


def link(vid: str, sec: int) -> str:
    return f"[{fmt(sec)}](https://www.youtube.com/watch?v={vid}&t={sec}s)"


def fmt(sec: int) -> str:
    return (
        f"{sec // 3600}:{sec // 60 % 60:02d}:{sec % 60:02d}"
        if sec >= 3600
        else f"{sec // 60}:{sec % 60:02d}"
    )


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    pattern = re.compile(sys.argv[1] if len(sys.argv) > 1 else "アズラジ|耐久|試聴会|生放送")
    con = sqlite3.connect(f"file:{ROOT / 'data/azkims.sqlite'}?mode=ro", uri=True)
    streams = con.execute(
        "SELECT video_id, title, upload_date FROM streams "
        "WHERE caption_status = 'ok' AND excluded_reason IS NULL ORDER BY upload_date"
    ).fetchall()
    done = songs.load(ROOT / "data" / "songs")
    lines = [
        "# 歌の候補（歌の DB に無い配信）",
        "",
        "確かめたら data/songs/manual.tsv に「video_id、開始、終わり、メモ」をタブ区切りで書く。迷ったら広めに。",
        "",
    ]
    n = 0
    for vid, title, date in streams:
        if not pattern.search(title) or vid in done:
            continue
        cap = ROOT / "data" / "captions" / f"{vid}.ja.json3"
        if not cap.exists():
            continue
        n += 1
        lines += [f"## {date} {title}", "", f"`{vid}`", ""]
        spans = music_spans(cap)
        lines.append(
            "- [音楽] の連なり: "
            + (", ".join(f"{link(vid, a)}–{fmt(b)}" for a, b in spans) or "なし")
        )
        hits = con.execute(
            "SELECT start_ms, text_raw FROM utterances WHERE video_id = ? ORDER BY start_ms", (vid,)
        ).fetchall()
        for ms, text in hits:
            if PHRASES.search(text):
                lines.append(f"- {link(vid, ms // 1000)} {text[:60]}")
        lines.append("")
    out = ROOT / "output" / "song_candidates.md"
    out.write_text("\n".join(lines), encoding="utf-8")
    print(out, n, "配信")
