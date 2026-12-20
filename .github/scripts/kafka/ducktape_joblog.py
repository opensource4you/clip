#!/usr/bin/env python3
"""從 kafka-e2e 的 job log 重建測試結果，給 publish-results 在沒有 artifact 時用。

用法: ducktape_joblog.py <job log> <輸出目錄>

runner 被外部關掉時 (VM 被刪、runner service 被停)，GitHub runner 會跳過後面所有步驟，連 `if: always()`
的 Summary 和 upload-artifact 也不跑，所以沒有 report.json 可以讀 (run 50587683666)。
但 console 是即時傳回 GitHub 的，e2e_progress.py 每個測試結束印的那一行還在 job log 裡：
    2026-12-20T06:56:48.1629649Z [ 801/1333] PASS  <test_id> (1m53s)
這支腳本讀這些行，輸出跟平常一樣的兩個檔案：
    summary.md  統計、中斷的時間和原因、失敗/flaky 的測試、最慢的 10 個
    tests.csv   seconds,status,test（由慢到快），格式跟 ducktape_durations.py 一樣
只有已經結束的測試；中斷時還在跑和還沒開始的測試 console 上沒有，只算得出數量。
"""
import csv
import pathlib
import re
import sys

TIMESTAMP = re.compile(r"^\ufeff?(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)\.\d+Z ")
ANSI = re.compile(r"\x1b\[[0-9;]*m")
RESULT = re.compile(r"^\[\s*(\d+)/(\d+|\?)\] (PASS|FLAKY|FAIL|IGNORE)\s+(\S+) \((.*)\)$")
DURATION = re.compile(r"^(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?$")
TOTAL = re.compile(r"^共 (\d+) 個測試")
FAIL_REASON = re.compile(r"^\s+└ (.*)$")
# actions/runner 的 JobRunner.cs：runner 收到 SIGINT/SIGTERM 或作業系統關機時印的訊息
SHUTDOWN = re.compile(r"^##\[error\](The runner has received a shutdown signal.*|Operating system is shutting down.*)$")
CANCELED = "##[error]The operation was canceled."


def seconds(text):
    """'1m53s'、'2h03m'、'46s' -> 秒；看不懂 (例如 '?') 回傳 None"""
    m = DURATION.match(text)
    if not m or not any(m.groups()):
        return None
    h, mi, s = (int(g or 0) for g in m.groups())
    return h * 3600 + mi * 60 + s


def fmt_seconds(sec):
    m, s = divmod(int(sec), 60)
    return f"{m}m{s:02d}s" if m else f"{s}s"


def parse(path):
    results = []          # [status, test_id, seconds 或 None, 錯誤訊息]
    info = {"total": None, "shutdown": None, "canceled": None, "last": None}
    with open(path, errors="replace") as f:
        for raw in f:
            raw = raw.rstrip("\n")
            ts = TIMESTAMP.match(raw)
            line = ANSI.sub("", raw[ts.end():] if ts else raw)
            when = ts.group(1) + "Z" if ts else None
            m = RESULT.match(line)
            if m:
                extra = m.group(5).split("，", 1)[0]
                results.append([m.group(3), m.group(4), seconds(extra), ""])
                if m.group(2) != "?":
                    info["total"] = int(m.group(2))
                info["last"] = when
                continue
            t = TOTAL.match(line)
            if t:
                info["total"] = int(t.group(1))
                continue
            r = FAIL_REASON.match(line)
            if r and results and results[-1][0] == "FAIL" and not results[-1][3]:
                results[-1][3] = r.group(1)
                continue
            s = SHUTDOWN.match(line)
            if s and info["shutdown"] is None:
                info["shutdown"] = (when, s.group(1))
            elif line == CANCELED and info["canceled"] is None:
                info["canceled"] = when
    return results, info


def write_summary(results, info, out):
    count = {s: sum(1 for r in results if r[0] == s) for s in ("PASS", "FAIL", "FLAKY", "IGNORE")}
    total = info["total"]
    lines = ["### 從 job log 重建的結果（這次 run 沒有 artifact）", ""]
    if info["shutdown"]:
        when, why = info["shutdown"]
        lines.append(f"- 中斷：{when} runner 被外部要求關閉（VM 被刪或關機、或 runner service 被停）。"
                     f"runner 的訊息：`{why}`")
    elif info["canceled"]:
        lines.append(f"- 中斷：{info['canceled']} 測試步驟被取消")
    done = len(results)
    if total:
        lines.append(f"- 已結束 {done}/{total} 個測試，{total - done} 個沒有結果（中斷時還在跑或還沒開始）")
    else:
        lines.append(f"- 已結束 {done} 個測試（log 裡沒有測試總數）")
    lines.append(f"- passed {count['PASS']}, **failed {count['FAIL']}**, flaky {count['FLAKY']}, ignored {count['IGNORE']}")
    if info["last"]:
        lines.append(f"- 最後一個結束的測試：{info['last']}")
    lines.append("- 只有 console 上的結果，沒有各節點的 log 和 ducktape 的 report")
    lines.append("")
    bad = [r for r in results if r[0] in ("FAIL", "FLAKY")]
    if bad:
        lines += ["| status | test | error |", "|---|---|---|"]
        for status, test, _, err in sorted(bad, key=lambda r: (r[0] != "FAIL", r[1])):
            lines.append(f"| {status} | `{test}` | {err.replace('|', chr(92) + '|')} |")
        lines.append("")
    timed = sorted((r for r in results if r[2] is not None), key=lambda r: -r[2])[:10]
    if timed:
        lines += [f"<details><summary>最慢的 {len(timed)} 個測試</summary>", "",
                  "| 耗時 | 狀態 | test |", "|---|---|---|"]
        lines += [f"| {fmt_seconds(sec)} | {status} | `{test}` |" for status, test, sec, _ in timed]
        lines += ["", "</details>", ""]
    out.write_text("\n".join(lines) + "\n")


def write_csv(results, out):
    with open(out, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["seconds", "status", "test"])
        for status, test, sec, _ in sorted(results, key=lambda r: -(r[2] or 0)):
            w.writerow([f"{sec or 0:.1f}", status.lower(), test])


def main(argv):
    if len(argv) != 3:
        sys.stderr.write(__doc__)
        return 2
    results, info = parse(argv[1])
    out = pathlib.Path(argv[2])
    out.mkdir(parents=True, exist_ok=True)
    write_summary(results, info, out / "summary.md")
    write_csv(results, out / "tests.csv")
    print(f"{len(results)} tests from the job log -> {out}/summary.md, tests.csv")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
