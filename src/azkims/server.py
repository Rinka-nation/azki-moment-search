"""Local search API for the Web UI (standard library only).

azkims serve は 127.0.0.1 でだけ待ち受ける。公開側は同じハンドラを Vercel の Python 関数
（vercel/api/index.py）が使い、DB は Turso を読む（DESIGN.md 10 章）。

    GET /api/search?q=...&tab=match|related|maybe|readout|ts&word=&title=&from=&to=&sort=new|old|relevance&cursor=&limit=&counts=0
    GET /api/context?video_id=...&ms=...      前後の発言
    GET /api/stats                             データの概要
    GET /api/members                           ホロメンの推しマークと検索に使う呼び名、期生の並び
    それ以外                                   web/dist の静的ファイル（ビルド済みの画面）

手元の serve だけ（公開側には無い。2026-11-12 霧島リンカさん。manualfix）:
    GET  /api/admin                            {"admin": true}。画面はこれで「✎ 直す」を出す
    POST /api/admin/fix  {"id": "u123", "text": "...", "note": ""}   字幕を手で直す
"""

from __future__ import annotations

import json
import mimetypes
import re
import sqlite3
import threading
import traceback
from contextlib import closing
from dataclasses import asdict
from datetime import date
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from azkims import db, manualfix, moderation, whisper
from azkims.config import PROJECT_ROOT, Config
from azkims.dictionary import load_dictionary
from azkims.reading import ReadingConverter
from azkims.related import load_related
from azkims.search import (
    COUNT_LIMIT,
    RAW_SQL,
    SORTS,
    TIER_LABELS,
    TIER_READOUT,
    QueryError,
    count_related_sql,
    count_related_ts_sql,
    count_tiers_sql,
    count_timestamps_sql,
    parse_query,
    read_meta,
    related_query,
    related_word_counts_sql,
    ruby_segments,
    search,
    search_related,
    search_related_ts,
    search_timestamps,
    tab_count,
)
from azkims.turso import TursoConnection, TursoError, run_batch

DIST_DIR = PROJECT_ROOT / "web" / "dist"
MAX_LIMIT = 50
MAX_CURSOR = 2_000
# 配信タイトル・関連語の絞り込みの長さの上限。タイトルは長くても 89 文字（2026-11-14、838 配信）。
# 長い値で重い照合をさせないため（ISS-18。検索語の上限は search.MAX_QUERY_CHARS）
MAX_TITLE_CHARS = 100
MAX_WORD_CHARS = 100
CONTEXT_BEFORE_MS = 30_000
CONTEXT_AFTER_MS = 30_000
TABS = ("match", "related", "maybe", "readout", "ts")
VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
CURSOR_RE = re.compile(r"^x?(\d+)$")
ALLOWED_PARAMS: dict[str, frozenset[str]] = {
    "/api/search": frozenset(
        {"q", "tab", "word", "title", "from", "to", "sort", "cursor", "limit", "counts", "exact"}
    ),
    "/api/context": frozenset({"video_id", "ms"}),
    "/api/stats": frozenset(),
    "/api/members": frozenset(),
    "/api/admin": frozenset(),
}


class ApiError(Exception):
    def __init__(self, message: str, status: HTTPStatus = HTTPStatus.BAD_REQUEST):
        super().__init__(message)
        self.status = status


def _parse_cursor(cursor: str) -> tuple[bool, int]:
    if not cursor:
        return False, 0
    m = CURSOR_RE.fullmatch(cursor)
    if not m:
        raise ApiError("cursor の指定が正しくありません")
    pos = int(m.group(1))
    if pos > MAX_CURSOR:
        raise ApiError(f"これより先のページは表示できません（上限 {MAX_CURSOR} 件）")
    return cursor.startswith("x"), pos


