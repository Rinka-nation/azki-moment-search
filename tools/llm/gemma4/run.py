"""ローカル Gemma 4 サーバー（OpenAI 互換 API）で字幕 AI 修正を実験実行する。

本番データ（data/llm/）には一切触れず、data/llm_exp/gemma4/ のみ読み書きする。
`response_format` の JSON Schema 制約を使って形式崩れを防ぎ、配信共通ヘッダを
system メッセージ側に載せて同一配信チャンク間の KV キャッシュを最大化する。

使い方:
    .venv/Scripts/python tools/llm/gemma4/run.py --limit 6 --force
    .venv/Scripts/python tools/llm/gemma4/run.py --limit 6 --thinking --out-subdir out_thinking --force
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from azkims import manualfix
from azkims.dictionary import load_dictionary
from azkims.llmfix import member_names, normalize_names, official_names, swaps_member

EXP_DIR = ROOT / "data" / "llm_exp" / "gemma4"
DEFAULT_URL = "http://127.0.0.1:18082/v1/chat/completions"
DEFAULT_MODEL = "gemma-4-26b-a4b-heretic"
LINE_RE = re.compile(r"^(\d+)\t[^\t]*\t(.*)$", re.MULTILINE)
CHUNK_SEP = "\n=== CHUNK ===\n"

RESPONSE_SCHEMA = {
    "type": "json_schema",
    "json_schema": {
        "name": "subtitle_fixes",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "fixes": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "n": {"type": "integer"},
                            "n_end": {"type": "integer"},
                            "wrong": {"type": "string"},
                            "fix": {"type": "string"},
                            "confidence": {"type": "string", "enum": ["high", "medium"]},
                            "reason": {"type": "string"},
                        },
                        "required": ["n", "n_end", "wrong", "fix", "confidence", "reason"],
                        "additionalProperties": False,
                    },
                }
            },
            "required": ["fixes"],
            "additionalProperties": False,
        },
    },
}

BASE_SYSTEM = """あなたは YouTube 自動字幕（VTuber「AZKi」の配信）の明らかな音声誤認識だけをピンポイントで直す校正者です。

## 最重要方針（憶測禁止・誤補正は未補正より悪い）
元の音声は聞けません。テキストから **100% 近い確信で「この単語の聞き間違い」と断定できるものだけ** を出してください。
少しでも迷うもの、音声を聞かないと分からない推測、文の補完は **絶対に出さないでください**（120 発言あたり 0〜8 件の厳選が理想です）。

## 厳守ルール
1. **1 修正 = 1 単語・短い固有名詞だけ（最大 10 文字程度）**:
   - 文や節をまとめて書き換えないこと。同じ発言に 2 箇所誤認識があれば、必ず 2 件の別オブジェクトに分けること。
   - 句読点・感嘆符（`、` `。` `！` `？`）を足したり削ったりしないこと。
2. **発音（読み）が極めて近い語にのみ直す**:
   - **漢字の同音誤変換（最重要・取りこぼし注意）**: 文字列としては普通の熟語でも、前後の話題に明らかに噛み合わない同音漢字は積極的に直す（例: `演数率`→`円周率`、`整理生当`→`整理整頓`、`全てを量がする`→`全てを凌駕する`、`感染道路`→`幹線道路`、`88局`→`88曲`）。
   - **固有名詞・ゲーム用語・コラボ相手名の明らかな音崩れ**: （例: `フロックス`→`holoX`、`文教`→`分岐`、`ゴルさん`→`ござるさん`、`デタベース`→`データベース`）。数字の英語読み誤認（例: `3`＝スリー→釣り）も文脈から明らかなら直してよい。
   - **絶対にしないこと**:
     - 原文に無い語や主語を想像で足す補完（例: 動詞の後ろに名詞を補う、先頭に人名を足す）。
     - 元から日本語として意味が通る語を別の語に言い換える（話し言葉や比喩表現を勝手に書き換えない）。
     - 敬称（先輩・さん・ちゃん・たん等）を消したり別の敬称に変えたりする。
     - 音声を聞かないと確定できない崩れた文字列への当てずっぽう（複数解釈があり得るものは放置する）。
     - 正しい愛称（例: `あずちゃん`）や話し言葉の繰り返し・言い直しをいじる。
     - 単なる表記ゆれ（カタカナ↔ひらがな、中点の有無、句読点の追加）。
3. **用語集・タイムスタンプ語彙の表記を厳守する**:
   - 用語集やタイムスタンプ語彙に載っている正式表記を一字一句そのまま使うこと。
   - `CTX` 行は参考文脈なので修正対象外。番号 `1..N` のみ対象。
4. **出力**:
   - `"n"` は対象発言の行番号（整数）、`"n_end"` は**通常 `"n"` と同じ番号**にする（チャンクの最終行番号を入れないこと。2 発言にまたがる誤認識のときだけ `n + 1` にする）。
   - `"wrong"` は対象発言に一字一句そのまま存在する部分文字列にする。
   - `"reason"` は 15〜25 文字以内で簡潔に。
   - 確信が持てるものだけ `"confidence": "high"` で出力する。該当が無ければ `{"fixes": []}`。
