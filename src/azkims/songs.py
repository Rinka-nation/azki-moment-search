"""歌の部分を検索から外す（2026-11-19 霧島リンカさん）。

歌詞は他の人の著作物なので、歌っている・流している区間の発言は公開用 DB にも検索にも入れない。
配信ごとは外さない（歌の前後の話は残す）。字幕の原本（json3）は書き換えない。build のたびに外す。

区間は次の 2 つを合わせたもの。迷ったら歌を残すより、前後の話を少し外す方を選ぶ（霧島リンカさんの判断）。
1. data/songs/songdb.json: AZKi Song Database（https://azki-song-db.mitsugogo.tech/ の /api/songs）の写し。
   取得は tools/songs/fetch_songdb.py で、必要なときに 1 回だけ（相手は Vercel。回数を増やさない）。
   開始は載っているが、この DB の配信の分には終わりが無い。終わりは次のように見積もる:
     長さ = その曲の、ほかの配信での「次の曲までの間隔」（60〜900 秒）の中央値 + END_PAD_S
     終わり = min(開始 + 長さ, 同じ配信の次の曲の開始)
   中央値は曲の間の話も含むので、たいてい曲より長い（終わりが載っている 51 曲で 48 曲が中央値以下の長さ。
   残りの 3 曲のうち 2 曲は 1〜3 秒の差で、END_PAD_S で覆える。2026-11-19）。
   間隔の無い曲は DEFAULT_LEN_S。終わりが載っていればそれを使う。
2. data/songs/manual.tsv: 歌の DB に無い配信（AZラジなど）の区間を人が書く。1 行 1 区間:
     video_id<TAB>開始<TAB>終わり<TAB>メモ   （時刻は 秒 か 分:秒 か 時:分:秒。# から後は無視）
"""

from __future__ import annotations

import json
import statistics
from collections import defaultdict
from itertools import pairwise
from pathlib import Path

SONGDB = "songdb.json"
MANUAL = "manual.tsv"
START_PAD_S = 10  # 歌の DB の開始より少し前から外す（前奏・開始の時刻の誤差）
END_PAD_S = 30
DEFAULT_LEN_S = 420  # 間隔が分からない曲（終わりが載っている曲は最長 6 分ほど）
GAP_MIN_S, GAP_MAX_S = 60, 900

Ranges = dict[str, list[tuple[int, int]]]  # video_id → [(開始 ms, 終わり ms)]


def parse_time(s: str) -> int:
    """'95' / '1:35' / '1:01:35' → 秒。"""
    sec = 0
    for part in s.strip().split(":"):
        sec = sec * 60 + int(part)
    return sec


def song_lengths(songs: list[dict]) -> dict[str, int]:
    """曲名 → 見積もった長さ（秒）。ほかの配信での次の曲までの間隔の中央値。"""
    gaps: dict[str, list[int]] = defaultdict(list)
    for entries in _by_video(songs).values():
        for a, b in pairwise(entries):
            gap = int(b["start"]) - int(a["start"])
            # start=0 は MV など曲だけの動画（間隔にならない）
            if int(a["start"]) > 0 and GAP_MIN_S <= gap <= GAP_MAX_S:
                gaps[a["title"]].append(gap)
    return {t: int(statistics.median(g)) for t, g in gaps.items()}


def from_songdb(songs: list[dict], video_ids: set[str] | None = None) -> Ranges:
    lengths = song_lengths(songs)
    out: Ranges = {}
    for vid, entries in _by_video(songs).items():
        if video_ids is not None and vid not in video_ids:
            continue
        ranges = []
        for i, s in enumerate(entries):
            start = int(s["start"])
            end = int(s.get("end") or 0)
            if end <= start:
                end = start + lengths.get(s["title"], DEFAULT_LEN_S - END_PAD_S)
                if i + 1 < len(entries):
                    end = min(end + END_PAD_S, int(entries[i + 1]["start"]))
                else:
                    end += END_PAD_S
            else:
                end += END_PAD_S
            ranges.append((max(0, start - START_PAD_S) * 1000, end * 1000))
        out[vid] = ranges
    return out


def from_manual(path: Path) -> Ranges:
    out: Ranges = defaultdict(list)
    if not path.exists():
        return {}
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        cols = line.split("\t")
        if len(cols) < 3:
            raise ValueError(
                f"{path.name} の {n} 行目: video_id・開始・終わり をタブで区切ってください"
            )
        start, end = parse_time(cols[1]), parse_time(cols[2])
        if end <= start:
            raise ValueError(f"{path.name} の {n} 行目: 終わりが開始より前です")
        out[cols[0].strip()].append((start * 1000, end * 1000))
    return dict(out)


def load(songs_dir: Path, video_ids: set[str] | None = None) -> Ranges:
    """歌の区間（歌の DB + 手で書いたもの）。ファイルが無ければ空。"""
    out: Ranges = defaultdict(list)
    db_path = songs_dir / SONGDB
    if db_path.exists():
        songs = json.loads(db_path.read_text(encoding="utf-8"))
        for vid, r in from_songdb(songs, video_ids).items():
            out[vid] += r
    for vid, r in from_manual(songs_dir / MANUAL).items():
        out[vid] += r
    return {vid: sorted(r) for vid, r in out.items()}


def overlaps(ranges: list[tuple[int, int]], start_ms: int, end_ms: int) -> bool:
    """発言が少しでも歌の区間にかかるか（かかれば外す）。"""
    end_ms = max(end_ms, start_ms + 1)
    return any(start_ms < b and end_ms > a for a, b in ranges)


def _by_video(songs: list[dict]) -> dict[str, list[dict]]:
    by: dict[str, list[dict]] = defaultdict(list)
    for s in songs:
        if s.get("video_id"):
            by[s["video_id"]].append(s)
    return {v: sorted(e, key=lambda s: int(s["start"])) for v, e in by.items()}