def _page(primary, extra, cursor: str, limit: int) -> tuple[list, str | None]:
    """本体（primary）の後ろに続き（extra）をつなげて limit 件取る。(hits, 次の cursor) を返す。

    どちらも (件数, offset) → 結果のリスト。1 件多く取って、続きがあるかを件数を数えずに知る。
    """
    in_extra, pos = _parse_cursor(cursor)
    hits: list = []
    if not in_extra:
        got = primary(limit + 1, pos)
        if len(got) > limit:
            next_pos = pos + limit
            return got[:limit], str(next_pos) if next_pos <= MAX_CURSOR else None
        hits, pos = got, 0
    if extra is None:
        return hits, None
    need = limit - len(hits)
    got = extra(need + 1, pos)
    if len(got) > need:
        next_pos = pos + need
        return hits + got[:need], f"x{next_pos}" if next_pos <= MAX_CURSOR else None
    return hits + got, None


class SearchService:
    """検索まわりの状態（辞書・Sudachi）を持つ。リクエストごとに読み取り専用で DB を開く。"""

    def __init__(
        self,
        cfg: Config,
        immutable: bool = False,
        remote: tuple[str, str] | None = None,
        *,
        hidden_video_ids: frozenset[str] | None = None,
        blocked_queries: list[str] | None = None,
    ):
        """immutable: DB ファイルが書き換わらない環境（Vercel 等の読み取り専用 FS）。
        remote: Turso の (URL, トークン)。あれば手元の DB ファイルを使わない。
        hidden_video_ids: 即座に検索・前後発言・件数から隠す動画 ID（省略時は環境変数 HIDDEN_VIDEO_IDS）。
        blocked_queries: サイレントに 0 件を返す検索語（省略時は環境変数 BLOCKED_QUERIES + ローカルでは data/blocked_queries.txt）。"""
        self.cfg = cfg
        self.immutable = immutable
        self.remote = remote
        dictionary = load_dictionary(cfg.dictionary_dir)
        self.converter = ReadingConverter(dictionary)
        self.related = load_related(cfg.dictionary_dir, dictionary)
        self.hidden_video_ids = (
            moderation.load_hidden_video_ids() if hidden_video_ids is None else hidden_video_ids
        )
        self._blocked_words = (
            moderation.load_blocked_words(cfg.data_dir, include_file=not immutable)
            if blocked_queries is None
            else list(blocked_queries)
        )
        # Sudachi の tokenizer はスレッド間で共有しない。抑止語の読み構築も初回 search まで遅延させる
        self._lock = threading.Lock()
        self._blocklist: moderation.QueryBlocklist | None = None
        self._cache_lock = threading.Lock()
        self._meta_cache: dict[str, str] | None = None
        self._stats_cache: dict | None = None
        self._members_cache: dict | None = None

    @property
    def blocklist(self) -> moderation.QueryBlocklist:
        if self._blocklist is None:
            with self._lock:
                if self._blocklist is None:
                    self._blocklist = moderation.QueryBlocklist.build(
                        self._blocked_words, self.converter
                    )
        return self._blocklist

    def _get_meta(self, conn) -> dict[str, str]:
        if self.immutable:
            with self._cache_lock:
                if self._meta_cache is not None:
                    return self._meta_cache
            loaded = read_meta(conn)
            with self._cache_lock:
                self._meta_cache = loaded
            return loaded
        return read_meta(conn)

    def _connect(self) -> sqlite3.Connection | TursoConnection:
        if self.remote:
            return TursoConnection(*self.remote)
        if not self.cfg.db_path.exists():
            raise ApiError(
                "DB がありません。`azkims build` を実行してください", HTTPStatus.SERVICE_UNAVAILABLE
            )
        mode = "mode=ro&immutable=1" if self.immutable else "mode=ro"
        conn = sqlite3.connect(f"file:{self.cfg.db_path}?{mode}", uri=True, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def search(self, params: dict[str, str]) -> dict:
        """counts=0 なら件数を数えない（さらに読み込む・タブの切り替え。画面は最初の検索の件数を使う）。

        件数も 20 件の並べ替えも一致をすべて読むので、件数を省くと読み取りがほぼ半分になる（DESIGN.md 10.5）。
        続きは cursor で取る。タイムスタンプ・もしかして のタブは本体の後ろに関連語の一致を続けるので、
        cursor は本体の位置（"20"）か、続きの位置（"x5"）。
        """
        query = params.get("q", "").strip()
        tab = params.get("tab", "match")
        if tab not in TABS:
            raise ApiError(f"unknown tab: {tab}")
        sort = params.get("sort", "new")
        # タイムスタンプのタブは search() を通らないので、ここで確かめる（ISS-09）
        if sort not in SORTS:
            raise ApiError(f"unknown sort: {sort}")
        cursor = params.get("cursor") or ""
        _parse_cursor(cursor)
        limit = _int(params.get("limit"), 20, 1, MAX_LIMIT)
        with_counts = params.get("counts") != "0"
        title = params.get("title") or None
        if title and len(title) > MAX_TITLE_CHARS:
            raise ApiError(f"配信タイトルは {MAX_TITLE_CHARS} 文字までにしてください")
        date_from = _date(params.get("from"))
        date_to = _date(params.get("to"))
        if date_from and date_to and date_from > date_to:
            raise ApiError("開始日は終了日以前の日付にしてください")
        filters = {
            "title": title,
            "date_from": date_from,
            "date_to": date_to,
            "exclude_video_ids": self.hidden_video_ids,
        }
        word = params.get("word") or None
        if word and len(word) > MAX_WORD_CHARS:
            raise ApiError(f"関連語の絞り込みは {MAX_WORD_CHARS} 文字までにしてください")
        exact = params.get("exact") == "1"
        dictionary = self.converter.dictionary
        try:
            with self._lock:
                terms = parse_query(query, self.converter, exact=exact)
                if self._blocklist is None:
                    self._blocklist = moderation.QueryBlocklist.build(
                        self._blocked_words, self.converter
                    )
                blocked = self._blocklist.matches(query, terms)
            if blocked:
                return {
                    "terms": [asdict(t) for t in terms],
                    "related": None,
                    "counts": dict.fromkeys(TABS, 0) if with_counts else None,
                    "capped": [] if with_counts else None,
                    "tiers": dict.fromkeys(TIER_LABELS.values(), 0) if with_counts else None,
                    "tab": tab,
                    "limit": limit,
                    "cursor": None,
                    "has_more": False,
                    "hits": [],
                }
            rq = None if exact else related_query(terms, self.related)
            with closing(self._connect()) as conn:
                meta = self._get_meta(conn)
                counts = tiers = related = capped = None
                if with_counts:
                    # 件数系の 2〜6 クエリを 1 回のパイプライン往復でまとめて実行する
                    # 件数は上限まで数えて止める。止めたものは capped に入れ、画面は「以上」の意味で + を付ける（ISS-23）
                    batch = [
                        count_tiers_sql(conn, terms, limit=COUNT_LIMIT, meta=meta, **filters),
                        count_timestamps_sql(
                            conn, terms, count_limit=COUNT_LIMIT, meta=meta, **filters
                        ),
                    ]
                    if rq:
                        batch += [
                            count_related_sql(conn, rq, 1, meta=meta, **filters),
                            count_related_sql(conn, rq, 0, meta=meta, **filters),
                            related_word_counts_sql(conn, rq, meta=meta, **filters),
                            count_related_ts_sql(conn, rq, meta=meta, **filters),
                        ]
                    cursors = run_batch(conn, batch)
                    tiers = dict.fromkeys(TIER_LABELS, 0)
                    tiers.update(cursors[0].fetchall())
                    ts_total = cursors[1].fetchone()[0]
                    capped = (
                        ["match", "maybe", "readout"] if sum(tiers.values()) >= COUNT_LIMIT else []
                    )
                    if ts_total >= COUNT_LIMIT:
                        capped.append("ts")
                    related_count = related_extra = ts_extra = 0
                    word_counts: list[tuple[str, int]] = []
                    if rq:
                        related_count = cursors[2].fetchone()[0]
                        related_extra = cursors[3].fetchone()[0]
                        word_counts = [(r[0], r[1]) for r in cursors[4].fetchall()]
                        ts_extra = cursors[5].fetchone()[0]
                        related = {
                            "tag": rq.tag,
                            "words": [{"word": w, "count": n} for w, n in word_counts],
                        }
                    counts = {
                        "match": tab_count(tiers, "match"),
                        "related": related_count,
                        "maybe": tab_count(tiers, "maybe") + related_extra,
                        "readout": tiers[TIER_READOUT],
                        "ts": ts_total + ts_extra,
                    }

                def captions(rows):
                    return [_caption_hit(h, dictionary) for h in rows]

                def stamps(rows):
                    return [_ts_hit(h) for h in rows]

                primary = extra = None
                if tab == "related":
                    if rq:
                        primary = lambda n, o: captions(
                            search_related(
                                conn, rq, 1, word=word, sort=sort, limit=n, offset=o, **filters
                            )
                        )
                elif tab == "ts":
                    primary = lambda n, o: stamps(
                        search_timestamps(
                            conn, terms, limit=n, offset=o, count=False, sort=sort, **filters
                        )[0]
                    )
                    # タイムスタンプ本体の後ろに関連語の一致を続ける
                    if rq:
                        extra = lambda n, o: stamps(
                            search_related_ts(
                                conn, rq, limit=n, offset=o, count=False, sort=sort, **filters
                            )[0]
                        )
                else:
                    primary = lambda n, o: captions(
                        search(
                            conn, terms, tab=tab, sort=sort, limit=n, offset=o, meta=meta, **filters
                        )
                    )
                    # もしかして の後ろに、話題でない配信の weak の語を続ける
                    if tab == "maybe" and rq:
                        extra = lambda n, o: captions(
                            search_related(conn, rq, 0, sort=sort, limit=n, offset=o, **filters)
                        )
                hits, next_cursor = _page(primary, extra, cursor, limit) if primary else ([], None)
        except QueryError as e:
            raise ApiError(str(e)) from e

        return {
            "terms": [asdict(t) for t in terms],
            "related": related,
            "counts": counts,
            "capped": capped,
            "tiers": tiers and {TIER_LABELS[k]: v for k, v in tiers.items()},
            "tab": tab,
            "limit": limit,
            "cursor": next_cursor,
            "has_more": next_cursor is not None,
            "hits": hits,
        }

    def context(self, params: dict[str, str]) -> dict:
        video_id = params.get("video_id", "")
        ms = _int(params.get("ms"), 0, 0, 100_000_000)
        if not video_id:
            raise ApiError("video_id が必要です")
        if not VIDEO_ID_RE.fullmatch(video_id):
            raise ApiError("video_id の形式が正しくありません")
        if video_id in self.hidden_video_ids:
            return {"video_id": video_id, "utterances": []}
        with closing(self._connect()) as conn:
            rows = conn.execute(
                f"SELECT u.id, u.start_ms, {RAW_SQL} AS text_raw, u.text, u.text_ai "
                "FROM utterances u "
                "WHERE u.video_id = ? AND u.start_ms BETWEEN ? AND ? "
                # 外した配信の発言は出さない（build し直す前の DB でも。ISS-01）。配信の行を 1 回引くだけ
                "AND EXISTS (SELECT 1 FROM streams s WHERE s.video_id = ? AND s.excluded_reason IS NULL) "
                "ORDER BY u.start_ms",
                (video_id, ms - CONTEXT_BEFORE_MS, ms + CONTEXT_AFTER_MS, video_id),
            ).fetchall()
        return {
            "video_id": video_id,
            "utterances": [
                {
                    "id": r["id"],
                    "start_ms": r["start_ms"],
                    "text": r["text_ai"] or r["text"],
                    "text_raw": r["text_raw"],
                    "ai": r["text_ai"] is not None,
                }
                for r in rows
            ],
        }

    def members(self) -> dict:
        """「ホロメンから探す」の一覧と期生の並び（build が meta に保存したもの。1 行読むだけ）。"""
        if self.immutable:
            with self._cache_lock:
                if self._members_cache is not None:
                    return self._members_cache
        with closing(self._connect()) as conn:
            saved = json.loads(db.get_meta(conn, "members") or "[]")
        # 2026-11-15 より前の build は一覧だけを保存していた（期生の並びが無い）
        result = saved if isinstance(saved, dict) else {"members": saved, "groups": []}
        if self.immutable:
            with self._cache_lock:
                self._members_cache = result
        return result

    def stats(self) -> dict:
        if self.immutable:
            with self._cache_lock:
                if self._stats_cache is not None:
                    return self._stats_cache
        with closing(self._connect()) as conn:
            hidden_clause, hidden_params = "", []
            if self.hidden_video_ids:
                ordered = sorted(self.hidden_video_ids)
                hidden_clause = f" AND video_id NOT IN ({','.join('?' * len(ordered))})"
                hidden_params = ordered
            streams_cur, meta_cur = run_batch(
                conn,
                [
                    (
                        (
                            "SELECT COUNT(*), MIN(upload_date), MAX(upload_date) FROM streams "
                            f"WHERE {whisper.SEARCHABLE} AND excluded_reason IS NULL{hidden_clause}"
                        ),
                        hidden_params,
                    ),
                    (
                        (
                            "SELECT key, value FROM meta "
                            "WHERE key IN ('utterance_count', 'timestamp_count', 'built_at')"
                        ),
                        (),
                    ),
                ],
            )
            streams_n, lo, hi = streams_cur.fetchone()
            meta_rows = {r[0]: r[1] for r in meta_cur.fetchall()}
            one = lambda sql: conn.execute(sql).fetchone()[0]
            # 全行を数えないよう、公開用 DB では export_slim_db が保存した件数を読む
            utt_n = int(meta_rows.get("utterance_count") or one("SELECT COUNT(*) FROM utterances"))
            ts_n = int(meta_rows.get("timestamp_count") or one("SELECT COUNT(*) FROM ts_entries"))
            result = {
                "streams": streams_n,
                "utterances": utt_n,
                "timestamp_entries": ts_n,
                "date_from": lo,
                "date_to": hi,
                "built_at": meta_rows.get("built_at"),
            }
        if self.immutable:
            with self._cache_lock:
                self._stats_cache = result
        return result


def _date(value: str | None) -> str | None:
    """from・to は YYYY-MM-DD だけ受け付ける。日付は文字列で比べるので、形が違うと黙って結果がずれる（ISS-11）。"""
    if not value:
        return None
    try:
        return date.fromisoformat(value).isoformat() if len(value) == 10 else _bad_date(value)
    except ValueError:
        return _bad_date(value)


def _bad_date(value: str):
    raise ApiError(f"日付は YYYY-MM-DD の形で指定してください: {value[:20]!r}")


def _int(value: str | None, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(value))) if value is not None else default
    except ValueError:
        return default


