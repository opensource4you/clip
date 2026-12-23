#!/usr/bin/env python3
"""把 ducktape 的 results 目錄濃縮成只剩 WARN / ERROR / FATAL 的 log，方便上傳檢查。

用法: ducktape_log_digest.py <results 目錄> <輸出目錄>

- report.json / report.txt / session_log.info / test_log.info 原樣複製
- 其他文字 log (包括 --compress 產生的 .tgz 裡的檔案) 只留 WARN / ERROR / FATAL 的記錄，
  連同後面接著的 stack trace；同樣的記錄 (數字不同也算同樣) 只留第一次，標上出現次數
- 沒經過 log4j、直接印到 stdout / stderr 的也留：JVM 的 "WARNING: ..."、native image 的 "Fatal error"、
  沒人接的例外 ("Exception in thread ...")
- *.debug、report.html / css / xml 和二進位檔略過
完整的 results 不動，需要看完整 DEBUG log 時再回去找。
"""

import pathlib
import re
import shutil
import sys
import tarfile

KEEP_AS_IS = {"report.json", "report.txt", "session_log.info", "test_log.info"}
SKIP = {"report.html", "report.css", "report.xml"}

# 一筆記錄的開頭：log4j 的 "[2026-12-06 10:00:22,975] LEVEL ..."，或 ducktape 的 "[LEVEL  - 2026-..."
RECORD_START = re.compile(r"^\[\d{4}-\d\d-\d\d[ T][\d:,.]+\]|^\[(?:DEBUG|INFO|WARNING|ERROR|CRITICAL)\s*-")
INTERESTING = re.compile(
    r"^\[\d{4}-\d\d-\d\d[ T][\d:,.]+\]\s+(?:WARN|ERROR|FATAL)\b"
    r"|^\[(?:WARNING|ERROR|CRITICAL)\s*-"
    r"|^(?:WARN|ERROR|FATAL)\b"
)
# 沒經過 log4j 的輸出，前面沒有時間。接在 WARN / ERROR 記錄後面的算那筆的 stack trace，不另外開一筆
UNLOGGED = re.compile(r"^(?:WARNING|SEVERE|Fatal error|Exception in thread)\b")
TIMESTAMP = re.compile(r"^\[\d{4}-\d\d-\d\d[ T][\d:,.]+\]\s*|^\[(\w+)\s*-\s*[\d-]+ [\d:,.]+\s*-")
MAX_TRACE_LINES = 80
MAX_LINE = 2000
MAX_RECORDS_PER_FILE = 2000


def is_binary(data: bytes) -> bool:
    return b"\0" in data[:8192]


def records(lines):
    """把行切成記錄：開頭行加上接在後面、不是新記錄開頭的行 (stack trace)。"""
    current = None
    for line in lines:
        if (RECORD_START.match(line) or INTERESTING.match(line) or current is None
                or (UNLOGGED.match(line) and not INTERESTING.match(current[0]))):
            if current is not None:
                yield current
            current = [line]
        else:
            current.append(line)
    if current is not None:
        yield current


def digest_text(text: str) -> str:
    kept = {}  # key -> [lines, count]，dict 保留第一次出現的順序
    for rec in records(text.splitlines()):
        if not (INTERESTING.match(rec[0]) or UNLOGGED.match(rec[0])):
            continue
        head = TIMESTAMP.sub(r"\1", rec[0])
        # 數字 (offset、id、時間) 不同但內容一樣的視為同一筆；stack trace 的第一行一併納入
        key = re.sub(r"\d+", "N", head + "\n" + (rec[1] if len(rec) > 1 else ""))
        if key in kept:
            kept[key][1] += 1
            continue
        if len(kept) >= MAX_RECORDS_PER_FILE:
            continue
        body = rec[: MAX_TRACE_LINES + 1]
        if len(rec) > len(body):
            body = body + [f"\t... (stack trace 還有 {len(rec) - len(body)} 行)"]
        kept[key] = [[line[:MAX_LINE] for line in body], 1]
    out = []
    for lines, count in kept.values():
        out.append(lines[0] + (f"  [重複 {count} 次，這是第一次]" if count > 1 else ""))
        out.extend(lines[1:])
    return "\n".join(out) + ("\n" if out else "")


def write(path: pathlib.Path, text: str, stats):
    if not text:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    stats["out"] += len(text.encode())
    stats["files"] += 1


def main():
    if len(sys.argv) != 3:
        print(__doc__, file=sys.stderr)
        sys.exit(1)
    src = pathlib.Path(sys.argv[1])
    dst = pathlib.Path(sys.argv[2])
    stats = {"in": 0, "out": 0, "files": 0}

    for f in sorted(src.rglob("*")):
        # results/latest 是指向最新 session 的 symlink，跳過避免重複
        if f.is_symlink() or any(p.is_symlink() for p in f.relative_to(src).parents if p != pathlib.Path(".")
                                 and (src / p).is_symlink()):
            continue
        if not f.is_file():
            continue
        rel = f.relative_to(src)
        stats["in"] += f.stat().st_size
        name = f.name
        if name in SKIP or name.endswith(".debug"):
            continue
        if name in KEEP_AS_IS:
            (dst / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(f, dst / rel)
            stats["out"] += f.stat().st_size
            stats["files"] += 1
            continue
        if name.endswith(".tgz"):
            # --compress 把每個 log 檔各自壓成 <檔名>.tgz，在記憶體裡讀，不解到磁碟
            try:
                with tarfile.open(f, "r:gz") as tar:
                    for m in tar.getmembers():
                        if not m.isfile():
                            continue
                        data = tar.extractfile(m).read()
                        if is_binary(data):
                            continue
                        member = pathlib.PurePosixPath(m.name)
                        if member.is_absolute() or ".." in member.parts:
                            continue
                        write(dst / rel.parent / member, digest_text(data.decode("utf-8", "replace")), stats)
            except (tarfile.TarError, OSError, EOFError) as e:
                print(f"略過 {rel}: {e}", file=sys.stderr)
            continue
        data = f.read_bytes()
        if is_binary(data):
            continue
        write(dst / rel, digest_text(data.decode("utf-8", "replace")), stats)

    print(f"log digest: {stats['in'] / 1e6:.1f} MB -> {stats['out'] / 1e6:.1f} MB，{stats['files']} 個檔案", file=sys.stderr)


if __name__ == "__main__":
    main()
