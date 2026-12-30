"""ローカル DB から指定語句（自動字幕の誤認識・センシティブ語句）を一括スキャンし、Markdown レポートを出す。

読み取り専用。DB や字幕原本は書き換えない。

使い方:
    .venv/Scripts/python tools/audit_captions.py
    .venv/Scripts/python tools/audit_captions.py --file data/blocked_queries.txt
    .venv/Scripts/python tools/audit_captions.py 語句1 語句2 --out output/audit_report.md
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from azkims import moderation
from azkims.config import load_config
from azkims.dictionary import load_dictionary
from azkims.reading import ReadingConverter
from azkims.textnorm import normalize_text


@dataclass(frozen=True)
class AuditHit:
    word: str
    matched_in: tuple[str, ...]
    utterance_id: int
    video_id: str
    upload_date: str | None
    title: str
    start_ms: int
    text_raw: str
    text: str
    text_ai: str | None

    @property
    def sec(self) -> int:
        return self.start_ms // 1000

    @property
    def timestamp(self) -> str:
        s = self.sec
        return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"

    @property
    def url(self) -> str:
        return f"https://www.youtube.com/watch?v={self.video_id}&t={self.sec}s"


def scan_db(
    conn: sqlite3.Connection,
    words: list[str],
    converter: ReadingConverter,
    *,
    include_short_reading: bool = False,
) -> dict[str, list[AuditHit]]:
    """指定語句に一致する検索対象の発言を抽出する（表記一致 + 読み一致）。"""
    targets: list[tuple[str, str, str]] = []
    for raw in words:
        norm = normalize_text(raw).strip()
        if not norm:
            continue
        targets.append((norm, norm.lower(), converter.reading(norm)))

    results: dict[str, list[AuditHit]] = {label: [] for label, _, _ in targets}
    if not targets:
        return results

    rows = conn.execute(
        "SELECT u.id, u.video_id, s.upload_date, s.title, u.start_ms, "
        "u.text_raw, u.text, u.text_ai, u.reading "
        "FROM utterances u JOIN streams s ON s.video_id = u.video_id "
        "WHERE s.excluded_reason IS NULL "
        "ORDER BY s.upload_date DESC, u.video_id, u.start_ms"
    ).fetchall()

    for r in rows:
        raw_lo = (r["text_raw"] or "").lower()
        txt_lo = (r["text"] or "").lower()
        ai_lo = (r["text_ai"] or "").lower()
        reading = r["reading"] or ""
        for label, surf, rd in targets:
            where: list[str] = []
            if surf in raw_lo:
                where.append("原文")
            if surf in txt_lo and txt_lo != raw_lo:
                where.append("補正後")
            if ai_lo and surf in ai_lo:
                where.append("AI修正")
            if rd and (include_short_reading or len(rd) >= 3) and rd in reading:
                where.append("読み")
            if where:
                results[label].append(
                    AuditHit(
                        word=label,
                        matched_in=tuple(where),
                        utterance_id=r["id"],
                        video_id=r["video_id"],
                        upload_date=r["upload_date"],
                        title=r["title"],
                        start_ms=r["start_ms"],
                        text_raw=r["text_raw"],
                        text=r["text"],
                        text_ai=r["text_ai"],
                    )
                )
    return results


def render_report(results: dict[str, list[AuditHit]], *, max_per_word: int = 50) -> str:
    total_hits = sum(len(v) for v in results.values())
    lines = [
        "# 字幕監査レポート（誤認識・要注意語句スキャン）",
        "",
        f"- 対象語句: {len(results)} 語 / 合計ヒット: {total_hits} 件",
        "- 対処の目安:",
        "  - **自動字幕の誤認識** → 手元の `azkims serve` で「✎ 直す」（`data/manual_fixes.jsonl` に保存）",
        "  - **特定区間を検索から外す** → `data/muted_ranges.tsv` に `video_id<TAB>開始<TAB>終わり` を追記して `azkims build`",
        "  - **配信丸ごと外す** → `data/muted_ranges.tsv` に `video_id` のみ追記して `azkims build`",
        "",
        "## サマリー",
        "",
        "| 語句 | 件数 |",
        "|---|---:|",
    ]
    for word, hits in sorted(results.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        lines.append(f"| {word} | {len(hits)} |")
    lines.append("")

    for word, hits in results.items():
        if not hits:
            continue
        lines.append(f"## {word}（{len(hits)} 件）")
        lines.append("")
        shown = hits[:max_per_word]
        for h in shown:
            display = h.text_ai or h.text
            where = "/".join(h.matched_in)
            lines.append(
                f"- `u{h.utterance_id}` [{h.upload_date or '????-??-??'} {h.timestamp}]({h.url}) "
                f"`{where}` — {display}"
            )
            if h.text_raw != display:
                lines.append(f"  - 原文: {h.text_raw}")
            lines.append(f"  - 配信: `{h.video_id}` {h.title}")
        if len(hits) > max_per_word:
            lines.append(f"- … ほか {len(hits) - max_per_word} 件（`--max-per-word` で上限変更可）")
        lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description="ローカル DB から要注意語句・誤認識を一括スキャンする")
    p.add_argument("words", nargs="*", help="直接指定する語句（省略時は --file のファイルを読む）")
    p.add_argument("--config", type=Path, help="config.toml のパス")
    p.add_argument(
        "-f",
        "--file",
        dest="words_file",
        type=Path,
        help="語句一覧ファイル（既定: data/blocked_queries.txt）",
    )
    p.add_argument("--out", type=Path, help="出力 Markdown パス（既定: output/audit_report.md）")
    p.add_argument("--max-per-word", type=int, default=50, help="1 語あたりの表示上限")
    p.add_argument(
        "--include-short-reading",
        action="store_true",
        help="2 文字以下の語句でも読みの部分一致を含める",
    )
    args = p.parse_args(argv)

    cfg = load_config(args.config)
    words = list(args.words)
    if not words:
        words_path = args.words_file or moderation.blocked_queries_path(cfg.data_dir)
        if not words_path.exists():
            print(
                f"語句ファイルが見つかりません: {words_path}\n"
                "1 行 1 語で作成するか、引数で語句を指定してください。",
                file=sys.stderr,
            )
            return 1
        words = moderation.parse_blocked_words_text(words_path.read_text(encoding="utf-8"))
    if not words:
        print("スキャン対象の語句が空です。", file=sys.stderr)
        return 1
    if not cfg.db_path.exists():
        print(f"DB が見つかりません: {cfg.db_path}", file=sys.stderr)
        return 1

    converter = ReadingConverter(load_dictionary(cfg.dictionary_dir))
    with closing(sqlite3.connect(f"file:{cfg.db_path}?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        results = scan_db(
            conn,
            words,
            converter,
            include_short_reading=args.include_short_reading,
        )

    out = args.out or (cfg.output_dir / "audit_report.md")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_report(results, max_per_word=args.max_per_word), encoding="utf-8")
    total = sum(len(v) for v in results.values())
    print(f"{len(results)} words, {total} hits -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