def _caption_hit(h, dictionary=None) -> dict:
    spans = [(m.start, m.end) for m in dictionary.find(h.display_text)] if dictionary else []
    return {
        "kind": "caption",
        "id": f"u{h.utterance_id}",
        "video_id": h.video_id,
        "title": h.title,
        "upload_date": h.upload_date,
        "sec": h.start_sec,
        "ms": h.start_ms,
        "timestamp": h.timestamp,
        "url": h.url,
        "text": h.display_text,
        "text_raw": h.text_raw,
        "label": h.label,
        "tier": h.tier,
        "candidates": [asdict(c) for c in h.candidates],
        "related_words": list(h.related_words),
        "quotes": [],
        "segments": ruby_segments(h.text_raw, h.text, h.text_fuzzy, spans, ai=h.text_ai),
    }


def _ts_hit(h) -> dict:
    return {
        "kind": "timestamp",
        "id": f"t{h.entry_id}",
        "video_id": h.video_id,
        "title": h.title,
        "upload_date": h.upload_date,
        "sec": h.sec,
        "ms": h.sec * 1000,
        "timestamp": h.timestamp,
        "url": h.url,
        "text": h.text,
        "text_raw": h.text,
        "label": h.label,
        "tier": h.tier,
        "candidates": [],
        "quotes": list(h.quotes),
        "related_words": list(h.related_words),
        "segments": [{"text": h.text}],
    }


