"""非公開の除外区間・検索抑止語・緊急キルスイッチ（公開リポジトリに実データを置かない仕組み）。

このモジュールは仕組みだけを提供し、実際の対象リストは git 管理外の data/ または環境変数から読む。

1. data/muted_ranges.tsv（build 時に適用、git 管理外）:
   - 配信丸ごと除外: `video_id` のみ、または `video_id<TAB>*`（`all` でも可）
   - 区間除外:       `video_id<TAB>開始<TAB>終わり[<TAB>メモ]`（時刻は 秒 / 分:秒 / 時:分:秒）
   - `#` 以降はコメント、空行は無視。

2. 検索抑止語（サイレントに 0 件を返す。エラーにはしない）:
   - 環境変数 `BLOCKED_QUERIES`（改行・カンマ・読点区切り）
   - ローカルファイル `data/blocked_queries.txt`（1 行 1 語、`#` 以降はコメント）
   - 表記（NFKC 正規化・小文字化）と読み（fold_reading）で判定。2 文字以下は語境界の完全一致、
     3 文字以上は部分一致とし、通常の会話語での過剰な誤爆を避ける。

3. 緊急キルスイッチ（DB の再 build を待たず環境変数だけで即座に効かせる）:
   - `MAINTENANCE_MODE`: `1` / `true` / `yes` / `on` で API を 503 メンテナンス応答に切り替える
   - `MAINTENANCE_MESSAGE`: メンテナンス時の応答文言（省略時は既定文言）
   - `HIDDEN_VIDEO_IDS`: カンマ・空白・改行区切りの video_id を検索結果・前後発言・件数から即座に隠す
"""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from azkims import songs
from azkims.reading import ReadingConverter
from azkims.search import SearchTerm
from azkims.textnorm import normalize_text

MUTED_RANGES_FILE = "muted_ranges.tsv"
BLOCKED_QUERIES_FILE = "blocked_queries.txt"
DEFAULT_MAINTENANCE_MESSAGE = "現在メンテナンス中です。しばらく時間をおいてから再度お試しください"

_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_TRUTHY = frozenset({"1", "true", "yes", "on"})
_ENV_SPLIT_RE = re.compile(r"[\r\n,、]+")
_ID_SPLIT_RE = re.compile(r"[\s,]+")
_COMMENT_RE = re.compile(r"(?:^|\s)#.*$")


@dataclass(frozen=True)
class MuteRules:
    """data/muted_ranges.tsv から読み込んだ配信除外・区間除外。"""

    videos: frozenset[str] = frozenset()
    ranges: dict[str, list[tuple[int, int]]] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.ranges is None:
            object.__setattr__(self, "ranges", {})


def muted_ranges_path(data_dir: Path) -> Path:
    return data_dir / MUTED_RANGES_FILE


def blocked_queries_path(data_dir: Path) -> Path:
    return data_dir / BLOCKED_QUERIES_FILE


def load_mute_rules(data_dir: Path) -> MuteRules:
    """data/muted_ranges.tsv を読む。ファイルが無ければ空。"""
    path = muted_ranges_path(data_dir)
    if not path.exists():
        return MuteRules()
    videos: set[str] = set()
    ranges: dict[str, list[tuple[int, int]]] = {}
    for lineno, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        cols = [c.strip() for c in line.split("\t")]
        vid = cols[0]
        if not _VIDEO_ID_RE.fullmatch(vid):
            raise ValueError(f"{path.name} の {lineno} 行目: video_id が不正です: {vid!r}")
        if len(cols) == 1 or (len(cols) >= 2 and cols[1].lower() in ("*", "all", "")):
            videos.add(vid)
            continue
        if len(cols) < 3 or not cols[2]:
            raise ValueError(
                f"{path.name} の {lineno} 行目: video_id・開始・終わり をタブで区切るか、"
                "配信全体なら video_id だけを書いてください"
            )
        start, end = songs.parse_time(cols[1]), songs.parse_time(cols[2])
        if end <= start:
            raise ValueError(f"{path.name} の {lineno} 行目: 終わりが開始より前です")
        ranges.setdefault(vid, []).append((start * 1000, end * 1000))
    return MuteRules(
        videos=frozenset(videos),
        ranges={vid: sorted(rs) for vid, rs in ranges.items()},
    )


