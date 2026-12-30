"""Tests for silent exclusions, emergency kill switches, query blocklist, removed-stream sync, and audit tool."""

from __future__ import annotations

import importlib.util
import io
import json
import sqlite3
from pathlib import Path

import pytest

from azkims import db, moderation, pipeline
from azkims.config import PROJECT_ROOT, Config
from azkims.dictionary import load_dictionary
from azkims.publish import content_fingerprint, stale_inputs
from azkims.reading import ReadingConverter
from azkims.server import SearchService, make_handler

TEST_DICT = """
[[term]]
canonical = "開拓者"
reading = "かいたくしゃ"

[[term]]
canonical = "AZKi"
reading = "あずき"
"""


def _write_json3(path: Path, entries: list[tuple[int, int, str]]) -> None:
    events = [
        {"tStartMs": start, "dDurationMs": end - start, "segs": [{"utf8": text}]}
        for start, end, text in entries
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"events": events}, ensure_ascii=False), encoding="utf-8")


def _get(handler_cls, path: str, extra_headers: dict[str, str] | None = None):
    sent: dict = {"status": None, "headers": {}, "body": b""}

    class Fake(handler_cls):
        def __init__(self):
            self.path = path
            self.headers = extra_headers or {}
            self.wfile = io.BytesIO()

        def send_response(self, code, message=None):
            sent["status"] = int(code)

        def send_header(self, k, v):
            sent["headers"][k] = v

        def end_headers(self):
            pass

    h = Fake()
    h.do_GET()
    sent["body"] = json.loads(h.wfile.getvalue().decode("utf-8"))
    return sent["status"], sent["headers"], sent["body"]


