#!/usr/bin/env python3
"""列出失敗 / flaky 的 ducktape 測試的結果目錄，一行一個，相對於 results 目錄的上一層。

用法: ducktape_failed_dirs.py <kafka/results 目錄>

kafka-e2e 用來另外打包一個只有失敗測試的小 artifact：整包 results 動輒好幾 GB，
只想看一個失敗測試的 broker log 時不用抓全部。目錄位置讀 report.json 的 relative_results_dir，
不自己拼 (--nested-result-dirs 和 deflake 的編號都由 ducktape 決定)。
"""
import json
import pathlib
import sys


def main():
    root = pathlib.Path(sys.argv[1])
    if not root.is_dir():
        return
    seen = set()
    # "latest" 是指向最新 session 的 symlink，跳過才不會重複
    for s in sorted(p for p in root.iterdir() if p.is_dir() and not p.is_symlink()):
        report = s / "report.json"
        if not report.is_file():
            continue
        try:
            results = json.loads(report.read_text()).get("results", [])
        except ValueError:
            continue
        for r in results:
            if str(r.get("test_status", "")).lower() not in ("fail", "flaky"):
                continue
            rel = r.get("relative_results_dir")
            if not rel:
                continue
            d = (s / rel).resolve()
            # 只收 session 目錄底下的路徑
            if s.resolve() not in d.parents or not d.is_dir():
                continue
            out = f"{root.name}/{s.name}/{d.relative_to(s.resolve())}"
            if out not in seen:
                seen.add(out)
                print(out)


if __name__ == "__main__":
    main()
