"""Whisper で文字にした配信を字幕と同じ扱いで入れる（whisper。2026-11-19）。"""

import json

from azkims import db, whisper
from azkims.config import PROJECT_ROOT, Config
from azkims.pipeline import build


def _write(path, segments):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"segments": segments}, ensure_ascii=False), encoding="utf-8")


def test_fix_start_moves_long_segments_only():
    """UT-147: 無音を含んで長すぎる区切りは、始まりを終わりから見積もった所まで遅らせる。短い区切りはそのまま"""
    # 無音テストの実例: 74.5 秒から 106.6 秒の「どうも聞いてくれてありがとう。」（本当は 105 秒ごろ）
    text = "どうも聞いてくれてありがとう。"
    assert whisper.fix_start(74_504, 106_652, text) == 106_652 - 1000 - 250 * len(text)
    assert whisper.fix_start(19_928, 22_308, "みなさんこんばんは、あずきです。") == 19_928


def test_load_joins_only_short_pieces(tmp_path):
    """UT-148: 短い区切りだけを直前につなぎ、長い文どうしはつながない"""
    p = tmp_path / "v.json"
    _write(
        p,
        [
            {"start_ms": 0, "end_ms": 1000, "text": "はい"},
            {"start_ms": 1200, "end_ms": 4000, "text": "今日は10万人記念配信です"},
            {"start_ms": 4500, "end_ms": 8000, "text": "三角帽子をかぶってみました"},
            {"start_ms": 8200, "end_ms": 8600, "text": " "},
        ],
    )
    utts = whisper.load(p)
    assert [(u.start_ms, u.text) for u in utts] == [
        (0, "はい今日は10万人記念配信です"),
        (4500, "三角帽子をかぶってみました"),
    ]


def test_build_uses_whisper_for_streams_without_captions(tmp_path):
    """UT-149: 字幕が無い配信は Whisper の結果があれば whisper として入れ、無くなれば no_captions に戻す"""
    cfg = Config(
        channel_url="",
        data_dir=tmp_path,
        output_dir=tmp_path,
        dictionary_dir=PROJECT_ROOT / "config" / "dictionary",
    )
    conn = db.connect(cfg.db_path)
    conn.executemany(
        "INSERT INTO streams (video_id, title, upload_date, caption_status) VALUES (?, ?, ?, ?)",
        [("w1", "雑談", "2020-03-20", "no_captions"), ("n1", "ASMR", "2020-03-21", "no_captions")],
    )
    conn.commit()
    path = whisper.path_for(tmp_path, "w1")
    _write(path, [{"start_ms": 5000, "end_ms": 8000, "text": "今日は10万人記念配信です"}])
    logs: list[str] = []
    build(conn, cfg, logs.append)
    status = dict(conn.execute("SELECT video_id, caption_status FROM streams"))
    assert status == {"w1": "whisper", "n1": "no_captions"}
    rows = conn.execute("SELECT video_id, start_ms, text_raw FROM utterances").fetchall()
    assert [tuple(r) for r in rows] == [("w1", 5000, "今日は10万人記念配信です")]
    assert any("Whisper で文字にした配信: 1 本" in m for m in logs)
    path.unlink()
    build(conn, cfg, logs.append)
    after = conn.execute("SELECT caption_status FROM streams WHERE video_id = 'w1'").fetchone()
    assert after[0] == "no_captions"
    assert conn.execute("SELECT COUNT(*) FROM utterances").fetchone()[0] == 0
    conn.close()
