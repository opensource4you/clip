#!/usr/bin/env python3
"""把 run_tests.sh 的輸出整理成摘要。

用法:
  summary.py <輸出目錄>          Markdown，給 GITHUB_STEP_SUMMARY 用
  summary.py --text <輸出目錄>   純文字，給 test-comet.sh 在終端機上印

列出每組的結果和時間、失敗的測試，以及整個過程最高的記憶體和磁碟用量。
Spark (sbt)、Iceberg (Gradle) 和 Comet (Maven) 的報告都是 JUnit XML，讀法一樣。Rust 沒有報告，從 cargo nextest 的 log 讀。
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
                suite, name = case.get("classname", ""), case.get("name", "")
                # Iceberg 的參數化測試，名字裡只有參數，方法名稱要從 stack trace 找
                method = re.search(rf"\bat .*\b{re.escape(suite)}\.(\w+)\(", bad.text or "")
                if method and method[1] not in name:
                    name = f"{method[1]} [{name}]"
                failures.append((suite, name, bad.get("message") or bad.text or ""))
    return ran, failures


def read_group(out, group):
    if group != "rust":
        return read_reports(out / "reports" / group)
    path = out / "logs" / "rust.log"
    log = re.sub(r"\x1b\[[0-9;]*m", "", path.read_text(errors="replace")) if path.is_file() else ""
    # 失敗的測試在執行當下和最後的總結各印一次
    failed = dict.fromkeys(re.findall(r"^ +(?:FAIL|SIG\w+|TIMEOUT) \[[^]]*\] +(?:\([ \d/]+\) +)?(\S+) (.+)$", log, re.M))
    return sum(map(int, re.findall(r"^ +Summary \[[^]]*\] +(?:\d+/)?(\d+) tests? run", log, re.M))), [(*f, "") for f in failed]


def tail(path, lines=40):
    if not path.is_file():
        return "（沒有 log）"
    text = path.read_text(errors="replace").splitlines()
    # 整個 suite 沒跑起來時，原因在中間，不在最後幾行
    aborted = [line for i, t in enumerate(text) if "*** ABORTED ***" in t for line in [*text[i:i + 12], "..."]]
    text = aborted[:60] + text[-lines:]
    return re.sub(r"\x1b\[[0-9;]*m", "", "\n".join(text)).replace("```", "'''")


def rows_of(path):
    return [line.split("\t") for line in path.read_text().splitlines()] if path.is_file() else []


def text(out):
    for group, result, seconds in sorted(rows_of(out / "status.tsv"), key=lambda r: (r[1] != "failed", r[0])):
        ran, bad = read_group(out, group)
        print(f"{'❌' if result == 'failed' else '✅'} {group}：{int(seconds) / 60:.0f} 分鐘，{ran} 個測試，失敗 {len(bad)}")
        for suite, name, _ in bad[:20]:
            print(f"     {suite} > {' '.join(name.split())[:160]}")
        if len(bad) > 20:
            print(f"     還有 {len(bad) - 20} 個，見 {'logs/rust.log' if group == 'rust' else f'reports/{group}/'}")
        if result == "failed" and not bad:
            print(f"     沒有失敗的測試，可能是編譯失敗或測試 JVM 掛掉，見 logs/{group}.log")


def markdown(out):
    status = rows_of(out / "status.tsv")
    if not status:
        print("\n測試還沒開始就停了，原因看 log。")
        return
    status.sort(key=lambda r: (r[1] != "failed", r[0]))

    print("\n| 組 | 結果 | 分鐘 | 測試數 | 失敗 |\n|---|---|---|---|---|")
    failures, silent = [], []
    for group, result, seconds in status:
        ran, bad = read_group(out, group)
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

    failed = [g.removeprefix("spark-sql-") for g, r, _ in status if r == "failed" and not g.startswith("prepare-")]
    if failed:
        print("\n在自己電腦上重跑（[test-comet](https://github.com/opensource4you/clip/tree/main/comet)）：\n\n```\n"
              f"test-comet.sh -t {','.join(failed)}\n```")

    rows = rows_of(out / "usage.tsv")
    if rows:
        print("\n<details><summary>機器用量</summary>\n\n| 階段 | 分鐘 | 記憶體最高 (GB) | 磁碟最高 (GB) | CPU 平均 | 等 CPU | 等磁碟 |\n|---|---|---|---|---|---|---|")
        for phase, label in (("prepare", "準備"), ("test", "測試")):
            part = [r for r in rows if r[1] == phase]
            if part:
                print(f"| {label} | {(int(part[-1][0]) - int(part[0][0])) / 60:.0f} | {max(int(r[2]) for r in part) / 1024:.0f} "
                      f"| {max(int(r[3]) for r in part)} | " + " | ".join(f"{sum(int(r[i]) for r in part) / len(part):.0f}%" for i in (4, 5, 6)) + " |")
        print("\n</details>")


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--text"]
    if len(args) != 1:
        sys.exit(__doc__)
    (text if "--text" in sys.argv else markdown)(pathlib.Path(args[0]))
