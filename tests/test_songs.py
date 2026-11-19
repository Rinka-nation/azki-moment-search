"""歌の部分を検索から外す（songs。2026-11-19）。"""

import json

import pytest

from azkims import db, songs, youtube
from azkims.config import PROJECT_ROOT, Config
from azkims.pipeline import build


def _song(vid, start, title, end=0):
    return {"video_id": vid, "start": str(start), "end": str(end), "title": title}


# ほかの配信（歌枠）での間隔: 曲A は 200, 240, 300 秒 → 中央値 240
OTHER = [
    _song("w1", 100, "曲A"),
    _song("w1", 300, "曲B"),
    _song("w2", 50, "曲A"),
    _song("w2", 290, "曲B"),
    _song("w3", 10, "曲A"),
    _song("w3", 310, "曲B"),
    _song("mv", 0, "曲A"),  # start=0 は曲だけの動画。間隔に数えない
    _song("mv2", 0, "曲B"),
]


def test_lengths_and_ranges_cover_song_with_padding():
    """UT-141: 長さは間隔の中央値。開始の 10 秒前から、長さ + 30 秒か次の曲の開始の早い方まで"""
    assert songs.song_lengths(OTHER)["曲A"] == 240
    # 1000→1050 は 60 秒未満、1050→2500 は 900 秒を超えるので、どちらも間隔に数えない
    ours = [_song("v1", 1000, "曲A"), _song("v1", 1050, "曲B"), _song("v1", 2500, "曲A")]
    r = songs.from_songdb(OTHER + ours, {"v1"})
    assert list(r) == ["v1"]
    assert r["v1"][0] == (990_000, 1_050_000)  # 次の曲の開始で止める
    # 曲B は間隔が無いので DEFAULT_LEN_S
    assert r["v1"][1] == (1_040_000, 1_470_000)
    assert r["v1"][2] == (2_490_000, (2500 + 240 + 30) * 1000)  # 最後の曲は長さ + 30 秒


def test_end_in_songdb_is_used():
    """UT-142: 終わりが載っていればそれ（+ 30 秒）を使う"""
    r = songs.from_songdb([_song("v1", 100, "曲A", end=330)])
    assert r["v1"] == [(90_000, 360_000)]


def test_manual_ranges(tmp_path):
    """UT-143: 手で書く区間は 秒 / 分:秒 / 時:分:秒。# から後は無視。終わりが前ならエラー"""
    p = tmp_path / songs.MANUAL
    p.write_text("# メモ\nv1\t4:15\t7:40\t曲 # 要確認\nv1\t1:00:00\t3700\n\n", encoding="utf-8")
    assert songs.from_manual(p) == {"v1": [(255_000, 460_000), (3_600_000, 3_700_000)]}
    p.write_text("v1\t7:40\t4:15\n", encoding="utf-8")
    with pytest.raises(ValueError):
        songs.from_manual(p)


def test_overlap_is_generous():
    """UT-144: 区間に少しでもかかる発言は外す（歌を残すより前後の話を外す方を選ぶ）"""
    r = [(10_000, 20_000)]
    assert songs.overlaps(r, 9_000, 10_500)
    assert songs.overlaps(r, 19_999, 25_000)
    assert songs.overlaps(r, 12_000, 12_000)  # 長さ 0 の発言
    assert not songs.overlaps(r, 5_000, 10_000)
    assert not songs.overlaps(r, 20_000, 21_000)


def test_build_drops_song_utterances(tmp_path):
    """UT-145: build は歌の区間の発言を入れず、前後の話は残す"""
    cfg = Config(
        channel_url="",
        data_dir=tmp_path,
        output_dir=tmp_path,
        dictionary_dir=PROJECT_ROOT / "config" / "dictionary",
    )
    conn = db.connect(cfg.db_path)
    conn.execute(
        "INSERT INTO streams (video_id, title, upload_date, caption_status) "
        "VALUES ('v1', 'AZラジ', '2019-01-01', 'ok')"
    )
    conn.commit()
    path = youtube.caption_path(cfg.captions_dir, "v1", cfg.caption_lang)
    path.parent.mkdir(parents=True, exist_ok=True)
    events = [
        {"tStartMs": 0, "dDurationMs": 999999, "id": 1},
        {"tStartMs": 60_000, "segs": [{"utf8": "ここで一曲お届けします"}]},
        {"tStartMs": 200_000, "segs": [{"utf8": "歌詞のような文がここに"}]},
        {"tStartMs": 500_000, "segs": [{"utf8": "聞いてくれてありがとう"}]},
    ]
    path.write_text(json.dumps({"events": events}, ensure_ascii=False), encoding="utf-8")
    (tmp_path / "songs").mkdir()
    (tmp_path / "songs" / songs.MANUAL).write_text("v1\t2:00\t5:00\t曲\n", encoding="utf-8")
    logs: list[str] = []
    build(conn, cfg, logs.append)
    starts = [r[0] for r in conn.execute("SELECT start_ms FROM utterances ORDER BY start_ms")]
    assert starts == [60_000, 500_000]
    assert any("歌の区間: 1 配信の 1 区間で、1 発言を外しました" in m for m in logs)
    conn.close()