def load_hidden_video_ids(env_value: str | None = None) -> frozenset[str]:
    """環境変数 HIDDEN_VIDEO_IDS から即座に隠す動画 ID の集合を読む。不正な ID は警告を出して無視する。"""
    raw = os.environ.get("HIDDEN_VIDEO_IDS", "") if env_value is None else env_value
    valid: set[str] = set()
    for part in _ID_SPLIT_RE.split(raw):
        vid = part.strip()
        if not vid:
            continue
        if _VIDEO_ID_RE.fullmatch(vid):
            valid.add(vid)
        else:
            print(
                f"azkims: ignoring invalid HIDDEN_VIDEO_IDS entry: {vid[:32]!r}",
                file=sys.stderr,
                flush=True,
            )
    return frozenset(valid)


def maintenance_message(
    mode_value: str | None = None, message_value: str | None = None
) -> str | None:
    """MAINTENANCE_MODE が有効なら表示文言を返す。無効なら None。"""
    mode = os.environ.get("MAINTENANCE_MODE", "") if mode_value is None else mode_value
    if mode.strip().lower() not in _TRUTHY:
        return None
    msg = os.environ.get("MAINTENANCE_MESSAGE", "") if message_value is None else message_value
    return msg.strip() or DEFAULT_MAINTENANCE_MESSAGE


def parse_blocked_words_text(text: str, *, allow_commas: bool = False) -> list[str]:
    """テキストから抑止語のリストを読む（行頭・空白後の # コメントと空行を除く）。"""
    words: list[str] = []
    for raw_line in text.splitlines():
        line = _COMMENT_RE.sub("", raw_line).strip()
        if not line:
            continue
        parts = _ENV_SPLIT_RE.split(line) if allow_commas else [line]
        for part in parts:
            cleaned = normalize_text(part).strip()
            if cleaned:
                words.append(cleaned)
    return list(dict.fromkeys(words))


def load_blocked_words(
    data_dir: Path | None = None,
    *,
    env_value: str | None = None,
    include_file: bool = True,
) -> list[str]:
    """環境変数 BLOCKED_QUERIES と（任意で）data/blocked_queries.txt から抑止語を読む。"""
    words: list[str] = []
    raw_env = os.environ.get("BLOCKED_QUERIES", "") if env_value is None else env_value
    if raw_env:
        words.extend(parse_blocked_words_text(raw_env, allow_commas=True))
    if include_file and data_dir is not None:
        path = blocked_queries_path(data_dir)
        if path.exists():
            words.extend(parse_blocked_words_text(path.read_text(encoding="utf-8")))
    return list(dict.fromkeys(words))


@dataclass(frozen=True)
class BlockedEntry:
    surface: str  # normalize_text + lower（空白はそのまま）
    compact: str  # 空白除去版
    reading: str  # fold_reading 済み（空文字のこともある）


class QueryBlocklist:
    """検索クエリに抑止語が含まれるかを判定する（表記＋読み）。"""

    def __init__(self, entries: tuple[BlockedEntry, ...] = ()):
        self.entries = entries

    def __bool__(self) -> bool:
        return bool(self.entries)

    @classmethod
    def build(cls, words: list[str], converter: ReadingConverter) -> QueryBlocklist:
        entries: list[BlockedEntry] = []
        seen: set[tuple[str, str]] = set()
        for raw in words:
            norm = normalize_text(raw).strip()
            if not norm:
                continue
            surface = norm.lower()
            compact = "".join(surface.split())
            if not compact:
                continue
            reading = converter.reading(norm)
            key = (compact, reading)
            if key in seen:
                continue
            seen.add(key)
            entries.append(BlockedEntry(surface=surface, compact=compact, reading=reading))
        return cls(tuple(entries))

    def matches(self, query: str, terms: list[SearchTerm]) -> bool:
        """クエリに抑止語が含まれるなら True。"""
        if not self.entries:
            return False
        q_norm = normalize_text(query).strip().lower()
        q_compact = "".join(q_norm.split())
        term_surfaces = {t.surface.lower() for t in terms}
        term_readings = [t.reading for t in terms if t.reading]
        joined_reading = "".join(term_readings)
        for entry in self.entries:
            if len(entry.compact) >= 3:
                if entry.surface in q_norm or entry.compact in q_compact:
                    return True
            else:
                if entry.compact == q_compact or entry.surface in term_surfaces:
                    return True
            if entry.reading:
                if len(entry.reading) >= 3:
                    if entry.reading in joined_reading or any(
                        entry.reading in r for r in term_readings
                    ):
                        return True
                else:
                    if entry.reading == joined_reading or entry.reading in term_readings:
                        return True
        return False