@pytest.fixture
def env(tmp_path: Path):
    dict_dir = tmp_path / "dict"
    dict_dir.mkdir()
    (dict_dir / "base.toml").write_text(TEST_DICT, encoding="utf-8")
    cfg = Config(
        channel_url="https://example.invalid/@test/streams",
        data_dir=tmp_path / "data",
        output_dir=tmp_path / "output",
        dictionary_dir=dict_dir,
        ts_author_ids={"author1"},
    )
    conn = db.connect(cfg.db_path)
    with db.transaction(conn):
        for i, vid in enumerate(("vid1", "vid2")):
            conn.execute(
                "INSERT INTO streams (video_id, title, list_order, upload_date, caption_status) "
                "VALUES (?, ?, ?, ?, 'ok')",
                (vid, f"配信{i + 1}", i, f"2026-10-0{i + 1}"),
            )
            conn.execute(
                "INSERT INTO comment_fetch (video_id, status, comment_count) VALUES (?, 'ok', 1)",
                (vid,),
            )
    _write_json3(
        cfg.captions_dir / "vid1.ja.json3",
        [
            (10_000, 14_000, "開拓者のみんなおはよう"),
            (65_000, 70_000, "開拓者のここは外したい区間"),
            (130_000, 134_000, "開拓者またね"),
        ],
    )
    _write_json3(
        cfg.captions_dir / "vid2.ja.json3",
        [(20_000, 24_000, "開拓者ありがとう")],
    )
    cfg.comments_dir.mkdir(parents=True, exist_ok=True)
    (cfg.comments_dir / "vid1.json").write_text(
        json.dumps(
            [{"author_id": "author1", "text": "0:10 開拓者あいさつ\n1:06 開拓者ミュート区間"}],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (cfg.comments_dir / "vid2.json").write_text(
        json.dumps([{"author_id": "author1", "text": "0:20 開拓者トーク"}], ensure_ascii=False),
        encoding="utf-8",
    )
    yield cfg, conn
    conn.close()


def test_muted_ranges_and_whole_video_exclusion(env):
    cfg, conn = env
    muted = moderation.muted_ranges_path(cfg.data_dir)
    muted.parent.mkdir(parents=True, exist_ok=True)
    muted.write_text(
        "# コメント\nvid1\t1:00\t1:30\t区間だけ外す\nvid2\t*\t配信ごと外す\n",
        encoding="utf-8",
    )
    pipeline.build(conn, cfg, lambda _m: None)

    v1_utts = [
        r["text_raw"]
        for r in conn.execute(
            "SELECT text_raw FROM utterances WHERE video_id = 'vid1' ORDER BY start_ms"
        )
    ]
    assert v1_utts == ["開拓者のみんなおはよう", "開拓者またね"]
    v1_ts = [
        r["text"]
        for r in conn.execute("SELECT text FROM ts_entries WHERE video_id = 'vid1' ORDER BY sec")
    ]
    assert v1_ts == ["開拓者あいさつ"]
    assert (
        conn.execute("SELECT COUNT(*) FROM utterances WHERE video_id = 'vid2'").fetchone()[0] == 0
    )
    assert (
        conn.execute("SELECT excluded_reason FROM streams WHERE video_id = 'vid2'").fetchone()[0]
        == "muted"
    )

    # 除外リストから vid2 を外して再 build すると復活する
    muted.write_text("vid1\t1:00\t1:30\n", encoding="utf-8")
    pipeline.build(conn, cfg, lambda _m: None)
    assert (
        conn.execute("SELECT COUNT(*) FROM utterances WHERE video_id = 'vid2'").fetchone()[0] == 1
    )
    assert (
        conn.execute("SELECT excluded_reason FROM streams WHERE video_id = 'vid2'").fetchone()[0]
        is None
    )


def test_muted_ranges_validation_and_publish_tracking(env, tmp_path):
    cfg, conn = env
    pipeline.build(conn, cfg, lambda _m: None)
    fp_before = content_fingerprint(cfg)
    muted = moderation.muted_ranges_path(cfg.data_dir)
    muted.write_text("vid1\t1:00\t1:20\n", encoding="utf-8")
    assert content_fingerprint(cfg) != fp_before

    # stale_inputs にも検知される
    root = tmp_path / "root"
    (root / "config").mkdir(parents=True)
    (root / "web" / "src").mkdir(parents=True)
    (root / "web" / "dist").mkdir(parents=True)
    import os
    import time

    old = time.time() - 100
    (root / "web" / "dist" / "index.html").write_text("x", encoding="utf-8")
    os.utime(cfg.dictionary_dir / "base.toml", (old, old))
    os.utime(cfg.captions_dir / "vid1.ja.json3", (old, old))
    os.utime(cfg.captions_dir / "vid2.ja.json3", (old, old))
    os.utime(cfg.comments_dir / "vid1.json", (old, old))
    os.utime(cfg.comments_dir / "vid2.json", (old, old))
    db.set_meta(conn, "built_at", "2026-01-01T00:00:00+00:00")
    conn.commit()
    assert "muted_ranges.tsv" in stale_inputs(cfg, root)

    # 終了 <= 開始 はエラー
    muted.write_text("vid1\t2:00\t1:00\n", encoding="utf-8")
    with pytest.raises(ValueError):
        moderation.load_mute_rules(cfg.data_dir)


def test_hidden_video_ids_hides_across_search_context_and_stats(env):
    cfg, conn = env
    pipeline.build(conn, cfg, lambda _m: None)

    svc = SearchService(cfg, hidden_video_ids=frozenset({"vid2"}), blocked_queries=[])
    res = svc.search({"q": "開拓者"})
    assert res["counts"]["match"] == 3
    assert res["counts"]["ts"] == 2
    assert {h["video_id"] for h in res["hits"]} == {"vid1"}

    ts_res = svc.search({"q": "開拓者", "tab": "ts"})
    assert {h["video_id"] for h in ts_res["hits"]} == {"vid1"}

    # context はサイレントに空を返す
    assert svc.context({"video_id": "vid2", "ms": "20000"}) == {
        "video_id": "vid2",
        "utterances": [],
    }
    assert len(svc.context({"video_id": "vid1", "ms": "10000"})["utterances"]) >= 1

    # stats の配信数も 1 本減る
    assert svc.stats()["streams"] == 1


def test_blocked_queries_returns_silent_zero_results(env):
    cfg, conn = env
    pipeline.build(conn, cfg, lambda _m: None)

    svc = SearchService(cfg, hidden_video_ids=frozenset(), blocked_queries=["開拓者", "あず"])
    calls = 0
    orig_connect = svc._connect

    def counted():
        nonlocal calls
        calls += 1
        return orig_connect()

    svc._connect = counted

    # 表記一致・スペース挟み（読み連結）・読み一致（ひらがな）はいずれも DB を読まずに 0 件
    for q in ("開拓者", "かいた くしゃ", "かいたくしゃ", "開拓者 おはよう"):
        res = svc.search({"q": q})
        assert res["hits"] == []
        assert res["counts"] == {"match": 0, "related": 0, "maybe": 0, "readout": 0, "ts": 0}
        assert res["has_more"] is False and res["cursor"] is None
    assert calls == 0

    # 2 文字の登録語「あず」は完全一致語だけ抑止し、3 文字語「あずき」や通常語は通す
    res_exact_short = svc.search({"q": "あず"})
    assert res_exact_short["hits"] == [] and calls == 0
    res_other = svc.search({"q": "おはよう"})
    assert calls == 1 and len(res_other["hits"]) == 1


def test_immutable_service_ignores_local_blocked_file(env, monkeypatch):
    cfg, conn = env
    pipeline.build(conn, cfg, lambda _m: None)
    monkeypatch.delenv("BLOCKED_QUERIES", raising=False)
    moderation.blocked_queries_path(cfg.data_dir).write_text("開拓者\n", encoding="utf-8")

    local_svc = SearchService(cfg, immutable=False)
    assert local_svc.search({"q": "開拓者"})["hits"] == []

    public_svc = SearchService(cfg, immutable=True)
    assert len(public_svc.search({"q": "開拓者"})["hits"]) > 0

    monkeypatch.setenv("BLOCKED_QUERIES", "開拓者")
    public_env_svc = SearchService(cfg, immutable=True)
    assert public_env_svc.search({"q": "開拓者"})["hits"] == []


def test_maintenance_mode_returns_503_no_store(env):
    cfg, conn = env
    pipeline.build(conn, cfg, lambda _m: None)
    svc = SearchService(cfg, hidden_video_ids=frozenset(), blocked_queries=[])
    handler = make_handler(svc, maintenance="点検中です")

    for path in (
        "/api/stats",
        "/api/members",
        "/api/search?q=test",
        "/api/context?video_id=vid1&ms=0",
    ):
        status, headers, body = _get(handler, path)
        assert status == 503
        assert headers["Cache-Control"] == "no-store"
        assert body["error"] == "点検中です"


def test_sync_marks_removed_streams_and_restores_on_reappear(env, monkeypatch):
    cfg, conn = env
    # 10 件以上の公開中配信を用意して安全装置の挙動も確認
    with db.transaction(conn):
        for i in range(3, 13):
            conn.execute(
                "INSERT INTO streams (video_id, title, list_order, upload_date, caption_status) "
                "VALUES (?, ?, ?, '2026-10-01', 'ok')",
                (f"vid{i}", f"配信{i}", i),
            )
    all_vids = [f"vid{i}" for i in range(1, 13)]

    def fake_listing(vids):
        return [
            {
                "video_id": v,
                "title": f"配信 {v}",
                "list_order": i,
                "availability": None,
                "live_status": "was_live",
            }
            for i, v in enumerate(vids)
        ]

    # 部分 sync (--limit 5) では未掲載を unavailable にしない
    monkeypatch.setattr(
        pipeline.youtube, "list_channel", lambda url, limit=None: fake_listing(all_vids[:5])
    )
    pipeline.sync(conn, cfg, limit=5, log=lambda _m: None)
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM streams WHERE excluded_reason = 'unavailable'"
        ).fetchone()[0]
        == 0
    )

    # 全件 sync で 1 件だけ消えた → 自動除外される
    monkeypatch.setattr(
        pipeline.youtube, "list_channel", lambda url, limit=None: fake_listing(all_vids[1:])
    )
    pipeline.sync(conn, cfg, limit=None, log=lambda _m: None)
    r1 = conn.execute(
        "SELECT availability, excluded_reason FROM streams WHERE video_id = 'vid1'"
    ).fetchone()
    assert r1["availability"] == "unavailable" and r1["excluded_reason"] == "unavailable"

    # 後日再公開された → 自動復帰する
    monkeypatch.setattr(
        pipeline.youtube, "list_channel", lambda url, limit=None: fake_listing(all_vids)
    )
    pipeline.sync(conn, cfg, limit=None, log=lambda _m: None)
    r1_back = conn.execute(
        "SELECT availability, excluded_reason FROM streams WHERE video_id = 'vid1'"
    ).fetchone()
    assert r1_back["availability"] is None and r1_back["excluded_reason"] is None

    # 一覧が極端に短い（異常取得）ときは安全装置が働いて除外しない
    logs: list[str] = []
    monkeypatch.setattr(
        pipeline.youtube, "list_channel", lambda url, limit=None: fake_listing(all_vids[:2])
    )
    pipeline.sync(conn, cfg, limit=None, log=logs.append)
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM streams WHERE excluded_reason = 'unavailable'"
        ).fetchone()[0]
        == 0
    )
    assert any("スキップ" in m for m in logs)


