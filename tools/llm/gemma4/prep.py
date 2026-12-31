"""ローカル Gemma 4 実験用の入力チャンクを作成する。

本番データ（data/llm/）には一切触れず、完全に隔離された data/llm_exp/gemma4/ に出力する。
以下の 2 部構成（`=== CHUNK ===` 区切り）にすることで、同一配信のチャンク間で
プレフィックス KV キャッシュを最大限に効かせつつ、時間帯ごとの文脈も高精度に渡す:
  1. 配信共通ヘッダ: タイトル、タイトル由来のコラボ相手、ゲーム別辞書、補足メモ、
     配信頻出語、基本用語集（配信内で不変）
  2. チャンク固有部: その時間帯（前後 90 秒）のタイムスタンプメモ（推しマーク展開済み）、
     その時間帯に登場・言及されるメンバーの呼び名・関連語、前後 CTX 付き発言 120 件

使い方:
    .venv/Scripts/python tools/llm/gemma4/prep.py VIDEO_ID [VIDEO_ID ...]
    .venv/Scripts/python tools/llm/gemma4/prep.py y05CSNAF8qY _1NUKZzMJJM 3XASCt7gbRg --max-chunks 2
"""

from __future__ import annotations

import argparse
import collections
import json
import re
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from azkims.dictionary import game_key, load_dictionary
from azkims.oshi import load_oshi_marks, members_in
from azkims.related import load_related

EXP_DIR = ROOT / "data" / "llm_exp" / "gemma4"
WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9]*[ァ-ヺー一-龯]+|[ァ-ヺー・]{2,}|[A-Za-z]{3,}")
CHUNK_SIZE = 120
CONTEXT_PAD = 4
TS_WINDOW_SEC = 90
CHUNK_SEP = "\n=== CHUNK ===\n"
_VS = "\ufe0f"


def _fmt_time(ms: int) -> str:
    s = ms // 1000
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def _fmt_sec(s: int) -> str:
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def _annotate_oshi_marks(text: str, marks: dict[str, str]) -> str:
    """タイムスタンプ文中の推しマークにメンバー名を括弧書きで補う。"""
    if not marks:
        return text
    plain = text.replace(_VS, "")
    # 長いマーク（複合絵文字）から先に置換する
    for mark in sorted(marks, key=len, reverse=True):
        if mark in plain:
            plain = plain.replace(mark, f"{mark}({marks[mark]})")
    return plain


def _format_member_lines(names: list[str], dictionary, related) -> list[str]:
    lines: list[str] = []
    for name in names:
        tag = related.tags.get(name)
        term = dictionary.by_canonical.get(name)
        reading = f"（{term.reading}）" if term else ""
        if tag:
            extras = list(
                dict.fromkeys(
                    [w for w in tag.names if w != name]
                    + [rw.word for rw in tag.words if rw.strong and rw.word != name]
                    + [rw.word for rw in tag.words if not rw.strong and rw.word != name]
                )
            )[:12]
            extra_txt = f" / 呼び名・関連語: {', '.join(extras)}" if extras else ""
        else:
            extra_txt = ""
        lines.append(f"- {name}{reading}{extra_txt}")
    return lines


def _title_collab_members(title: str, dictionary, related) -> list[str]:
    """タイトルに明記されているコラボ相手・ユニットだけを抽出する（全配信ゲストは混ぜない）。"""
    mentioned: list[str] = []

    def add_tag(tag) -> None:
        if tag is None:
            return
        if tag.name not in mentioned and tag.name != "AZKi":
            mentioned.append(tag.name)
        for mem in tag.members:
            if mem not in mentioned and mem != "AZKi":
                mentioned.append(mem)

    for m in dictionary.find(title, include_games=True):
        add_tag(related.tag_of(m.term.canonical))
    return mentioned


def _extract_ts_vocab(
    conn: sqlite3.Connection,
    video_id: str,
    known: set[str],
    series_vids: list[str],
) -> tuple[list[str], bool]:
    own: collections.Counter[str] = collections.Counter()
    for (text,) in conn.execute("SELECT text FROM ts_entries WHERE video_id = ?", (video_id,)):
        for w in WORD_RE.findall(text):
            w = w.strip("・")
            if len(w) >= 2 and w not in known:
                own[w] += 1
    ser: collections.Counter[str] = collections.Counter()
    for sv in series_vids:
        if sv == video_id:
            continue
        for (text,) in conn.execute("SELECT text FROM ts_entries WHERE video_id = ?", (sv,)):
            for w in WORD_RE.findall(text):
                w = w.strip("・")
                if len(w) >= 2 and w not in known:
                    ser[w] += 1
    own_words = [w for w, _ in own.most_common()]
    ser_words = [w for w, c in ser.most_common() if c >= 2]
    merged = list(dict.fromkeys(own_words + ser_words))[:200]
    return merged, bool(ser_words)