MAX_FIX_CHARS = 300
MAX_POST_BYTES = 10_000


class ManualEditor:
    """字幕を手で直す（manualfix）。手元の serve だけが作る。公開側（Vercel）の handler には渡さない。"""

    def __init__(self, cfg: Config, service: SearchService):
        self.cfg = cfg
        self.service = service
        self._lock = threading.Lock()

    def save(self, body: dict) -> dict:
        ref = str(body.get("id") or "")
        text = str(body.get("text") or "").strip()
        note = str(body.get("note") or "").strip()[:200]
        if not ref.startswith("u") or not ref[1:].isdigit():
            raise ApiError("直せるのは字幕の発言だけです", HTTPStatus.BAD_REQUEST)
        if not text or len(text) > MAX_FIX_CHARS:
            raise ApiError(
                f"直した文は 1〜{MAX_FIX_CHARS} 文字にしてください", HTTPStatus.BAD_REQUEST
            )
        uid = int(ref[1:])
        with self._lock, closing(sqlite3.connect(self.cfg.db_path)) as conn:
            row = conn.execute(
                "SELECT video_id, start_ms, text_raw FROM utterances WHERE id = ?", (uid,)
            ).fetchone()
            if row is None:
                raise ApiError("発言が見つかりません", HTTPStatus.NOT_FOUND)
            fix = manualfix.append(
                manualfix.path_for(self.cfg.data_dir),
                manualfix.ManualFix(
                    video_id=row[0], start_ms=row[1], raw=row[2], text=text, note=note
                ),
            )
            with self.service._lock:
                tokens = self.service.converter.tokens(text)
            db.replace_utterance_text(conn, uid, text, "".join(t.reading for t in tokens))
            conn.commit()
        return {"ok": True, "text": text, "at": fix.at}


