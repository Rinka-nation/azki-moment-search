"""ローカル Gemma 4（v6 2 段構成）で未処理配信の AI 修正を作成し、data/llm/ へ反映する。

1 配信ずつステージングディレクトリ（data/llm_exp/gemma4_prod/）で
prep → Stage 1（run.py）→ Stage 2（verify.py）→ 整合性検査を行い、
全チャンクが完了・検証通過した配信だけを data/llm/（in / out / manifest.jsonl）へ
追記反映する。途中で中断しても次回は未完了の配信から再開できる。

使い方:
    # 未処理配信の一覧と所要時間目安を確認（書き込みなし）
    .venv/Scripts/python tools/llm/gemma4/apply.py --dry-run

    # 未処理配信を先頭から 3 本だけ実行して data/llm/ へ反映
    .venv/Scripts/python tools/llm/gemma4/apply.py --limit 3

    # 指定した配信だけ実行して data/llm/ へ反映
    .venv/Scripts/python tools/llm/gemma4/apply.py --videos f3aMm--VG3c KI2kmtMyHIM

    # すでに検証済みの実験出力を最新ゲートで再検査して data/llm/ へ昇格
    .venv/Scripts/python tools/llm/gemma4/apply.py --promote-from data/llm_exp/gemma4 out_v6_full_gated --videos f3aMm--VG3c KI2kmtMyHIM nFBVHD8I8hI
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import urllib.request
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import prep as gemma_prep
from phonetics import _ACRONYM_FIX_RE, _PROTECTED_NICKNAMES, _SHORT_ACRONYM_RE

from azkims.llmfix import member_names, swaps_member

LLM_DIR = ROOT / "data" / "llm"
DEFAULT_WORK_DIR = ROOT / "data" / "llm_exp" / "gemma4_prod"
DEFAULT_URL = "http://127.0.0.1:18082/v1/chat/completions"
DEFAULT_MODEL = "gemma-4-26b-a4b-heretic"
LINE_RE = re.compile(r"^(\d+)\t[\d:]+\t(.*)$", re.MULTILINE)
SEC_PER_UTT_EST = 0.37


def _load_existing_llm(llm_dir: Path) -> tuple[set[str], set[str]]:
    """data/llm/ で既に完了済みの video_id 集合と manifest 済みの chunk name 集合を返す。"""
    manifest_path = llm_dir / "manifest.jsonl"
    out_dir = llm_dir / "out"
    chunk_names: set[str] = set()
    by_video: dict[str, list[str]] = {}
    if manifest_path.exists():
        for line in manifest_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            m = json.loads(line)
            name = m.get("name")
            vid = m.get("video_id")
            if name:
                chunk_names.add(name)
            if name and vid:
                by_video.setdefault(vid, []).append(name)
    done_videos = {
        vid
        for vid, names in by_video.items()
        if names and all((out_dir / f"{n}.jsonl").exists() for n in names)
    }
    return done_videos, chunk_names


def _find_target_streams(
    db_path: Path,
    done_videos: set[str],
    *,
    video_ids: list[str] | None,
    include_whisper: bool,
    force: bool,
    limit: int | None,
) -> list[dict]:
    statuses = ("ok", "whisper") if include_whisper else ("ok",)
    placeholders = ",".join("?" for _ in statuses)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            f"""
            SELECT s.video_id, s.upload_date, s.caption_status, s.title,
                   (SELECT count(*) FROM utterances u WHERE u.video_id = s.video_id) AS n_utt
            FROM streams s
            WHERE s.excluded_reason IS NULL
              AND s.caption_status IN ({placeholders})
            ORDER BY s.upload_date DESC, s.video_id ASC
            """,
            statuses,
        ).fetchall()
    by_id = {r["video_id"]: dict(r) for r in rows}
    if video_ids:
        targets = []
        for vid in video_ids:
            if vid not in by_id:
                raise SystemExit(f"DB に対象配信が見つかりません: {vid}")
            if not force and vid in done_videos:
                print(f"skip (already in data/llm): {vid}")
                continue
            targets.append(by_id[vid])
    else:
        targets = [dict(r) for r in rows if force or r["video_id"] not in done_videos]
    if limit is not None:
        targets = targets[:limit]
    return targets


def _check_server_health(chat_url: str) -> None:
    health_url = chat_url.rsplit("/v1/", 1)[0] + "/health"
    try:
        with urllib.request.urlopen(health_url, timeout=5) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            if resp.status != 200:
                raise SystemExit(f"Gemma 4 サーバー異常 ({health_url}): HTTP {resp.status} {body}")
    except Exception as e:
        raise SystemExit(
            f"Gemma 4 サーバーに接続できません ({health_url}): {e}\n"
            "先に Gemma 4 サーバーを起動してください（例: pcapp start gemma4）"
        ) from e


def _validate_and_filter_chunk(
    in_text: str,
    out_rows: list[dict],
    start_ms: list[int],
    *,
    refilter: bool,
    members: dict[str, str] | None,
) -> tuple[list[dict], int]:
    """チャンク出力を tools/llm/check.py と同じ基準で検査し、必要なら最新の保護ルールを再適用する。"""
    utts = {int(m[1]): m[2] for m in LINE_RE.finditer(in_text)}
    if len(utts) != len(start_ms):
        raise ValueError(f"utterance count mismatch: in={len(utts)} vs start_ms={len(start_ms)}")
    cleaned: list[dict] = []
    dropped = 0
    for r in out_rows:
        n = r.get("n")
        n_end = r.get("n_end") if r.get("n_end") is not None else n
        if (
            not isinstance(n, int)
            or isinstance(n, bool)
            or not isinstance(n_end, int)
            or isinstance(n_end, bool)
        ):
            dropped += 1
            continue
        wrong = str(r.get("wrong") or "").replace("\n", "")
        fix = str(r.get("fix") or "").replace("\n", "")
        src = "".join(utts.get(i, "") for i in range(n, n_end + 1))
        if not wrong or not fix or wrong == fix or wrong not in src:
            dropped += 1
            continue
        if members and swaps_member(wrong, fix, members):
            dropped += 1
            continue
        if refilter:
            if wrong in _PROTECTED_NICKNAMES:
                dropped += 1
                continue
            if _SHORT_ACRONYM_RE.match(wrong) and _ACRONYM_FIX_RE.match(fix) and wrong != fix:
                dropped += 1
                continue
        cleaned.append(
            {
                "n": n,
                "n_end": n_end,
                "wrong": wrong,
                "fix": fix,
                "reason": str(r.get("reason") or ""),
                "confidence": str(r.get("confidence") or "high"),
            }
        )
    return cleaned, dropped


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _promote_video(
    vid: str,
    src_dir: Path,
    out_subdir: str,
    llm_dir: Path,
    existing_chunk_names: set[str],
    *,
    refilter: bool,
    members: dict[str, str] | None,
    force: bool,
) -> tuple[int, int, int]:
    """検証済みの 1 配信分を data/llm/（in / out / manifest.jsonl）へ昇格する。"""
    src_manifest_path = src_dir / "manifest.jsonl"
    chunks = [
        json.loads(line)
        for line in src_manifest_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    vid_chunks = [c for c in chunks if c.get("video_id") == vid]
    if not vid_chunks:
        raise RuntimeError(f"{src_manifest_path} に {vid} のチャンクが見つかりません")

    prepared: list[tuple[dict, str, list[dict]]] = []
    total_dropped = 0
    for c in vid_chunks:
        name = c["name"]
        in_file = src_dir / "in" / f"{name}.txt"
        out_file = src_dir / out_subdir / f"{name}.jsonl"
        if not in_file.exists() or not out_file.exists():
            raise RuntimeError(f"未完了チャンクがあります: {name}")
        in_text = in_file.read_text(encoding="utf-8")
        raw_rows = [
            json.loads(line)
            for line in out_file.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        cleaned, dropped = _validate_and_filter_chunk(
            in_text,
            raw_rows,
            c["start_ms"],
            refilter=refilter,
            members=members,
        )
        total_dropped += dropped
        prepared.append((c, in_text, cleaned))

    manifest_path = llm_dir / "manifest.jsonl"
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    new_manifest_lines: list[str] = []
    total_rows = 0
    for c, in_text, cleaned in prepared:
        name = c["name"]
        if not force and name in existing_chunk_names and (llm_dir / "out" / f"{name}.jsonl").exists():
            continue
        _atomic_write(llm_dir / "in" / f"{name}.txt", in_text)
        _atomic_write(
            llm_dir / "out" / f"{name}.jsonl",
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in cleaned),
        )
        total_rows += len(cleaned)
        if name not in existing_chunk_names:
            manifest_entry = {
                "name": name,
                "video_id": c["video_id"],
                "upload_date": c["upload_date"],
                "start_ms": c["start_ms"],
                "chars": c.get("chars", len(in_text)),
                "engine": "gemma4-v6",
            }
            new_manifest_lines.append(json.dumps(manifest_entry, ensure_ascii=False) + "\n")
            existing_chunk_names.add(name)

    if new_manifest_lines:
        with open(manifest_path, "a", encoding="utf-8") as mf:
            mf.writelines(new_manifest_lines)
    return len(prepared), total_rows, total_dropped


def _run_subprocess(cmd: list[str]) -> None:
    proc = subprocess.run(cmd, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"command failed (exit={proc.returncode}): {' '.join(cmd)}")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(
        description="ローカル Gemma 4（v6）で未処理配信の AI 修正を作成し data/llm/ へ反映する"
    )
    p.add_argument("--videos", nargs="*", help="対象の video_id を指定（省略時は未処理の全配信）")
    p.add_argument("--limit", type=int, help="処理する最大配信数")
    p.add_argument("--no-whisper", action="store_true", help="Whisper 字幕配信を除外する")
    p.add_argument("--work-dir", type=Path, default=DEFAULT_WORK_DIR, help="ステージング作業ディレクトリ")
    p.add_argument("--url", default=os.environ.get("GEMMA4_URL", DEFAULT_URL))
    p.add_argument("--model", default=os.environ.get("GEMMA4_MODEL", DEFAULT_MODEL))
    p.add_argument("--force", action="store_true", help="data/llm/ 済みの配信も上書き再処理する")
    p.add_argument("--dry-run", action="store_true", help="対象一覧と所要時間目安だけを表示する")
    p.add_argument(
        "--promote-from",
        nargs=2,
        metavar=("SRC_DIR", "OUT_SUBDIR"),
        help="既存の実験結果（例: data/llm_exp/gemma4 out_v6_full_gated）を最新ゲート再検査後に data/llm/ へ昇格",
    )
    args = p.parse_args()

    db_path = ROOT / "data" / "azkims.sqlite"
    done_videos, existing_chunk_names = _load_existing_llm(LLM_DIR)
    targets = _find_target_streams(
        db_path,
        done_videos,
        video_ids=args.videos,
        include_whisper=not args.no_whisper,
        force=args.force,
        limit=args.limit,
    )
    if not targets:
        print("未処理の対象配信はありません。")
        return

    total_utt = sum(t["n_utt"] for t in targets)
    total_chunks = sum(-(-t["n_utt"] // gemma_prep.CHUNK_SIZE) for t in targets)
    est_min = total_utt * SEC_PER_UTT_EST / 60.0
    print(
        f"対象配信: {len(targets)} 本 / 合計 {total_utt:,} 発言 / 約 {total_chunks} チャンク "
        f"(推定所要時間: 約 {est_min:.0f} 分)"
    )
    for idx, t in enumerate(targets, 1):
        chunks = -(-t["n_utt"] // gemma_prep.CHUNK_SIZE)
        print(
            f"  {idx:2d}. {t['video_id']}  {t['upload_date']}  {t['caption_status']:7s}  "
            f"{t['n_utt']:4d} utt ({chunks:2d} ch)  {t['title'][:52]}"
        )
    if args.dry_run:
        return

    from azkims.dictionary import load_dictionary

    dictionary = load_dictionary(ROOT / "config" / "dictionary")
    members = member_names(dictionary.terms)

    if args.promote_from:
        src_dir = Path(args.promote_from[0])
        if not src_dir.is_absolute():
            src_dir = ROOT / src_dir
        out_subdir = args.promote_from[1]
        promoted_rows = 0
        for t in targets:
            vid = t["video_id"]
            n_ch, n_rows, n_drop = _promote_video(
                vid,
                src_dir,
                out_subdir,
                LLM_DIR,
                existing_chunk_names,
                refilter=True,
                members=members,
                force=args.force,
            )
            promoted_rows += n_rows
            print(f"promoted {vid}: {n_ch} chunks, {n_rows} fixes (filtered {n_drop})")
        print(f"完了: {len(targets)} 配信 / 合計 {promoted_rows} 件を {LLM_DIR} へ昇格しました。")
        print("DB へ反映するには `.venv/Scripts/azkims build` を実行してください。")
        return

    _check_server_health(args.url)
    script_dir = Path(__file__).resolve().parent
    total_promoted = 0
    t_all = time.perf_counter()

    for idx, t in enumerate(targets, 1):
        vid = t["video_id"]
        t0 = time.perf_counter()
        print(f"\n=== [{idx}/{len(targets)}] {vid} ({t['upload_date']}) {t['title'][:50]} ===", flush=True)
        vid_work = args.work_dir / vid
        manifest = gemma_prep.build_chunks([vid], out_dir=vid_work)
        if not manifest:
            print(f"skip (no chunks): {vid}", flush=True)
            continue
        _run_subprocess(
            [
                sys.executable,
                str(script_dir / "run.py"),
                "--work-dir",
                str(vid_work),
                "--out-subdir",
                "out_draft",
                "--limit",
                str(len(manifest) + 10),
                "--url",
                args.url,
                "--model",
                args.model,
            ]
        )
        _run_subprocess(
            [
                sys.executable,
                str(script_dir / "verify.py"),
                "--work-dir",
                str(vid_work),
                "--in-subdir",
                "out_draft",
                "--out-subdir",
                "out_verified",
                "--url",
                args.url,
                "--model",
                args.model,
            ]
        )
        n_ch, n_rows, n_drop = _promote_video(
            vid,
            vid_work,
            "out_verified",
            LLM_DIR,
            existing_chunk_names,
            refilter=False,
            members=members,
            force=args.force,
        )
        total_promoted += n_rows
        dt = time.perf_counter() - t0
        print(
            f"=== done {vid}: {n_ch} chunks, {n_rows} fixes (dropped {n_drop}) in {dt/60:.1f} min ===",
            flush=True,
        )

    dt_all = time.perf_counter() - t_all
    print(
        f"\n全件完了: {len(targets)} 配信 / 合計 {total_promoted} 件を {LLM_DIR} へ反映 "
        f"({dt_all/60:.1f} 分)"
    )
    print("検証: `.venv/Scripts/python tools/llm/check.py` / DB 反映: `.venv/Scripts/azkims build`")


if __name__ == "__main__":
    main()