def test_fetch_marks_unavailable_video_without_tripping_error_limit(env, monkeypatch):
    cfg, conn = env
    with db.transaction(conn):
        conn.execute("UPDATE streams SET caption_status = NULL, upload_date = '2026-01-01'")

    def fake_fetch(vid, captions_dir, lang):
        raise RuntimeError("ERROR: [youtube] Private video. Sign in if you've been granted access")

    monkeypatch.setattr(pipeline.youtube, "fetch_video", fake_fetch)
    monkeypatch.setattr(pipeline, "_pause", lambda _cfg: None)
    pipeline.fetch(conn, cfg, lambda _m: None, limit=10)
    rows = conn.execute("SELECT availability, excluded_reason FROM streams").fetchall()
    assert all(
        r["availability"] == "unavailable" and r["excluded_reason"] == "unavailable" for r in rows
    )


def test_audit_captions_scans_surface_and_reading(env):
    cfg, conn = env
    pipeline.build(conn, cfg, lambda _m: None)

    import sys

    spec = importlib.util.spec_from_file_location(
        "audit_captions", PROJECT_ROOT / "tools" / "audit_captions.py"
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)

    converter = ReadingConverter(load_dictionary(cfg.dictionary_dir))
    conn.row_factory = sqlite3.Row
    res = mod.scan_db(conn, ["開拓者", "ありがとう"], converter)
    assert len(res["開拓者"]) == 4
    assert len(res["ありがとう"]) == 1
    md = mod.render_report(res)
    assert "開拓者" in md and "ありがとう" in md and "muted_ranges.tsv" in md


