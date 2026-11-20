"""Whisper で文字にした配信（自動字幕が無い配信）の発言（2026-11-19）。

自動字幕が無い配信（caption_status = no_captions）に data/whisper/out/{video_id}.json があれば、
build はそれを字幕と同じ扱いで入れる（印は付けない。2026-11-19 霧島リンカさんの判断）。
その配信の caption_status は whisper にする（検索の対象は ok と whisper。SEARCHABLE）。

JSON は tools/whisper の Colab の処理（run.py）が書く: {"video_id", "segments": [{"start_ms", "end_ms", "text"}]}。

時刻の直し: run.py は話している所だけをつないで Whisper に渡し、時刻を元に戻している。
無音の後の区切りは、始まりが直前の話している所の終わりに寄ってしまう（無音テストで 74.5 秒 → 本当は 105 秒ごろ）。
終わりの時刻は正しいので、長すぎる区切りの始まりを「終わり − 文字数から見積もった長さ」まで遅らせる。
見積もりは遅い話し方に合わせて長めに取る（早めから再生される方がよい。発言の途中から始まるのは避ける）。
"""

import json
from pathlib import Path

from azkims.captions import JOIN_GAP_MS, MIN_UTTERANCE_CHARS, Utterance

STATUS = "whisper"
SEARCHABLE = "caption_status IN ('ok', 'whisper')"
MS_PER_CHAR = 250  # 日本語の話す速さはおよそ 1 秒に 6〜8 文字。遅めに見積もる
LEAD_MS = 1000


def path_for(data_dir: Path, video_id: str) -> Path:
    return data_dir / "whisper" / "out" / f"{video_id}.json"


def fix_start(start_ms: int, end_ms: int, text: str) -> int:
    """長すぎる区切りの始まりを、文字数から見積もった長さまで遅らせる。短い区切りはそのまま。"""
    return max(start_ms, end_ms - (LEAD_MS + MS_PER_CHAR * len(text)))


def load(path: Path, max_chars: int = 60) -> list[Utterance]:
    segs = json.loads(path.read_text(encoding="utf-8"))["segments"]
    utts = [
        Utterance(fix_start(s["start_ms"], s["end_ms"], t), s["end_ms"], t)
        for s in sorted(segs, key=lambda s: s["start_ms"])
        if (t := s["text"].strip())
    ]
    # 短い区切り（「はい」「まだ」）だけを直前につなぐ。Whisper の区切りは句読点が少なく、
    # 字幕と同じつなぎ方（文末記号が無ければつなぐ）では 1 発言が平均 56 文字・15 秒になった（字幕は 26 文字・5 秒）。
    # 検索で飛ぶ先が言った所から遠くならないよう、文の長さを字幕に近づける
    out: list[Utterance] = []
    for u in utts:
        prev = out[-1] if out else None
        if (
            prev is not None
            and u.start_ms - prev.end_ms <= JOIN_GAP_MS
            and len(prev.text) + len(u.text) <= max_chars
            and (len(u.text) < MIN_UTTERANCE_CHARS or len(prev.text) < MIN_UTTERANCE_CHARS)
        ):
            out[-1] = Utterance(prev.start_ms, u.end_ms, prev.text + u.text)
        else:
            out.append(u)
    return [u for u in out if len(u.text) >= 2]
