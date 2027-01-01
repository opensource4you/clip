#!/usr/bin/env python3
"""整理 junit_rounds.sh 的結果，印出 Markdown 摘要（給 GITHUB_STEP_SUMMARY 用）。

用法: junit_rounds.py <結果目錄> <要跑的輪數> [--traces]

列出跑完幾輪、每個失敗的測試在幾輪裡失敗幾次（例外和測試裡的行號），以及最慢的 10 個測試。
--traces 改成印每種失敗第一次的 stack trace（印到 job log，從 API 就讀得到，不用下載 artifact）。
"""
import collections
import pathlib
import re
import sys
import xml.etree.ElementTree as ET

MAX_ROWS = 50
MAX_TRACES, TRACE_LINES = 20, 60


def cell(text, limit=200):
    """表格裡的一格：壓成一行，避開會弄壞表格的字元。"""
    text = " ".join(text.split())
    text = text[:limit] + ("…" if len(text) > limit else "")
    return text.replace("|", "\\|").replace("<", "&lt;").replace("`", "'")


def short(name):
    """ClusterTest 的名字後面有一長串設定，表格裡只留 [編號] 和 Type，完整的名字在 --traces。"""
    return cell(re.sub(r"(\[\d+\] Type=[\w-]+), .*", r"\1", name))


def where(classname, trace):
    """stack trace 裡第一個屬於這個測試 class 的位置，例如 FooTest.java:123。"""
    simple = classname.rsplit(".", 1)[-1].split("$")[0]
    m = re.search(rf"\(({re.escape(simple)}\.(?:java|scala):\d+)\)", trace)
    if not m:  # 繼承來的測試，行號在父類別
        m = re.search(r"\((\w+Test\w*\.(?:java|scala):\d+)\)", trace)
    return m.group(1) if m else ""


def gradle_error(log):
    m = re.search(r"^\* What went wrong:\n(.*?)(?=^\* Try:|\Z)", log, re.S | re.M)
    return m.group(1).strip() if m else "\n".join(log.splitlines()[-5:])


def main(argv):
    out, wanted = pathlib.Path(argv[1]), int(argv[2])
    runs, times = collections.Counter(), collections.defaultdict(list)
    traces = {}   # (測試, 位置) -> (輪, stack trace)
    fails = collections.defaultdict(list)   # 測試 -> [(輪, 例外, 位置)]
    done, cut, broken, cut_failed = [], [], {}, set()
    for d in sorted((p for p in out.iterdir() if p.name.isdigit()), key=lambda p: int(p.name)):
        n, rc = int(d.name), (d / "rc").read_text().strip() if (d / "rc").exists() else "cut"
        log = (d / "gradle.log").read_text(errors="replace") if (d / "gradle.log").exists() else ""
        if rc == "cut":
            cut.append(n)
            cut_failed.update((n, m) for m in re.findall(r"^Gradle Test Run .*Test Executor \d+ > (.*) FAILED$", log, re.M))
            continue
        done.append(n)
        failed_here = False
        for xml in d.glob("**/TEST-*.xml"):
            try:
                suite = ET.parse(xml).getroot()
            except ET.ParseError as e:
                broken[n] = f"{xml.name} 讀不了：{e}"
                continue
            for case in suite.iter("testcase"):
                if case.find("skipped") is not None:
                    continue
                cls = case.get("classname", "")
                key = (cls, case.get("name", ""))
                runs[key] += 1
                times[key].append(float(case.get("time") or 0))
                # 先看 is not None：沒有子元素的 Element 當成 bool 是 False
                bad = next((e for e in (case.find("failure"), case.find("error")) if e is not None), None)
                if bad is not None:
                    failed_here = True
                    trace = bad.text or ""
                    traces.setdefault((key, where(cls, trace)), (n, trace))
                    fails[key].append((n, bad.get("message") or trace.split("\n", 1)[0], where(cls, trace)))
        if rc != "0" and not failed_here:
            broken[n] = gradle_error(log)

    if "--traces" in argv:
        for ((cls, name), _), (n, trace) in list(traces.items())[:MAX_TRACES]:
            print(f"----- 第 {n} 輪 {cls} > {name}")
            print("\n".join(trace.splitlines()[:TRACE_LINES]), "\n")
        return

    bad_rounds = {n for v in fails.values() for n, _, _ in v} | set(broken)
    print(f"- 跑完 **{len(done)} / {wanted} 輪**，失敗 **{len(bad_rounds)}** 輪"
          + (f"，另外 {len(cut)} 輪時間到被停掉，不算" if cut else ""))
    print(f"- 測試：{len(runs)} 個，總共執行 {sum(runs.values())} 次，失敗 {sum(map(len, fails.values()))} 次\n")
    if fails:
        print("### 失敗\n\n| 測試 | 失敗 / 執行 | 例外 | 位置 | 哪幾輪 |\n|---|---|---|---|---|")
        rows = sorted(fails.items(), key=lambda kv: -len(kv[1]))
        for (cls, name), v in rows[:MAX_ROWS]:
            kinds = collections.defaultdict(list)
            for n, msg, at in v:
                kinds[(cell(re.sub(r"\d{6,}", "N", msg)), at)].append(n)
            for (msg, at), ns in sorted(kinds.items(), key=lambda kv: -len(kv[1])):
                shown = ", ".join(map(str, ns[:10])) + (" …" if len(ns) > 10 else "")
                print(f"| `{cell(cls.rsplit('.', 1)[-1])}` {short(name)} | {len(ns)} / {runs[(cls, name)]} | {msg} | {at} | {shown} |")
        if len(rows) > MAX_ROWS:
            print(f"\n還有 {len(rows) - MAX_ROWS} 個，見 artifact")
        print()
    if cut_failed:
        print("### 被停掉的那幾輪裡，停掉之前已經失敗的\n")
        for n, name in sorted(cut_failed)[:MAX_ROWS]:
            print(f"- 第 {n} 輪：{short(name)}")
        print()
    if broken:
        print("### 不是測試失敗，是 Gradle 出錯 (例如測試 JVM 掛掉)\n")
        for n, msg in list(broken.items())[:5]:
            print(f"第 {n} 輪：\n```\n{msg[:2000]}\n```")
        if len(broken) > 5:
            print(f"還有 {len(broken) - 5} 輪")
        print()
    if done and not bad_rounds:
        print("全部通過 :tada:\n")
    if times:
        print("### 最慢的測試 (秒)\n\n| 測試 | 平均 | 最短 | 最長 |\n|---|---|---|---|")
        avg = sorted(((sum(t) / len(t), k, t) for k, t in times.items()), reverse=True)
        for a, (cls, name), t in avg[:10]:
            print(f"| `{cell(cls.rsplit('.', 1)[-1])}` {short(name)} | {a:.1f} | {min(t):.1f} | {max(t):.1f} |")


if __name__ == "__main__":
    main(sys.argv)