def test_backup_data_includes_moderation_files(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "backup_data", PROJECT_ROOT / "scripts" / "backup_data.py"
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)

    (tmp_path / "muted_ranges.tsv").write_text("vid1\t0:10\t0:20\n", encoding="utf-8")
    (tmp_path / "blocked_queries.txt").write_text("語句\n", encoding="utf-8")
    picked = {p.relative_to(tmp_path).as_posix() for p in mod.files(tmp_path)}
    assert {"muted_ranges.tsv", "blocked_queries.txt"} <= picked


def test_hidden_video_ids_warns_on_invalid_entries(capsys):
    ids = moderation.load_hidden_video_ids("valid_id-1, bad/id!, another123")
    assert ids == frozenset({"valid_id-1", "another123"})
    err = capsys.readouterr().err
    assert "bad/id!" in err


def test_blocked_words_preserves_embedded_hash():
    words = moderation.parse_blocked_words_text(
        "# 行頭コメント\nAZKi#1\nC# # インラインコメント\n通常語 # メモ\n"
    )
    assert words == ["AZKi#1", "C#", "通常語"]


def test_unpack_db_uses_unique_temp_file_and_cleans_up_on_error(tmp_path):
    from azkims.deploy import pack_db, unpack_db

    src = tmp_path / "src.sqlite"
    src.write_bytes(b"hello sqlite payload" * 100)
    parts_dir = tmp_path / "parts"
    pack_db(src, parts_dir)

    dst = tmp_path / "out" / "azkims.sqlite"
    unpack_db(parts_dir, dst)
    assert dst.read_bytes() == src.read_bytes()
    assert list(dst.parent.glob("*.partial")) == []

    # 壊れた gzip で失敗しても .partial の残骸を残さない
    bad_dir = tmp_path / "bad_parts"
    bad_dir.mkdir()
    (bad_dir / "azkims.sqlite.gz.000").write_bytes(b"not-a-gzip")
    bad_dst = tmp_path / "bad_out" / "azkims.sqlite"
    with pytest.raises(OSError):
        unpack_db(bad_dir, bad_dst)
    assert not bad_dst.exists()
    assert list(bad_dst.parent.glob("*.partial")) == []