# 公開側（Vercel）で成功した応答に付ける。Vercel の CDN のキャッシュはデプロイの URL ごとに分かれ、
# publish は毎回新しいデプロイを作るので、DB を入れ替えた後に古い結果は返らない（公式の Cache keys の説明。
# 2026-11-11 に確認）。データはデプロイ中は変わらないので 1 日にした。s-maxage と stale-while-revalidate は
# CDN がブラウザへ渡す前に外す。ローカルの serve は辞書を直して試すので、既定の no-store のまま
PUBLIC_CACHE = "public, s-maxage=86400, stale-while-revalidate=86400"


def make_handler(
    service: SearchService,
    dist_dir: Path = DIST_DIR,
    cache: str = "no-store",
    hosts: frozenset[str] | None = None,
    editor: ManualEditor | None = None,
    maintenance: str | None = None,
):
    """hosts: 受け付ける Host ヘッダー。ローカルの serve だけが渡す（公開側は Vercel が振り分ける）。
    editor: 字幕を手で直す機能。ローカルの serve だけが渡す。無ければ /api/admin は 404、POST は受けない。
    maintenance: メンテナンス時の応答文言（None のときは環境変数 MAINTENANCE_MODE を参照）。"""
    origins = frozenset(f"http://{h}" for h in hosts) if hosts else frozenset()

    class Handler(BaseHTTPRequestHandler):
        server_version = "azkims"

        def log_message(self, format, *args):
            pass

        def _json(self, status: HTTPStatus, body: dict) -> None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            # 失敗（400・503 など）はキャッシュさせない。DB の一時的な失敗が残らないように
            self.send_header("Cache-Control", cache if status == HTTPStatus.OK else "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _static(self, path: str) -> None:
            if not dist_dir.exists():
                self._json(
                    HTTPStatus.NOT_FOUND,
                    {"error": "画面がビルドされていません（web で npm run build）"},
                )
                return
            target = (dist_dir / path.lstrip("/")).resolve()
            if not target.is_relative_to(dist_dir.resolve()) or not target.is_file():
                target = dist_dir / "index.html"  # SPA: 不明なパスは画面に任せる
            data = target.read_bytes()
            ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            # 他のサイトが自分のドメインを 127.0.0.1 に向け直して（DNS rebinding）手元の API を読むのを防ぐ
            if hosts is not None and self.headers.get("Host", "").lower() not in hosts:
                self._json(HTTPStatus.FORBIDDEN, {"error": "unknown host"})
                return
            url = urlparse(self.path)
            params = {k: v[0] for k, v in parse_qs(url.query).items()}
            path = url.path
            # Vercel: /api/<route> は vercel.json の rewrite で ?route=<route> が付く。
            # ランタイムによって path が /api/index.py の場合も、元の /api/<route> のままの場合もある
            if path.startswith("/api/index") and "route" in params:
                path = "/api/" + params.pop("route")
            elif "route" in params and path == "/api/" + params["route"]:
                params.pop("route")
            routes = {
                "/api/search": service.search,
                "/api/context": service.context,
                "/api/stats": lambda _p: service.stats(),
                "/api/members": lambda _p: service.members(),
            }
            if editor is not None:
                routes["/api/admin"] = lambda _p: {"admin": True}
            if path in routes:
                maint = maintenance if maintenance is not None else moderation.maintenance_message()
                if maint and path != "/api/admin":
                    self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": maint})
                    return
                try:
                    allowed = ALLOWED_PARAMS.get(path)
                    if allowed is not None:
                        unknown = sorted(set(params) - allowed)
                        if unknown:
                            raise ApiError(f"不明なパラメータです: {', '.join(unknown[:5])}")
                    self._json(HTTPStatus.OK, routes[path](params))
                except ApiError as e:
                    self._json(e.status, {"error": str(e)})
                except TursoError as e:
                    print(f"azkims: {e}", flush=True)
                    self._json(
                        HTTPStatus.SERVICE_UNAVAILABLE,
                        {"error": "データベースに接続できません。時間をおいて試してください"},
                    )
                except Exception:  # noqa: BLE001  画面にエラーを返す
                    # 本番は誰でも呼べるので、例外の内容（SQL の断片やパス）は応答に入れずログにだけ残す
                    print(f"azkims: {path} failed\n{traceback.format_exc()}", flush=True)
                    self._json(
                        HTTPStatus.INTERNAL_SERVER_ERROR,
                        {"error": "検索中にエラーが起きました。時間をおいて試してください"},
                    )
                return
            if path.startswith("/api/"):
                self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
                return
            self._static(path)

        def do_POST(self):
            # 書き込みは手元の serve の編集だけ。ほかのサイトから送らせない（CSRF）ため、
            # Host と Origin がこの serve であること、JSON で送られていること（ほかのサイトからは事前確認で止まる）を求める。
            # 本文は先に読み切る（読まずに返すと、接続が切れて画面にエラーの理由が届かない）
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            if length > MAX_POST_BYTES:
                self.close_connection = True
                self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "too large"})
                return
            raw = self.rfile.read(length) if length > 0 else b""
            if editor is None or urlparse(self.path).path != "/api/admin/fix":
                self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
                return
            if (
                self.headers.get("Host", "").lower() not in (hosts or ())
                or self.headers.get("Origin", "").lower() not in origins
                or not self.headers.get("Content-Type", "").lower().startswith("application/json")
            ):
                self._json(HTTPStatus.FORBIDDEN, {"error": "forbidden"})
                return
            try:
                body = json.loads(raw or b"{}")
                self._json(HTTPStatus.OK, editor.save(body if isinstance(body, dict) else {}))
            except ApiError as e:
                self._json(e.status, {"error": str(e)})
            except (ValueError, json.JSONDecodeError):
                self._json(HTTPStatus.BAD_REQUEST, {"error": "JSON を送ってください"})
            except Exception:  # noqa: BLE001
                print(f"azkims: POST failed\n{traceback.format_exc()}", flush=True)
                self._json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"error": "保存中にエラーが起きました"},
                )

    return Handler


def serve(cfg: Config, port: int, log) -> None:
    service = SearchService(cfg)
    hosts = frozenset({f"127.0.0.1:{port}", f"localhost:{port}"})
    editor = ManualEditor(cfg, service)
    httpd = ThreadingHTTPServer(
        ("127.0.0.1", port), make_handler(service, hosts=hosts, editor=editor)
    )
    log(f"http://127.0.0.1:{port}/ で待ち受けています（Ctrl+C で終了）")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
