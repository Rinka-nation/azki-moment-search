"""Stage 2: Stage 1 ドラフト候補に Sudachi 音韻距離診断を添えて厳格審査＋ハードゲート適用する（v4）。

v4 の強化点:
- 「憶測で補完しない」原則に基づき、medium 確信度・長スパン・複数箇所まとめ・敬称改変・
  自己増殖・句読点追加・発音乖離大を Python ハードゲートで確定除外する。
- ドメイン語彙はゲーム辞書・コラボ名・タイムスタンプ語彙の明示セクションからのみ抽出する
  （タイムスタンプ自由文の一般語をドメイン語彙扱いして閾値が緩むのを防ぐ）。
- 辞書・タイムスタンプ語彙に読み完全一致する正式表記があれば自動正規化する（例: ラミーズ→ラミィズ）。

本番データ（data/llm/）には一切触れず、data/llm_exp/gemma4/<out-subdir>/ にのみ出力する。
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
sys.path.insert(0, str(Path(__file__).resolve().parent))

from phonetics import assess_phonetics, canonicalize_from_vocab

from azkims.dictionary import load_dictionary
from azkims.llmfix import member_names, normalize_names, official_names, swaps_member
from azkims.reading import ReadingConverter
from azkims.textnorm import fold_reading

EXP_DIR = ROOT / "data" / "llm_exp" / "gemma4"
DEFAULT_URL = "http://127.0.0.1:18082/v1/chat/completions"
DEFAULT_MODEL = "gemma-4-26b-a4b-heretic"
LINE_RE = re.compile(r"^(\d+)\t([^\t]*)\t(.*)$", re.MULTILINE)
CHUNK_SEP = "\n=== CHUNK ===\n"
BATCH_SIZE = 8

VERIFY_SCHEMA = {
    "type": "json_schema",
    "json_schema": {
        "name": "verify_fixes",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "decisions": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "idx": {"type": "integer"},
                            "check": {"type": "string"},
                            "action": {"type": "string", "enum": ["accept", "revise", "reject"]},
                            "wrong": {"type": "string"},
                            "fix": {"type": "string"},
                            "confidence": {"type": "string", "enum": ["high", "medium"]},
                            "reason": {"type": "string"},
                        },
                        "required": [
                            "idx",
                            "check",
                            "action",
                            "wrong",
                            "fix",
                            "confidence",
                            "reason",
                        ],
                        "additionalProperties": False,
                    },
                }
            },
            "required": ["decisions"],
            "additionalProperties": False,
        },
    },
}

VERIFY_SYSTEM = """あなたは YouTube 自動字幕（VTuber「AZKi」配信）の AI 修正案を**極めて厳格に**審査する校閲者です。
元の音声は聞けません。「憶測で補完しすぎない」「誤補正は未補正より悪い」を徹底し、**少しでも推測が混じる案は迷わず `reject`** してください。

## 審査基準
各候補 `idx` について次の 3 択で判定します:
- `accept`: ドラフトの `wrong`→`fix` が 1 単語レベルの最小置換で、読み・文脈ともに 100% 確実に正しい。
  - **重要**: `⚠️ 審査注意` が付いた候補はそのまま `accept` してはならない（最小の確実な 1 単語に `revise` するか `reject`）。
- `revise`: 明確な 1 単語の誤認識がそこにあるが、範囲が広すぎる・敬称が欠けている・用語集の正式表記と違う場合に、**最小限の 1 単語（10 文字以内）かつ読みが極めて近い正式表記**へ直す。
  - 複数箇所を 1 スパンにまとめている場合は、確実に断定できる 1 単語だけ残すか `reject`。
  - 敬称（先輩・さん・ちゃん等）を絶対に削らない。
- `reject`: 以下のいずれかに当てはまれば即却下（`wrong`/`fix` は空文字）:
  1. **憶測・当てずっぽう**: 崩れ方が激しく、音声を聞かないと本来の語を断定できない。
  2. **語句の勝手な補完・意訳**: 原文に無い語や主語を足している、または元から通じる語を別の語に言い換えている。
  3. **発音が遠い**: 読みの距離が大きいのに文脈やタイムスタンプから無理に当てはめている。
  4. **単なる表記ゆれ・愛称変更・句読点追加・言い直し削除**。

