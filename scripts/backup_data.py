"""data/ のうち作り直せないものを、日付つきの zip にまとめる（2026-11-12 霧島リンカさん。控えは Google ドライブ）。

    .venv/Scripts/python scripts/backup_data.py [出力先のフォルダ]

- 入れるもの: 字幕の原本（captions）、コメント（comments）、AI修正 の入出力（llm）、調査（research）、歌の区間（songs）、
  手で直した字幕（manual_fixes.jsonl）、公開中の Turso の記録（turso_active.json）、git の控え（backup）
- 入れないもの: azkims.sqlite と turso_upload.sqlite（build で作り直せる）、*.env（トークン。クラウドに置かない）
- 出力先を省くと output/backup（git 管理外）。同じフォルダの古い zip は新しい 4 個を残して消す
"""

import re
import sys
import zipfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
INCLUDE = [
    "captions",
    "comments",
    "llm",
    "whisper",
    "research",
    "songs",
    "backup",
    "manual_fixes.jsonl",
    "muted_ranges.tsv",
    "blocked_queries.txt",
    "turso_active.json",
]
KEEP = 4
PREFIX = "azkims-data-"
EXCLUDED_SUFFIXES = frozenset(
    {
        ".env",
        ".pem",
        ".key",
        ".p12",
        ".pfx",
        ".db",
        ".db-wal",
        ".db-shm",
        ".sqlite",
        ".sqlite3",
        ".sqlite-wal",
        ".sqlite-shm",
        ".m4a",
        ".webm",
        ".mp3",
        ".wav",
        ".opus",
        ".ogg",
    }
)
EXCLUDED_ENV_RE = re.compile(r"(^|/)(\.env[^/]*|[^/]*\.env)$", re.IGNORECASE)


def is_excluded(rel_posix: str) -> bool:
    """バックアップに含めてはいけない一時音声・トークン・鍵・DB を弾く。"""
    lower = rel_posix.lower()
    if lower.startswith("whisper/audio/"):
        return True
    if EXCLUDED_ENV_RE.search(rel_posix):
        return True
    return any(lower.endswith(ext) for ext in EXCLUDED_SUFFIXES)


def files(data_dir: Path = DATA) -> list[Path]:
    out: list[Path] = []
    for name in INCLUDE:
        p = data_dir / name
        if p.is_file():
            out.append(p)
        elif p.is_dir():
            out += sorted(f for f in p.rglob("*") if f.is_file())
    return [f for f in out if not is_excluded(f.relative_to(data_dir).as_posix())]


def main() -> None:
    dest = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "output" / "backup"
    dest.mkdir(parents=True, exist_ok=True)
    items = files()
    if not items:
        raise SystemExit("バックアップ対象のファイルが見つかりません")
    target = dest / f"{PREFIX}{datetime.now():%Y%m%d-%H%M}.zip"
    tmp = target.with_suffix(".zip.part")
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            for f in items:
                z.write(f, f.relative_to(DATA).as_posix())
        with zipfile.ZipFile(tmp, "r") as z:
            bad = z.testzip()
            if bad is not None:
                raise RuntimeError(f"zip 検証に失敗しました: {bad}")
        tmp.replace(target)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    raw = sum(f.stat().st_size for f in items)
    print(
        f"{target}: {len(items)} ファイル、{raw / 1e6:.0f} MB → {target.stat().st_size / 1e6:.0f} MB"
    )
    old = sorted(dest.glob(f"{PREFIX}*.zip"))[:-KEEP]
    for p in old:
        p.unlink()
        print(f"古い控えを消しました: {p.name}")


if __name__ == "__main__":
    main()