def _frequent_terms_in_stream(rows: list[sqlite3.Row], dictionary) -> list[str]:
    counts: collections.Counter[str] = collections.Counter()
    for r in rows:
        for m in dictionary.find(r["text"], include_games=True):
            counts[m.term.canonical] += 1
    return [w for w, c in counts.most_common(40) if c >= 2]


def build_chunks(
    video_ids: list[str],
    *,
    out_dir: Path = EXP_DIR,
    chunk_size: int = CHUNK_SIZE,
    max_chunks_per_video: int | None = None,
) -> list[dict]:
    dictionary = load_dictionary(ROOT / "config" / "dictionary")
    related = load_related(ROOT / "config" / "dictionary", dictionary)
    marks_path = ROOT / "config" / "oshi_marks.toml"
    marks = load_oshi_marks(marks_path) if marks_path.exists() else {}

    known = {t.canonical for t in dictionary.terms}
    gkeys = {game_key(g) for g in dictionary.games}
    base_terms = [t for t in dictionary.terms if not t.game]

    in_dir = out_dir / "in"
    in_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "out").mkdir(parents=True, exist_ok=True)
    hints_dir = out_dir / "stream_hints"

    manifest: list[dict] = []
    with closing(sqlite3.connect(f"file:{ROOT / 'data' / 'azkims.sqlite'}?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        all_titles = {
            r["video_id"]: r["title"] for r in conn.execute("SELECT video_id, title FROM streams")
        }
        all_ctx = {v: dictionary.title_context(t) for v, t in all_titles.items()}

        for vid in video_ids:
            srow = conn.execute(
                "SELECT video_id, title, upload_date FROM streams WHERE video_id = ?", (vid,)
            ).fetchone()
            if srow is None:
                print(f"skip: stream not found: {vid}", file=sys.stderr)
                continue
            title = srow["title"]
            upload_date = srow["upload_date"] or "unknown"
            rows = conn.execute(
                "SELECT start_ms, text FROM utterances WHERE video_id = ? AND text_kept IS NULL "
                "ORDER BY start_ms",
                (vid,),
            ).fetchall()
            if not rows:
                print(f"skip: no utterances: {vid}", file=sys.stderr)
                continue

            ts_rows = conn.execute(
                "SELECT sec, text FROM ts_entries WHERE video_id = ? ORDER BY sec", (vid,)
            ).fetchall()

            ctx = all_ctx.get(vid, frozenset())
            matched_games = ctx & gkeys
            series_vids = []
            if len(matched_games) == 1 and not re.search(r"RUST|ARK", title):
                g = next(iter(matched_games))
                series_vids = [v for v, c in all_ctx.items() if g in c]
            elif not matched_games:
                # ゲーム辞書未登録のシリーズ配信（例: #ホロ7DTD）はハッシュタグでシリーズ語彙を補完
                tags = re.findall(r"#[^\s【】\[\]「」/／]+", title)
                for ht in tags:
                    cand = [v for v, t in all_titles.items() if ht in t]
                    if 2 <= len(cand) <= 30:
                        series_vids = cand
                        break

            game_terms = [t for t in dictionary.terms if t.game and game_key(t.game) in ctx]
            base_gl = " / ".join(f"{t.canonical}({t.reading})" for t in base_terms)
            game_gl = (
                "## このゲームの用語集（辞書登録済み・表記(読み)）\n"
                + " / ".join(f"{t.canonical}({t.reading})" for t in game_terms)
                + "\n\n"
                if game_terms
                else ""
            )

            title_members = _title_collab_members(title, dictionary, related)
            collab_sec = ""
            if title_members:
                collab_sec = (
                    "## この配信の主なコラボ相手・ユニット（タイトル由来）\n"
                    + "\n".join(_format_member_lines(title_members[:8], dictionary, related))
                    + "\n\n"
                )

            ts_words, has_series = _extract_ts_vocab(conn, vid, known, series_vids)
            ts_vocab_sec = ""
            if ts_words:
                head = (
                    "この配信シリーズのタイムスタンプ語彙"
                    if has_series
                    else "この配信のタイムスタンプ語彙"
                )
                ts_vocab_sec = (
                    f"## {head}（正しい表記の参考。逆変換は禁止）\n"
                    + " / ".join(ts_words)
                    + "\n\n"
                )

            freq_words = _frequent_terms_in_stream(rows, dictionary)
            freq_sec = (
                "## この配信でよく出る正しい言葉（別の語に変えないこと）\n"
                + " / ".join(freq_words)
                + "\n\n"
                if freq_words
                else ""
            )
            hint_file = hints_dir / f"{vid}.txt"
            hint_sec = (
                f"## この配信の補足メモ\n{hint_file.read_text(encoding='utf-8').strip()}\n\n"
                if hint_file.exists()
                else ""
            )

            # 配信内で完全に不変なヘッダ（KV キャッシュを最大化するため system 側に載せる）
            static_header = (
                f"配信タイトル: {title}\n"
                f"配信日: {upload_date}\n\n"
                f"{collab_sec}{game_gl}{hint_sec}{ts_vocab_sec}{freq_sec}"
                f"## 基本用語集（AZKi・ホロライブ周辺の固有名詞。表記(読み)）\n{base_gl}\n"
            )

            total_chunks = -(-len(rows) // chunk_size)
            limit_chunks = (
                min(total_chunks, max_chunks_per_video) if max_chunks_per_video else total_chunks
            )
            title_member_set = set(title_members) | {"AZKi"}
            for idx in range(limit_chunks):
                lo = idx * chunk_size
                hi = min(len(rows), (idx + 1) * chunk_size)
                part = rows[lo:hi]
                prev_ctx = rows[max(0, lo - CONTEXT_PAD) : lo]
                next_ctx = rows[hi : min(len(rows), hi + CONTEXT_PAD)]

                start_sec = part[0]["start_ms"] // 1000
                end_sec = part[-1]["start_ms"] // 1000
                local_ts = [
                    r
                    for r in ts_rows
                    if start_sec - TS_WINDOW_SEC <= r["sec"] <= end_sec + TS_WINDOW_SEC
                ]

                chunk_sections: list[str] = []
                if local_ts:
                    ts_lines = [
                        f"- {_fmt_sec(r['sec'])} {_annotate_oshi_marks(r['text'], marks)}"
                        for r in local_ts[:40]
                    ]
                    chunk_sections.append(
                        "## この時間帯のタイムスタンプメモ（話題・登場人物の参考。ここに書かれた語を字幕に無理に足さないこと）\n"
                        + "\n".join(ts_lines)
                    )
                    # この時間帯のタイムスタンプに実際に登場した追加メンバーだけ呼び名を出す
                    local_members: list[str] = []
                    for r in local_ts:
                        for mem in sorted(members_in(r["text"], marks, dictionary)):
                            if mem not in title_member_set and mem not in local_members:
                                local_members.append(mem)
                    if local_members:
                        chunk_sections.append(
                            "## この時間帯に登場・言及される追加メンバー\n"
                            + "\n".join(
                                _format_member_lines(local_members[:8], dictionary, related)
                            )
                        )

                utt_lines: list[str] = ["## 発言（番号\t時刻\t本文）"]
                if prev_ctx:
                    utt_lines.append("# [直前の文脈（修正対象外）]")
                    for r in prev_ctx:
                        utt_lines.append(f"CTX\t{_fmt_time(r['start_ms'])}\t{r['text']}")
                utt_lines.append("# [修正対象の発言（番号 1..N のみ修正対象）]")
                for n, r in enumerate(part, 1):
                    utt_lines.append(f"{n}\t{_fmt_time(r['start_ms'])}\t{r['text']}")
                if next_ctx:
                    utt_lines.append("# [直後の文脈（修正対象外）]")
                    for r in next_ctx:
                        utt_lines.append(f"CTX\t{_fmt_time(r['start_ms'])}\t{r['text']}")
                chunk_sections.append("\n".join(utt_lines))

                name = f"{upload_date}_{vid}_{idx:02d}"
                body = static_header + CHUNK_SEP + "\n\n".join(chunk_sections) + "\n"
                (in_dir / f"{name}.txt").write_text(body, encoding="utf-8")
                manifest.append(
                    {
                        "name": name,
                        "video_id": vid,
                        "upload_date": upload_date,
                        "title": title,
                        "chunk_index": idx,
                        "start_ms": [r["start_ms"] for r in part],
                        "chars": len(body),
                    }
                )

    (out_dir / "manifest.jsonl").write_text(
        "".join(json.dumps(m, ensure_ascii=False) + "\n" for m in manifest),
        encoding="utf-8",
    )
    return manifest


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description="Gemma 4 実験用の入力チャンクを作成する")
    p.add_argument("video_ids", nargs="+", help="対象にする video_id")
    p.add_argument("--chunk-size", type=int, default=CHUNK_SIZE)
    p.add_argument("--max-chunks", type=int, help="1 配信あたりの最大チャンク数（実験用）")
    p.add_argument("--work-dir", type=Path, default=EXP_DIR, help="作業ディレクトリ")
    args = p.parse_args()
    manifest = build_chunks(
        args.video_ids,
        out_dir=args.work_dir,
        chunk_size=args.chunk_size,
        max_chunks_per_video=args.max_chunks,
    )
    if not manifest:
        raise SystemExit("対象チャンクが 0 件でした")
    avg = sum(m["chars"] for m in manifest) // len(manifest)
    print(f"prepared {len(manifest)} chunks in {args.work_dir} (avg {avg:,} chars)")


if __name__ == "__main__":
    main()
