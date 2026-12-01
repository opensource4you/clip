#!/usr/bin/env python3
"""讀 ducktape 的 report.json，輸出每個測試的狀態和耗時（CSV），給 publish-results workflow 用。

用法: ducktape_durations.py <kafka/results 目錄> <輸出檔>

輸出每個測試一列：seconds,status,test（由慢到快）。
"""
import csv
import json
import sys

from ducktape_summary import sessions


def main(argv):
    rows = []
    for s in sessions(argv[1]):
        for r in json.loads((s / "report.json").read_text()).get("results", []):
            rows.append((float(r.get("run_time_seconds") or 0),
                         str(r.get("test_status", "")).lower(), r.get("test_id", "")))
    with open(argv[2], "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["seconds", "status", "test"])
        for sec, status, test in sorted(rows, key=lambda r: -r[0]):
            w.writerow([f"{sec:.1f}", status, test])
    print(f"{len(rows)} tests -> {argv[2]}")


if __name__ == "__main__":
    main(sys.argv)