## 出力
すべての候補 `idx` について `{"decisions": [...]}` を返してください。
- `check` に「音声無しで断定できるか・読みが近いか・憶測補完でないか」を 30〜50 文字で書いてから `action` を決めること。
- 確信が 100% 近いものだけ `"confidence": "high"` にし、迷うものは `reject`（または `"medium"`）にすること。
- `reason` は 20 文字以内で簡潔に。
"""


def _compact_context(in_text: str) -> str:
    if CHUNK_SEP in in_text:
        static_header, chunk_body = in_text.split(CHUNK_SEP, 1)
    else:
        static_header, chunk_body = "", in_text
    head = static_header.split("## 基本用語集", 1)[0].strip()
    local = chunk_body.split("## 発言（", 1)[0].strip()
    return "\n\n".join(x for x in (head, local) if x)


def _extract_structured_vocab(ctx_header: str) -> set[str]:
    """ゲーム用語集・タイムスタンプ語彙・コラボ呼び名の明示リストからのみ語彙を抽出する。"""
    vocab: set[str] = set()
    mode = ""
    for line in ctx_header.splitlines():
        s = line.strip()
        if s.startswith("## "):
            if any(
                k in s
                for k in (
                    "このゲームの用語集",
                    "タイムスタンプ語彙",
                    "よく出る正しい言葉",
                    "コラボ相手",
                    "追加メンバー",
                )
            ):
                mode = "vocab"
            else:
                mode = ""
            continue
        if mode != "vocab" or not s:
            continue
        if s.startswith("- "):
            # "- 名前（よみ） / 呼び名・関連語: A, B, C"
            body = s[2:]
            head = body.split(" / ", 1)[0]
            name = re.sub(r"[（(][^）)]*[）)]", "", head).strip()
            if len(name) >= 2:
                vocab.add(name)
            if "呼び名・関連語:" in body:
                for w in body.split("呼び名・関連語:", 1)[1].split(","):
                    w = w.strip()
                    if len(w) >= 2:
                        vocab.add(w)
        else:
            for item in s.split(" / "):
                w = re.sub(r"[（(][^）)]*[）)]", "", item).strip()
                if len(w) >= 2:
                    vocab.add(w)
    return vocab


def _build_exact_reading_map(
    terms: set[str],
    converter: ReadingConverter,
) -> dict[str, str]:
    """読み完全一致の正式表記マップ（衝突する読みは除外して安全側にする）。"""
    by_r: dict[str, str | None] = {}
    for w in sorted(terms):
        if len(w) < 3:
            continue
        r = fold_reading(converter.reading(w))
        if len(r) < 4:
            continue
        if r not in by_r:
            by_r[r] = w
        elif by_r[r] != w:
            by_r[r] = None
    return {r: w for r, w in by_r.items() if w is not None}


def _call_verify(
    system_prompt: str,
    user_text: str,
    *,
    url: str,
    model: str,
    thinking: bool,
    max_tokens: int,
    timeout: int = 300,
) -> tuple[str, str, dict]:
    payload: dict = {
        "model": model,
        "temperature": 0.1,
        "max_tokens": max_tokens,
        "cache_prompt": True,
        "id_slot": 0,
        "response_format": VERIFY_SCHEMA,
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


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description="Stage 1 候補を音韻診断＋LLM＋厳格ゲートで審査する")
    p.add_argument("--in-subdir", default="out")
    p.add_argument("--out-subdir", default="out_verified")
    p.add_argument("--work-dir", type=Path, default=EXP_DIR, help="作業ディレクトリ")
    p.add_argument("--batch-size", type=int, default=BATCH_SIZE)
    p.add_argument("--allow-medium", action="store_true", help="confidence=medium も許容する")
    p.add_argument("--thinking", action="store_true", help="モデルの thinking を有効にする")
    p.add_argument("--max-tokens", type=int, default=4096)
    p.add_argument("--url", default=os.environ.get("GEMMA4_URL", DEFAULT_URL))
    p.add_argument("--model", default=os.environ.get("GEMMA4_MODEL", DEFAULT_MODEL))
    p.add_argument("--videos", nargs="*")
    p.add_argument("--force", action="store_true")
    args = p.parse_args()

    work_dir = args.work_dir
    video_filter = set(args.videos) if args.videos else None
    manifest_path = work_dir / "manifest.jsonl"
    if not manifest_path.exists():
        raise SystemExit(f"manifest がありません: {manifest_path}")

    dictionary = load_dictionary(ROOT / "config" / "dictionary")
    converter = ReadingConverter(dictionary)
    canon_terms = {t.canonical for t in dictionary.terms}
    names = official_names(dictionary.terms)
    members = member_names(dictionary.terms)

    in_dir = work_dir / args.in_subdir
    out_dir = work_dir / args.out_subdir
    out_dir.mkdir(parents=True, exist_ok=True)
    log_path = work_dir / f"run_log_{args.out_subdir}.jsonl"
    # 同一配信内の既出確定語彙を次チャンクの優先語彙・正規化マップへ引き継ぐ
    stream_verified_vocab: dict[str, set[str]] = {}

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
            draft_file = in_dir / f"{m['name']}.jsonl"
            out_file = out_dir / f"{m['name']}.jsonl"
            if not draft_file.exists():
                continue
            if out_file.exists() and not args.force:
                continue

            raw_drafts = [
                json.loads(row)
                for row in draft_file.read_text(encoding="utf-8").splitlines()
                if row.strip()
            ]
            if not raw_drafts:
                out_file.write_text("", encoding="utf-8")
                continue

            in_text = (work_dir / "in" / f"{m['name']}.txt").read_text(encoding="utf-8")
            ctx_header = _compact_context(in_text)
            prev_verified = stream_verified_vocab.setdefault(m["video_id"], set())
            domain_vocab = _extract_structured_vocab(ctx_header) | prev_verified
            exact_vocab = _build_exact_reading_map(canon_terms | domain_vocab, converter)
            utts = {int(mt[1]): (mt[2], mt[3]) for mt in LINE_RE.finditer(in_text)}
            extra_consensus = (
                "\n\n## この配信の前チャンクで確定済みの表記（表記ゆれを揃えること）\n"
                + " / ".join(sorted(prev_verified)[:30])
                if prev_verified
                else ""
            )
            system_prompt = VERIFY_SYSTEM + "\n## 配信コンテキスト\n" + ctx_header + extra_consensus

            kept: list[dict] = []
            dropped: dict[str, int] = {}
            total_sec = 0.0
            stats = {"pre_drop": 0, "accept": 0, "revise": 0, "reject": 0, "gate_drop": 0}
            seen: set[tuple[int, int, str]] = set()

            def drop(reason: str, _d: dict[str, int] = dropped) -> None:
                _d[reason] = _d.get(reason, 0) + 1

            drafts: list[tuple[dict, object]] = []
            for cand in raw_drafts:
                n, n_end = cand["n"], cand.get("n_end", cand["n"])
                src = "".join(utts.get(k, ("", ""))[1] for k in range(n, n_end + 1))
                pr = assess_phonetics(
                    cand["wrong"],
                    cand["fix"],
                    converter,
                    canonical_terms=canon_terms,
                    domain_vocab=domain_vocab,
                    src_utterance=src,
                )
                if pr.orthographic_only or (pr.pure_deletion and pr.verdict == "reject"):
                    stats["pre_drop"] += 1
                    drop(f"pre:{pr.reject_reason}")
                    continue
                drafts.append((cand, pr))

            for b0 in range(0, len(drafts), args.batch_size):
                batch = drafts[b0 : b0 + args.batch_size]
                blocks: list[str] = ["## 審査対象の修正候補"]
                for i, (cand, pr) in enumerate(batch, 1):
                    n, n_end = cand["n"], cand.get("n_end", cand["n"])
                    wrong, fix = cand["wrong"], cand["fix"]
                    ctx_lines: list[str] = []
                    for k in range(max(1, n - 2), n_end + 3):
                        if k in utts:
                            ts_s, txt_s = utts[k]
                            mark = ">>>" if n <= k <= n_end else "   "
                            ctx_lines.append(f"  {mark} {k}\t{ts_s}\t{txt_s}")
                    flag = ""
                    if pr.verdict == "reject":
                        flag = (
                            f"\n  - ⚠️ 審査注意: **このまま accept 不可**（{pr.reject_reason}）。"
                            "確実な 1 単語かつ読みの近い正式表記に絞って `revise` するか、無理なら `reject` せよ。"
                        )
                    elif pr.verdict == "warn":
                        flag = f"\n  - △ 審査注意: やや発音距離あり (romaji={pr.romaji_dist:.2f})。憶測なら `reject` せよ。"
                    blocks.append(
                        f"### 候補 idx={i} (発言 n={n}..{n_end})\n"
                        + "\n".join(ctx_lines)
                        + f"\n  - ドラフト案: `{wrong}`（読み: {pr.reading_wrong}） → `{fix}`（読み: {pr.reading_fix}）"
                        + f" [距離={pr.romaji_dist:.2f}]"
                        + f"\n  - ドラフト理由: {cand.get('reason', '')}"
                        + flag
                    )
                user_text = "\n\n".join(blocks)
                t0 = time.perf_counter()
                content, _reasoning, _usage = _call_verify(
                    system_prompt,
                    user_text,
                    url=args.url,
                    model=args.model,
                    thinking=args.thinking,
                    max_tokens=args.max_tokens,
                )
                dt = time.perf_counter() - t0
                total_sec += dt
                try:
                    parsed = json.loads(content)
                    decisions = parsed.get("decisions", [])
                except json.JSONDecodeError:
                    drop("verify JSON 破損")
                    continue

                for dec in decisions:
                    idx = dec.get("idx")
                    if not isinstance(idx, int) or not (1 <= idx <= len(batch)):
                        continue
                    action = dec.get("action")
                    if action in stats:
                        stats[action] += 1
                    if action == "reject":
                        drop("llm:reject")
                        continue
                    conf = str(dec.get("confidence") or "medium")
                    if not args.allow_medium and conf != "high":
                        stats["gate_drop"] += 1
                        drop("gate:confidence=medium")
                        continue
                    cand, _pr = batch[idx - 1]
                    n, n_end = cand["n"], cand.get("n_end", cand["n"])
                    wrong = (
                        str(dec.get("wrong") or "").replace("\n", "").strip()
                        if action == "revise"
                        else cand["wrong"]
                    )
                    fix = (
                        str(dec.get("fix") or "").replace("\n", "").strip()
                        if action == "revise"
                        else cand["fix"]
                    )
                    if not wrong or not fix or wrong == fix or len(wrong) < 2:
                        drop("審査後不正")
                        continue
                    src = "".join(utts.get(k, ("", ""))[1] for k in range(n, n_end + 1))
                    if wrong not in src:
                        drop("revise wrong 原文不一致")
                        continue
                    if swaps_member(wrong, fix, members):
                        drop("ホロメン入れ替え")
                        continue

                    # 辞書・タイムスタンプ語彙の正式表記へ揃える（例: ラミーズ→ラミィズ）
                    fix = canonicalize_from_vocab(fix, converter, exact_vocab)
                    if wrong == fix:
                        drop("正規化後変化なし")
                        continue

                    post = assess_phonetics(
                        wrong,
                        fix,
                        converter,
                        canonical_terms=canon_terms,
                        domain_vocab=domain_vocab,
                        src_utterance=src,
                    )
                    if post.verdict == "reject":
                        stats["gate_drop"] += 1
                        drop(f"gate:{post.reject_reason}")
                        continue
                    if post.min_wrong in src and len(post.min_wrong) >= 2:
                        wrong, fix = post.min_wrong, post.min_fix

                    key = (n, n_end, wrong)
                    if key in seen:
                        continue
                    seen.add(key)
                    reason = str(dec.get("reason") or cand.get("reason") or "")
                    fixed_name = normalize_names(wrong, fix, reason, names).strip()
                    if not fixed_name or fixed_name == wrong:
                        drop("正規化後変化なし")
                        continue
                    if len(fixed_name) >= 3:
                        prev_verified.add(fixed_name)
                    kept.append(
                        {
                            "n": n,
                            "n_end": n_end,
                            "wrong": wrong,
                            "fix": fixed_name,
                            "reason": f"[{action}, d={post.romaji_dist:.2f}] {reason}",
                            "confidence": conf,
                        }
                    )

            out_file.write_text(
                "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in kept),
                encoding="utf-8",
            )
            entry = {
                "name": m["name"],
                "video_id": m["video_id"],
                "model": args.model,
                "thinking": args.thinking,
                "out_subdir": args.out_subdir,
                "sec": round(total_sec, 2),
                "drafts": len(raw_drafts),
                "rows": len(kept),
                "stats": stats,
                "dropped": dropped,
            }
            logf.write(json.dumps(entry, ensure_ascii=False) + "\n")
            logf.flush()
            print(
                f"{m['name']}  {total_sec:5.1f}s  draft={len(raw_drafts):2d} -> kept={len(kept):2d} "
                f"(pre={stats['pre_drop']} acc={stats['accept']} rev={stats['revise']} "
                f"rej={stats['reject']} gate={stats['gate_drop']})",
                flush=True,
            )


if __name__ == "__main__":
    main()
