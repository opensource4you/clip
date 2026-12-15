#!/usr/bin/env python3
"""Markdown summary of a ducktape run, for GITHUB_STEP_SUMMARY.

用法: ducktape_summary.py <kafka/results 目錄> [log 檔]

讀每個 session 的 report.json，列出統計和失敗/flaky 的測試（含錯誤訊息第一行），
最慢的 10 個測試，以及 @cluster(num_nodes=...) 要得比實際用得多的測試（KAFKA-21758）。
找不到任何 report 時（例如 ducker-ak 起不來），改貼 log 的最後幾十行，方便看是哪裡壞了。

節點要太多的判斷：ducktape 在每個結果記了 nodes_allocated (@cluster 要的) 和 nodes_used
(測試期間同時用到的最大數量)，跟 ducktape 的 --fail-bad-cluster-utilization 用的是同一組數字。
只看通過的測試，失敗的可能中途就停了，用量不準。同一個 test method 的各組參數合在一起看：
宣告的是 @cluster 的值，「最多用到」是各組參數用量的最大值，把 num_nodes 改成它不會讓任何一組不夠。
"""
from collections import defaultdict
import json
import pathlib
import sys


def first_line(text, limit=200):
    for line in (text or "").splitlines():
        line = line.strip()
        if line:
            return line if len(line) <= limit else line[:limit] + "…"
    return ""


def sessions(results_dir):
    root = pathlib.Path(results_dir)
    if not root.is_dir():
        return []
    # "latest" is a symlink to the newest session; skip it so nothing is counted twice
    return sorted(p for p in root.iterdir() if p.is_dir() and not p.is_symlink() and (p / "report.json").is_file())


def over_allocated(results):
    """回傳 [(method, 宣告的節點數, 各組參數最多用到, 各組參數最少用到, 通過的參數組數, 參數組數)]，依浪費的節點數排序"""
    by_method = defaultdict(list)
    total = defaultdict(int)
    for r in results:
        method = f"{r.get('cls_name', '')}.{r.get('function_name', '')}"
        total[method] += 1
        if str(r.get("test_status", "")).lower() != "pass":
            continue
        alloc, used = r.get("nodes_allocated"), r.get("nodes_used")
        if not isinstance(alloc, int) or not isinstance(used, int):
            continue
        by_method[method].append((alloc, used))
    rows = []
    for method, runs in by_method.items():
        declared = max(a for a, _ in runs)
        most = max(u for _, u in runs)
        least = min(u for _, u in runs)
        if most < declared:
            rows.append((method, declared, most, least, len(runs), total[method]))
    return sorted(rows, key=lambda r: (r[2] - r[1], r[0]))


def print_over_allocated(results):
    rows = over_allocated(results)
    if not rows:
        return
    total = sum(r[1] - r[2] for r in rows)
    print(f"<details><summary>節點要太多的測試: {len(rows)} 個 test method，"
          f"num_nodes 合計可少要 {total} 個 (KAFKA-21758)</summary>\n")
    print("只算通過的參數組合；「通過/全部」不一樣時，沒通過的那幾組用量未知，改小前要另外確認。\n")
    print("| test method | 宣告 | 最多用到 | 最少用到 | 通過/全部 |\n|---|---|---|---|---|")
    for method, declared, most, least, n, total in rows:
        print(f"| `{method}` | {declared} | {most} | {least} | {n}/{total} |")
    print("\n</details>\n")


def fmt_seconds(seconds):
    m, s = divmod(int(seconds), 60)
    return f"{m}m{s:02d}s" if m else f"{s}s"


def print_slowest(results, n=10):
    timed = [r for r in results if isinstance(r.get("run_time_seconds"), (int, float))]
    if not timed:
        return
    slow = sorted(timed, key=lambda r: -r["run_time_seconds"])[:n]
    print(f"<details><summary>最慢的 {len(slow)} 個測試</summary>\n")
    print("| 耗時 | 狀態 | test |\n|---|---|---|")
    for r in slow:
        print(f"| {fmt_seconds(r['run_time_seconds'])} | {str(r.get('test_status', '')).upper()} | `{r.get('test_id', '')}` |")
    print("\n</details>\n")


def main(argv):
    results_dir = argv[1] if len(argv) > 1 else "results"
    log = pathlib.Path(argv[2]) if len(argv) > 2 else None
    found = sessions(results_dir)
    if not found:
        print("沒有找到 ducktape 的 report，測試可能沒有跑起來。")
        if log and log.is_file():
            tail = log.read_text(errors="replace").splitlines()[-60:]
            print("\nlog 最後 60 行：\n```\n" + "\n".join(tail) + "\n```")
        return
    for s in found:
        report = json.loads((s / "report.json").read_text())
        results = report.get("results", [])
        status = lambda r: str(r.get("test_status", "")).lower()
        bad = [r for r in results if status(r) in ("fail", "flaky")]
        print(f"### {s.name}\n")
        print(f"- run time: {round(report.get('run_time_seconds', 0) / 60)} min")
        print(f"- passed {report.get('num_passed', 0)}, **failed {report.get('num_failed', 0)}**, "
              f"flaky {report.get('num_flaky', 0)}, ignored {report.get('num_ignored', 0)}\n")
        if bad:
            print("| status | test | error |\n|---|---|---|")
            for r in sorted(bad, key=lambda r: (status(r) != "fail", r.get("test_id", ""))):
                err = first_line(r.get("summary")).replace("|", "\\|")
                print(f"| {status(r).upper()} | `{r.get('test_id', '')}` | {err} |")
            print()
        print_slowest(results)
        print_over_allocated(results)


if __name__ == "__main__":
    main(sys.argv)