"""


def _build_few_shot() -> str:
    """data/manual_fixes.jsonl から代表的な手動修正例を少数だけ抜粋する。"""
    mf_path = manualfix.path_for(ROOT / "data")
    if not mf_path.exists():
        return ""
    fixes = list(manualfix.load(mf_path).values())
    chosen = [f for f in fixes if f.note][:3] + [f for f in fixes if not f.note][:3]
    if not chosen:
        return ""
    lines = ["\n## 作者による手動修正の好例（この粒度・発音重視の方針にならうこと）"]
    for f in chosen[:6]:
        note = f"（{f.note}）" if f.note else ""
        lines.append(f"- 誤: {f.raw}\n  正: {f.text}{note}")
    return "\n".join(lines) + "\n"


def call_gemma4(
    system_prompt: str,
    user_text: str,
    *,
    url: str,
    model: str,
    temperature: float = 0.1,
    max_tokens: int = 2048,
    thinking: bool = False,
    timeout: int = 300,
) -> tuple[str, str, dict]:
    payload: dict = {
        "model": model,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "cache_prompt": True,
        "id_slot": 0,
        "response_format": RESPONSE_SCHEMA,
        "chat_template_kwargs": {"enable_thinking": thinking},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_text},
        ],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    choice = data["choices"][0]
    msg = choice["message"]
    usage = dict(data.get("usage") or {})
    usage["finish_reason"] = choice.get("finish_reason")
    return msg.get("content") or "", msg.get("reasoning_content") or "", usage


def _extract_items(raw_content: str) -> tuple[list[dict], int]:
    """JSON Schema 形式 `{"fixes": [...]}` またはフォールバック JSONL を読み取る。"""
    text = raw_content.strip()
    if not text:
        return [], 0
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict) and isinstance(parsed.get("fixes"), list):
            return [x for x in parsed["fixes"] if isinstance(x, dict)], 0
        if isinstance(parsed, list):
            return [x for x in parsed if isinstance(x, dict)], 0
    except json.JSONDecodeError:
        pass
    items: list[dict] = []
    bad = 0
    for line in text.splitlines():
        s = line.strip().strip("`")
        if not s.startswith("{"):
            continue
        try:
            r = json.loads(s)
        except json.JSONDecodeError:
            bad += 1
            continue
        if isinstance(r, dict):
            items.append(r)
        else:
            bad += 1
    return items, bad


def parse_and_validate(
    raw_content: str,
    utts: dict[int, str],
    names: dict[str, tuple[str, str]],
    members: dict[str, str],
) -> tuple[list[dict], dict[str, int]]:
    rows: list[dict] = []
    dropped: dict[str, int] = {}

    def drop(reason: str) -> None:
        dropped[reason] = dropped.get(reason, 0) + 1

    items, bad_json = _extract_items(raw_content)
    for _ in range(bad_json):
        drop("JSON でない")

    seen: set[tuple[int, int, str]] = set()
    for r in items:
        n = r.get("n")
        n_end = r.get("n_end") if r.get("n_end") is not None else n
        if (
            not isinstance(n, int)
            or isinstance(n, bool)
            or not isinstance(n_end, int)
            or isinstance(n_end, bool)
            or n not in utts
        ):
            drop("番号が不正")
            continue
        wrong, fix = r.get("wrong"), r.get("fix")
        if not isinstance(wrong, str) or not isinstance(fix, str):
            drop("wrong/fix が文字列でない")
            continue
        wrong = wrong.replace("\n", "").strip()
        fix = fix.replace("\n", "").strip()
        if not wrong or not fix or wrong == fix:
            drop("空または変化なし")
            continue
        if len(wrong) < 2:
            drop("wrong が短すぎる")
            continue

        # n_end の異常値（例: チャンク末尾番号 104 を全件に入れてしまうケース）を安全に復元する
        if n_end < n or n_end - n > 3:
            if wrong in utts.get(n, ""):
                n_end = n
            elif (n + 1) in utts and wrong in (utts[n] + utts[n + 1]):
                n_end = n + 1
            else:
                drop("番号が不正")
                continue

        src = "".join(utts.get(i, "") for i in range(n, n_end + 1))
        if wrong not in src:
            # 1 行だけ番号ズレしたケースは前後 ±1 行に一意一致するときだけ復元
            cands = [k for k in (n - 1, n + 1) if k in utts and wrong in utts[k]]
            if len(cands) == 1:
                n = n_end = cands[0]
                src = utts[n]
            else:
                drop("wrong が原文に無い")
                continue
        elif n_end > n and wrong in utts.get(n, ""):
            # 1 行内に収まっているのに n_end が余分に広い場合も締める
            n_end = n
            src = utts[n]

        key = (n, n_end, wrong)
        if key in seen:
            drop("重複")
            continue
        if swaps_member(wrong, fix, members):
            drop("ホロメンの入れ替え")
            continue
        if len(fix) > max(len(wrong) * 2 + 4, len(wrong) + 10):
            drop("置換が長すぎる")
            continue
        seen.add(key)
        reason = str(r.get("reason") or "")
        fixed_name = normalize_names(wrong, fix, reason, names)
        rows.append(
            {
                "n": n,
                "n_end": n_end,
                "wrong": wrong,
                "fix": fixed_name,
                "reason": reason,
                "confidence": str(r.get("confidence") or "medium"),
            }
        )
    return rows, dropped


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description="ローカル Gemma 4 で実験用の字幕 AI 修正を実行する")
    p.add_argument("--limit", type=int, default=6, help="処理する最大チャンク数")
    p.add_argument("--url", default=os.environ.get("GEMMA4_URL", DEFAULT_URL))
    p.add_argument("--model", default=os.environ.get("GEMMA4_MODEL", DEFAULT_MODEL))
    p.add_argument("--temperature", type=float, default=0.1)
    p.add_argument("--max-tokens", type=int, default=0, help="0 なら通常 4096 / thinking 時 8192")
    p.add_argument("--thinking", action="store_true", help="Gemma 4 の thinking を有効にする")
    p.add_argument("--out-subdir", default="out", help="出力先サブディレクトリ（例: out, out_thinking）")
    p.add_argument("--work-dir", type=Path, default=EXP_DIR, help="作業ディレクトリ")
    p.add_argument("--videos", nargs="*", help="対象の video_id を絞る")
    p.add_argument("--force", action="store_true", help="既存の実験出力を上書きする")
    args = p.parse_args()
    work_dir = args.work_dir
    max_tokens = args.max_tokens or (8192 if args.thinking else 4096)
    video_filter = set(args.videos) if args.videos else None

    manifest_path = work_dir / "manifest.jsonl"
    if not manifest_path.exists():
        raise SystemExit(f"先に prep.py を実行してください: {manifest_path}")

    dictionary = load_dictionary(ROOT / "config" / "dictionary")
    names = official_names(dictionary.terms)
    members = member_names(dictionary.terms)
    base_system = BASE_SYSTEM + _build_few_shot()

    out_dir = work_dir / args.out_subdir
    out_dir.mkdir(parents=True, exist_ok=True)
    log_path = work_dir / f"run_log_{args.out_subdir}.jsonl"

    done = 0
    with (
        open(manifest_path, encoding="utf-8") as mf,
        open(log_path, "a", encoding="utf-8") as logf,
    ):
        for line in mf:
            if not line.strip():
                continue
            m = json.loads(line)
            if video_filter and m["video_id"] not in video_filter:
                continue
            out_file = out_dir / f"{m['name']}.jsonl"
            if out_file.exists() and not args.force:
                continue
            if done >= args.limit:
                break
            in_text = (work_dir / "in" / f"{m['name']}.txt").read_text(encoding="utf-8")
            if CHUNK_SEP in in_text:
                static_header, chunk_body = in_text.split(CHUNK_SEP, 1)
                system_prompt = base_system + "\n## 配信情報と用語集\n" + static_header
                user_text = chunk_body
            else:
                system_prompt = base_system
                user_text = in_text
            utts = {int(match[1]): match[2] for match in LINE_RE.finditer(user_text)}
            t0 = time.perf_counter()
            content, reasoning, usage = call_gemma4(
                system_prompt,
                user_text,
                url=args.url,
                model=args.model,
                temperature=args.temperature,
                max_tokens=max_tokens,
                thinking=args.thinking,
            )
            dt = time.perf_counter() - t0
            rows, dropped = parse_and_validate(content, utts, names, members)
            if not rows and not dropped and '"fixes"' not in content:
                print(f"warning: unexpected output for {m['name']}: {content[:200]}", flush=True)
            out_file.write_text(
                "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
                encoding="utf-8",
            )
            entry = {
                "name": m["name"],
                "video_id": m["video_id"],
                "model": args.model,
                "thinking": args.thinking,
                "out_subdir": args.out_subdir,
                "sec": round(dt, 2),
                "rows": len(rows),
                "dropped": dropped,
                "reasoning_chars": len(reasoning),
                "usage": usage,
            }
            logf.write(json.dumps(entry, ensure_ascii=False) + "\n")
            logf.flush()
            cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0)
            fin = usage.get("finish_reason") or "?"
            print(
                f"{m['name']}  {dt:5.1f}s  kept={len(rows):2d}  dropped={sum(dropped.values()):2d} "
                f"in={usage.get('prompt_tokens')} (cached={cached}) out={usage.get('completion_tokens')} "
                f"reason={len(reasoning)} fin={fin}",
                flush=True,
            )
            done += 1
    print(f"done {done} chunks -> {out_dir}")


if __name__ == "__main__":
    main()
