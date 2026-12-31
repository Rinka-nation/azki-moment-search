"""ローカル whisper.cpp（OpenBLAS + Silero VAD + 固有名詞プロンプト）で字幕比較実験を行う。

本番データ（data/whisper/out/・data/azkims.sqlite）には一切触れず、
data/whisper_exp/out/ にのみ結果を出力し、文字起こし完了後に音声ファイルを必ず削除する。

使い方:
    .venv/Scripts/python tools/whisper/local_exp.py 3XASCt7gbRg --duration 1100
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

import imageio_ffmpeg

from azkims.dictionary import game_key, load_dictionary
from azkims.llmfix import apply_fixes, load_fixes, member_names, official_names

EXP_DIR = ROOT / "data" / "whisper_exp"
AUDIO_DIR = ROOT / "data" / "whisper" / "audio"
WHISPER_CLI = EXP_DIR / "bin" / "Release" / "whisper-cli.exe"
VAD_MODEL = EXP_DIR / "models" / "ggml-silero-v5.1.2.bin"

MODELS = [
    ("large-v3-turbo-q5_0", EXP_DIR / "models" / "ggml-large-v3-turbo-q5_0.bin"),
    ("kotoba-whisper-v2.0-q5_0", EXP_DIR / "models" / "ggml-kotoba-whisper-v2.0-q5_0.bin"),
]

HALLUCINATIONS = {
    "ご視聴ありがとうございました",
    "ご視聴ありがとうございます",
    "チャンネル登録よろしくお願いします",
    "チャンネル登録お願いします",
    "最後までご視聴いただきありがとうございました",
}


def _norm(text: str) -> str:
    return re.sub(r"[\s。、!?！？.…・]", "", text)


def _fmt_sec(sec: int) -> str:
    return f"{sec // 60}:{sec % 60:02d}"


def _build_initial_prompt(conn: sqlite3.Connection, vid: str, title: str) -> str:
    """Whisper の --prompt に渡す短い固有名詞ヒント（224 トークン以内に収まる量）。"""
    dictionary = load_dictionary(ROOT / "config" / "dictionary")
    ctx = dictionary.title_context(title)
    gkeys = {game_key(g) for g in dictionary.games}
    terms: list[str] = ["AZKi", "あずきち", "ホロライブ", "開拓者"]
    # タイトルに出てくる辞書語・コラボ相手
    for m in dictionary.find(title, include_games=True):
        if m.term.canonical not in terms:
            terms.append(m.term.canonical)
    # この配信で頻出する辞書語
    rows = conn.execute(
        "SELECT text FROM utterances WHERE video_id = ? AND text_kept IS NULL", (vid,)
    ).fetchall()
    counts: dict[str, int] = {}
    for (t,) in rows:
        for m in dictionary.find(t, include_games=True):
            c = m.term.canonical
            counts[c] = counts.get(c, 0) + 1
    for w, _ in sorted(counts.items(), key=lambda kv: -kv[1])[:12]:
        if w not in terms:
            terms.append(w)
    # この配信のタイムスタンプ語彙から上位の固有名詞を少数追加
    word_re = re.compile(r"[A-Za-z][A-Za-z0-9]*[ァ-ヺー一-龯]+|[ァ-ヺー・]{3,}")
    ts_counts: dict[str, int] = {}
    for (t,) in conn.execute("SELECT text FROM ts_entries WHERE video_id = ?", (vid,)):
        for w in word_re.findall(t):
            w = w.strip("・")
            if len(w) >= 3:
                ts_counts[w] = ts_counts.get(w, 0) + 1
    # ゲームシリーズ語彙からも補完
    matched_games = ctx & gkeys
    if len(matched_games) == 1:
        g = next(iter(matched_games))
        for t in dictionary.terms:
            if t.game and game_key(t.game) == g and t.canonical not in terms:
                terms.append(t.canonical)
                if len(terms) >= 28:
                    break
    for w, _ in sorted(ts_counts.items(), key=lambda kv: -kv[1])[:12]:
        if w not in terms:
            terms.append(w)
    return "配信タイトル: " + title + "。用語: " + "、".join(terms[:35]) + "。"


def _to_wav(src: Path, dst: Path, duration: int | None) -> float:
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    cmd = [ffmpeg, "-y", "-nostdin", "-i", str(src)]
    if duration:
        cmd += ["-t", str(duration)]
    cmd += ["-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(dst)]
    subprocess.run(cmd, check=True, capture_output=True)
    # WAV ヘッダ 44 bytes、16kHz * 2 bytes/sample = 32000 bytes/sec
    return max(0.0, (dst.stat().st_size - 44) / 32000.0)


def _run_whisper(
    wav_path: Path,
    model_name: str,
    model_path: Path,
    out_prefix: Path,
    prompt: str,
    threads: int,
    audio_sec: float,
) -> dict:
    cmd = [
        str(WHISPER_CLI),
        "-m", str(model_path),
        "-f", str(wav_path),
        "-l", "ja",
        "-t", str(threads),
        "-mc", "0",
        "-et", "2.4",
        "-lpt", "-1.0",
        "-nth", "0.6",
        "--prompt", prompt,
        "--carry-initial-prompt",
        "-oj",
        "-of", str(out_prefix),
    ]
    if VAD_MODEL.exists():
        cmd += [
            "--vad",
            "-vm", str(VAD_MODEL),
            "-vsd", "400",
            "-vp", "200",
        ]
    t0 = time.perf_counter()
    proc = subprocess.run(cmd, check=False, capture_output=True, text=True, encoding="utf-8", errors="replace")
    dt = time.perf_counter() - t0
    if proc.returncode != 0:
        raise RuntimeError(f"whisper-cli failed ({model_name}): {proc.stderr[-500:]}")
    raw_json = Path(f"{out_prefix}.json")
    data = json.loads(raw_json.read_text(encoding="utf-8"))
    segments: list[dict] = []
    dropped: list[dict] = []
    for item in data.get("transcription", []):
        off = item.get("offsets") or {}
        s_ms = int(off.get("from", 0))
        e_ms = int(off.get("to", s_ms))
        text = str(item.get("text") or "").strip()
        if not _norm(text):
            continue
        row = {"start_ms": s_ms, "end_ms": e_ms, "text": text}
        if _norm(text) in {_norm(h) for h in HALLUCINATIONS}:
            dropped.append(row)
        else:
            segments.append(row)
    res = {
        "model": model_name,
        "engine": "whisper.cpp-openblas+silero-vad",
        "sec": round(dt, 1),
        "audio_sec": round(audio_sec, 1),
        "rtf_speed": round(audio_sec / max(dt, 0.1), 2),
        "prompt": prompt,
        "segments": segments,
        "dropped": dropped,
    }
    raw_json.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    return res


def _whisper_window(segments: list[dict], ms: int, half_window_ms: int = 8000) -> str:
    hits = [
        s["text"]
        for s in segments
        if s["end_ms"] >= ms - half_window_ms and s["start_ms"] <= ms + half_window_ms
    ]
    return " ".join(hits) if hits else "（該当なし）"


def _load_gemma4_v4(vid: str) -> dict[int, list[tuple[str, str]]]:
    """隔離済みの Gemma 4 v4 実験出力があれば読み込む。"""
    exp_g4 = ROOT / "data" / "llm_exp" / "gemma4"
    out_dir = exp_g4 / "out_v4_gated"
    man = exp_g4 / "manifest.jsonl"
    result: dict[int, list[tuple[str, str]]] = {}
    if not out_dir.exists() or not man.exists():
        return result
    for line in man.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        m = json.loads(line)
        if m["video_id"] != vid:
            continue
        p = out_dir / f"{m['name']}.jsonl"
        if not p.exists():
            continue
        starts = m["start_ms"]
        for row_s in p.read_text(encoding="utf-8").splitlines():
            if not row_s.strip():
                continue
            r = json.loads(row_s)
            n = r["n"]
            if 1 <= n <= len(starts):
                result.setdefault(starts[n - 1], []).append((r["wrong"], r["fix"]))
    return result


def generate_report(vid: str, results: list[dict], duration: int | None) -> Path:
    dictionary = load_dictionary(ROOT / "config" / "dictionary")
    names = official_names(dictionary.terms)
    members = member_names(dictionary.terms)
    haiku_all, _ = load_fixes(ROOT / "data" / "llm", names, members)
    gemma4_by_ms = _load_gemma4_v4(vid)

    max_ms = (duration * 1000) if duration else 10**9
    with closing(sqlite3.connect(f"file:{ROOT / 'data' / 'azkims.sqlite'}?mode=ro", uri=True)) as conn:
        title = conn.execute("SELECT title FROM streams WHERE video_id = ?", (vid,)).fetchone()[0]
        utts = conn.execute(
            "SELECT start_ms, text_raw, text, COALESCE(text_ai, text) "
            "FROM utterances WHERE video_id = ? AND text_kept IS NULL AND start_ms <= ? "
            "ORDER BY start_ms",
            (vid, max_ms),
        ).fetchall()

    lines = [
        f"# ローカル Whisper 比較レポート: `{vid}` — {title}",
        "",
        "※実験出力は `data/whisper_exp/out/` に隔離され、音声ファイルは処理完了後に削除済みです（本番 DB には未反映）。",
        "",
        "## 実行サマリー",
        "",
        f"- 対象範囲: 0:00 〜 {_fmt_sec(int(results[0]['audio_sec']))}（YouTube 字幕 {len(utts)} 発言）",
    ]
    for r in results:
        chars = sum(len(s["text"]) for s in r["segments"])
        lines.append(
            f"- **Whisper `{r['model']}`**: {r['sec']} 秒（実時間の **{r['rtf_speed']} 倍速**）、"
            f"{len(r['segments'])} 区切り（除外 {len(r['dropped'])}）、{chars:,} 文字"
        )
    lines += ["", f"- 使用した固有名詞プロンプト: `{results[0]['prompt']}`", ""]

    # Section 1: Haiku または Gemma 4 が誤認識を検出した発言での 5 者直接比較
    haiku_in_scope = {
        ms: pairs for (v, ms), pairs in haiku_all.items() if v == vid and ms <= max_ms
    }
    utt_by_ms = {ms: (raw, dic, ai) for ms, raw, dic, ai in utts}
    spot_ms = sorted(set(haiku_in_scope) | set(gemma4_by_ms))
    if spot_ms:
        lines += [
            "## 1. 誤認識ポイント直接比較（YouTube 原文 vs Haiku vs Gemma 4 vs Whisper）",
            "",
            "Haiku または Gemma 4 が誤認識と判定した箇所で、各モデルがどう書き起こしたかを並べています。",
            "",
        ]
        for ms in spot_ms:
            if ms not in utt_by_ms:
                continue
            raw, dic, ai = utt_by_ms[ms]
            ts = _fmt_sec(ms // 1000)
            url = f"https://www.youtube.com/watch?v={vid}&t={ms // 1000}s"
            lines.append(f"### [{ts}]({url})")
            lines.append(f"- **YouTube 原文**: {raw}")
            if ms in haiku_in_scope:
                h_desc = " / ".join(f"`{w}`→`{x}`" for w, x in haiku_in_scope[ms])
                lines.append(f"- **Haiku AI修正**: {ai} （{h_desc}）")
            if ms in gemma4_by_ms:
                g_txt = apply_fixes(dic, gemma4_by_ms[ms]) or dic
                g_desc = " / ".join(f"`{w}`→`{x}`" for w, x in gemma4_by_ms[ms])
                lines.append(f"- **Gemma 4 v4**: {g_txt} （{g_desc}）")
            for r in results:
                lines.append(f"- **Whisper `{r['model']}`**: {_whisper_window(r['segments'], ms)}")
            lines.append("")

    # Section 2: 60 秒ごとの並列比較
    lines += [
        "## 2. 60 秒ごとの時系列比較",
        "",
    ]

    def _bucket(pairs: list[tuple[int, str]]) -> dict[int, list[str]]:
        out: dict[int, list[str]] = {}
        for m_s, t in pairs:
            out.setdefault(m_s // 60000, []).append(t)
        return out

    cols = {
        "YouTube 原文": _bucket([(ms, raw) for ms, raw, _, _ in utts]),
        "YouTube＋辞書・AI修正": _bucket([(ms, ai) for ms, _, _, ai in utts]),
    }
    for r in results:
        cols[f"Whisper `{r['model']}`"] = _bucket([(s["start_ms"], s["text"]) for s in r["segments"]])

    last_min = max((max(c) for c in cols.values() if c), default=0)
    for b in range(last_min + 1):
        if not any(b in c for c in cols.values()):
            continue
        t = b * 60
        lines.append(f"### [{t // 60}:{t % 60:02d}](https://www.youtube.com/watch?v={vid}&t={t}s)")
        for name, c in cols.items():
            lines.append(f"- **{name}**: {' '.join(c.get(b, [])) or '（なし）'}")
        lines.append("")

    out_md = ROOT / "output" / f"whisper_exp_{vid}.md"
    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_md.write_text("\n".join(lines), encoding="utf-8")
    return out_md


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description="ローカル whisper.cpp で字幕比較実験を行う")
    p.add_argument("video_id")
    p.add_argument("--duration", type=int, default=1100, help="先頭から処理する秒数（0 なら全編）")
    p.add_argument("--threads", type=int, default=8)
    p.add_argument("--keep-audio", action="store_true", help="テスト用: 音声を残す（既定は必ず削除）")
    args = p.parse_args()

    src_list = sorted(AUDIO_DIR.glob(f"{args.video_id}.*"))
    src_list = [x for x in src_list if x.suffix.lower() != ".wav"]
    if not src_list:
        raise SystemExit(f"音声が見つかりません: {AUDIO_DIR / args.video_id}.*")
    src_audio = src_list[0]
    wav_path = AUDIO_DIR / f"{args.video_id}.tmp16k.wav"

    with closing(sqlite3.connect(f"file:{ROOT / 'data' / 'azkims.sqlite'}?mode=ro", uri=True)) as conn:
        title = conn.execute(
            "SELECT title FROM streams WHERE video_id = ?", (args.video_id,)
        ).fetchone()[0]
        prompt = _build_initial_prompt(conn, args.video_id, title)

    (EXP_DIR / "out").mkdir(parents=True, exist_ok=True)
    results: list[dict] = []
    try:
        dur = args.duration if args.duration > 0 else None
        audio_sec = _to_wav(src_audio, wav_path, dur)
        print(f"prepared wav: {audio_sec:.1f}s ({wav_path.name})", flush=True)
        for model_name, model_path in MODELS:
            if not model_path.exists():
                print(f"skip missing model: {model_path}", flush=True)
                continue
            prefix = EXP_DIR / "out" / f"{args.video_id}.{model_name}"
            res = _run_whisper(
                wav_path, model_name, model_path, prefix, prompt, args.threads, audio_sec
            )
            results.append(res)
            print(
                f"{model_name:26s} {res['sec']:5.1f}s ({res['rtf_speed']:4.1f}x) "
                f"segs={len(res['segments'])} dropped={len(res['dropped'])}",
                flush=True,
            )
    finally:
        if wav_path.exists():
            wav_path.unlink()
        if not args.keep_audio and src_audio.exists():
            src_audio.unlink()
            print(f"deleted audio per AGENTS.md: {src_audio.name}", flush=True)

    if results:
        out_md = generate_report(args.video_id, results, dur)
        print(f"wrote {out_md}", flush=True)


if __name__ == "__main__":
    main()
