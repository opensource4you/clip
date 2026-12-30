#!/usr/bin/env python3
"""把 run_tests.sh 的輸出整理成 Markdown（給 GITHUB_STEP_SUMMARY 用）。

用法: summary.py <輸出目錄>

列出每組的結果和時間、失敗的測試，以及整個過程最高的記憶體和磁碟用量。
Spark (sbt) 和 Iceberg (Gradle) 的報告都是 JUnit XML，讀法一樣。
"""
import pathlib
import re
import sys
import xml.etree.ElementTree as ET

MAX_FAILURES = 200


def cell(text, limit=200):
    """放進表格的一格：一行、不超過 limit 個字，也不會被當成表格或 HTML。"""
    text = re.sub(r"\x1b\[[0-9;]*m", "", text or "")
    text = " ".join(text.split())
    text = text[:limit] + ("…" if len(text) > limit else "")
    return text.replace("&", "&amp;").replace("<", "&lt;").replace("|", "\\|").replace("`", "'")


def read_reports(folder):
    """回傳 (跑了幾個測試, [(suite, 測試, 錯誤訊息)])。"""
    ran, failures = 0, []
    for path in sorted(folder.glob("*.xml")):
        try:
            root = ET.parse(path).getroot()
        except ET.ParseError:
            failures.append((path.stem.removeprefix("TEST-"), "（報告不完整，測試 JVM 可能中途掛掉）", ""))
            continue
        for case in root.iter("testcase"):
            if case.find("skipped") is not None:
                continue
            ran += 1
            bad = case.find("failure")
            if bad is None:
                bad = case.find("error")
            if bad is not None:
                failures.append((case.get("classname", ""), case.get("name", ""), bad.get("message") or bad.text or ""))
    return ran, failures


def rerun(group):
    """在自己電腦上重跑這一組的指令。"""
    if group.startswith("spark-sql-"):
        return f"dev/local-ci.sh spark {group.removeprefix('spark-sql-')}"
    if group.startswith("iceberg-"):
        return f"dev/local-ci.sh iceberg {group.removeprefix('iceberg-')}"
    return ""


def tail(path, lines=40):
    if not path.is_file():
        return "（沒有 log）"
    text = path.read_text(errors="replace").splitlines()[-lines:]
    return re.sub(r"\x1b\[[0-9;]*m", "", "\n".join(text)).replace("```", "'''")


def main(out):
    out = pathlib.Path(out)
    status = [line.split("\t") for line in (out / "status.tsv").read_text().splitlines()] if (out / "status.tsv").is_file() else []
    if not status:
        print("\n測試還沒開始就停了，原因看 log。")
        return
    status.sort(key=lambda r: (r[1] != "failed", r[0]))

    print("\n| 組 | 結果 | 分鐘 | 測試數 | 失敗 |\n|---|---|---|---|---|")
    failures, silent = [], []
    for group, result, seconds in status:
        ran, bad = read_reports(out / "reports" / group)
        failures += [(group, *b) for b in bad]
        if result == "failed" and not bad:
            silent.append(group)
        print(f"| {group} | {'❌ 失敗' if result == 'failed' else '✅ 通過'} | {int(seconds) / 60:.0f} | {ran} | {len(bad)} |")

    if failures:
        print(f"\n### 失敗的測試（{len(failures)}）\n\n| 組 | 測試 | 錯誤 |\n|---|---|---|")
        for group, suite, name, message in failures[:MAX_FAILURES]:
            print(f"| {group} | {cell(suite)}<br>{cell(name)} | {cell(message)} |")
        if len(failures) > MAX_FAILURES:
            print(f"\n只列前 {MAX_FAILURES} 個，其他的在 artifact 裡。")

    for group in silent:
        print(f"\n### {group} 失敗，但沒有失敗的測試\n\n可能是編譯失敗或測試 JVM 掛掉。log 最後幾行：\n\n```\n{tail(out / 'logs' / (group + '.log'))}\n```")

    commands = [c for g, r, _ in status if r == "failed" and (c := rerun(g))]
    if commands:
        print("\n在自己電腦上重跑：\n\n```\n" + "\n".join(commands) + "\n```")

    rows = [line.split("\t") for line in (out / "usage.tsv").read_text().splitlines()] if (out / "usage.tsv").is_file() else []
    if rows:
        print("\n<details><summary>機器用量</summary>\n\n| 階段 | 分鐘 | 記憶體最高 (GB) | 磁碟最高 (GB) | CPU 平均 |\n|---|---|---|---|---|")
        for phase, label in (("prepare", "準備"), ("test", "測試")):
            part = [r for r in rows if r[1] == phase]
            if part:
                print(f"| {label} | {(int(part[-1][0]) - int(part[0][0])) / 60:.0f} | {max(int(r[2]) for r in part) / 1024:.0f} "
                      f"| {max(int(r[3]) for r in part)} | {sum(int(r[4]) for r in part) / len(part):.0f}% |")
        print("\n</details>")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
