"""Gemma 4 実験出力（data/llm_exp/gemma4/）を検査し、Haiku との比較＋修正一覧レポートを出力する。

使い方:
    .venv/Scripts/python tools/llm/gemma4/evaluate.py
    .venv/Scripts/python tools/llm/gemma4/evaluate.py --out-subdir out_thinking --report output/gemma4_thinking_report.md
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from azkims.dictionary import load_dictionary
from azkims.llmfix import apply_fixes, load_fixes, member_names, official_names

EXP_DIR = ROOT / "data" / "llm_exp" / "gemma4"
WHISPER_EXP_DIR = ROOT / "data" / "whisper_exp" / "out"
LINE_RE = re.compile(r"^(\d+)\t([^\t]*)\t(.*)$", re.MULTILINE)


def _load_whisper_segments(vid: str) -> list[dict]:
    p = WHISPER_EXP_DIR / f"{vid}.large-v3-turbo-q5_0.json"
    if not p.exists():
        return []
    return json.loads(p.read_text(encoding="utf-8")).get("segments", [])


def _whisper_snippet(segments: list[dict], ms: int, half_window_ms: int = 5000) -> str:
    hits = [
        s["text"]
        for s in segments
        if s["end_ms"] >= ms - half_window_ms and s["start_ms"] <= ms + half_window_ms
    ]
    return " ".join(hits)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description="Gemma 4 実験出力の評価レポートを作成する")
    p.add_argument("--out-subdir", default="out")
    p.add_argument("--report", default=str(ROOT / "output" / "gemma4_pilot_report.md"))
    args = p.parse_args()

    manifest_path = EXP_DIR / "manifest.jsonl"
    if not manifest_path.exists():
        raise SystemExit(f"manifest がありません: {manifest_path}")

    dictionary = load_dictionary(ROOT / "config" / "dictionary")
    names = official_names(dictionary.terms)
    members = member_names(dictionary.terms)
    haiku_fixes, _ = load_fixes(ROOT / "data" / "llm", names, members)

    latest_log: dict[str, dict] = {}
    for cand in (EXP_DIR / f"run_log_{args.out_subdir}.jsonl", EXP_DIR / "run_log.jsonl"):
        if cand.exists():
            for line in cand.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    r = json.loads(line)
                    latest_log[r["name"]] = r
            break

    out_dir = EXP_DIR / args.out_subdir
    by_video: dict[str, list[dict]] = defaultdict(list)
    for line in manifest_path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            m = json.loads(line)
            if (out_dir / f"{m['name']}.jsonl").exists():
                by_video[m["video_id"]].append(m)

    lines = [
        f"# ローカル Gemma 4 字幕 AI 修正 実験レポート（`{args.out_subdir}`）",
        "",
        "※本レポートの修正案は `data/llm_exp/gemma4/` に隔離されており、本番 DB や `azkims build` には一切反映されていません。",
        "",
    ]

    total_sec = 0.0
    total_kept = 0
    total_dropped = 0
    summary_rows: list[str] = []
    detail_sections: list[str] = []

    for vid, chunks in by_video.items():
        title = chunks[0]["title"]
        upload_date = chunks[0]["upload_date"]
        vid_kept = 0
        vid_dropped = 0
        vid_sec = 0.0
        gemma_by_ms: dict[int, list[dict]] = defaultdict(list)
        utts_by_ms: dict[int, tuple[str, str]] = {}
        chunk_ms_set: set[int] = set()

        for m in chunks:
            log = latest_log.get(m["name"], {})
            vid_sec += float(log.get("sec") or 0)
            vid_dropped += sum((log.get("dropped") or {}).values())
            in_text = (EXP_DIR / "in" / f"{m['name']}.txt").read_text(encoding="utf-8")
            utts = {int(mt[1]): (mt[2], mt[3]) for mt in LINE_RE.finditer(in_text)}
            starts = m["start_ms"]
            for idx, ms in enumerate(starts, 1):
                chunk_ms_set.add(ms)
                if idx in utts:
                    ts_s, txt_s = utts[idx]
                    if ms in utts_by_ms:
                        prev_ts, prev_txt = utts_by_ms[ms]
                        utts_by_ms[ms] = (prev_ts, f"{prev_txt} / {txt_s}")
                    else:
                        utts_by_ms[ms] = (ts_s, txt_s)
            out_path = out_dir / f"{m['name']}.jsonl"
            for row_s in out_path.read_text(encoding="utf-8").splitlines():
                if not row_s.strip():
                    continue
                r = json.loads(row_s)
                n = r["n"]
                if 1 <= n <= len(starts):
                    ms = starts[n - 1]
                    gemma_by_ms[ms].append(r)
                    vid_kept += 1

        haiku_in_scope = {
            ms: pairs for (v, ms), pairs in haiku_fixes.items() if v == vid and ms in chunk_ms_set
        }
        total_sec += vid_sec
        total_kept += vid_kept
        total_dropped += vid_dropped
        haiku_col = str(sum(len(v) for v in haiku_in_scope.values())) if haiku_in_scope else "（未処理）"
        summary_rows.append(
            f"| `{vid}` | {upload_date} | {len(chunks)} | {vid_sec:.1f}s | {vid_kept} | {vid_dropped} | {haiku_col} | {title[:42]} |"
        )

        sec_lines = [f"## `{vid}` {upload_date} — {title}", ""]
        whisper_segs = _load_whisper_segments(vid)
        if haiku_in_scope:
            both = sorted(set(gemma_by_ms) & set(haiku_in_scope))
            only_g = sorted(set(gemma_by_ms) - set(haiku_in_scope))
            only_h = sorted(set(haiku_in_scope) - set(gemma_by_ms))
            sec_lines.append(
                f"- **Haiku との比較（対象 {len(chunks)} チャンク）**: 共通発言 {len(both)} 件 / Gemma 4 のみ {len(only_g)} 件 / Haiku のみ {len(only_h)} 件"
            )
            sec_lines.append("")

        # 「修正前→修正後 [時刻](YouTubeリンク)」で 1 行ずつまとめる
        summary_lines: list[str] = []
        for ms in sorted(gemma_by_ms):
            ts_str = utts_by_ms.get(ms, (f"{ms // 60000}:{ms // 1000 % 60:02d}", ""))[0]
            url = f"https://www.youtube.com/watch?v={vid}&t={ms // 1000}s"
            for r in gemma_by_ms[ms]:
                summary_lines.append(f"- {r['wrong']}→{r['fix']} [{ts_str}]({url})")
        if summary_lines:
            sec_lines.append("### 修正一覧（修正前→修正後 リンク）")
            sec_lines.extend(summary_lines)
            sec_lines.append("")

        all_ms = sorted(set(gemma_by_ms) | set(haiku_in_scope))
        for ms in all_ms:
            ts_str, raw_txt = utts_by_ms.get(ms, (f"{ms // 60000}:{ms // 1000 % 60:02d}", ""))
            url = f"https://www.youtube.com/watch?v={vid}&t={ms // 1000}s"
            g_list = gemma_by_ms.get(ms, [])
            h_list = haiku_in_scope.get(ms, [])
            tag = (
                "両方"
                if g_list and h_list
                else ("Gemma4のみ" if g_list else "Haikuのみ")
            )
            sec_lines.append(f"- [{ts_str}]({url}) `{tag}` 原文: {raw_txt}")
            if g_list:
                pairs = [(r["wrong"], r["fix"]) for r in g_list]
                after = apply_fixes(raw_txt, pairs) or raw_txt
                desc = " / ".join(
                    f"`{r['wrong']}`→`{r['fix']}` ({r.get('confidence')}: {r.get('reason')})"
                    for r in g_list
                )
                sec_lines.append(f"  - **Gemma 4**: {desc}")
                if after != raw_txt:
                    sec_lines.append(f"    - 適用後: {after}")
            if h_list:
                desc_h = " / ".join(f"`{w}`→`{x}`" for w, x in h_list)
                sec_lines.append(f"  - **Haiku**: {desc_h}")
            if whisper_segs:
                ws = _whisper_snippet(whisper_segs, ms)
                if ws:
                    sec_lines.append(f"  - **Whisper 音声参考**: {ws}")
        sec_lines.append("")
        detail_sections.append("\n".join(sec_lines))

    lines += [
        "## サマリー",
        "",
        f"- 合計処理時間: {total_sec:.1f} 秒 / 採用候補: {total_kept} 件 / 自動除外: {total_dropped} 件",
        "",
        "| video_id | 日付 | チャンク | 時間 | Gemma4採用 | 自動除外 | Haiku件数 | タイトル |",
        "|---|---|---:|---:|---:|---:|---:|---|",
        *summary_rows,
        "",
        *detail_sections,
    ]
    out_md = Path(args.report)
    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_md.write_text("\n".join(lines), encoding="utf-8")
    print(f"wrote {out_md} (kept={total_kept}, dropped={total_dropped}, sec={total_sec:.1f}s)")


if __name__ == "__main__":
    main()
