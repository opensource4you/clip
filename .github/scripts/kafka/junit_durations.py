#!/usr/bin/env python3
"""讀 Gradle 的 JUnit XML，輸出各測試 class 和 method 的耗時（CSV），給 publish-results workflow 用。

用法:
  junit_durations.py <kafka 目錄> <輸出目錄> [--top-methods N]

輸出:
  classes.csv   每個 class 一列：seconds,suite_seconds,tests,task,class（依 seconds 由慢到快）
  methods.csv   最慢的 N 個 method：seconds,task,class,method（預設 500）

class 的 seconds 是它所有 <testcase> 時間的總和（重跑的也算），也就是實際花在跑測試上的時間。
suite_seconds 是 <testsuite time>，包含 class 層級的 setup；但有測試重跑時，它會一路算到重跑那輪結束，
數字會大很多，所以不拿來排序。
開了 retry 時同一個 method 會有多筆 <testcase>，methods.csv 取最久的那次。
"""
import argparse
import csv
import pathlib
import xml.etree.ElementTree as ET


def main():
    p = argparse.ArgumentParser()
    p.add_argument("kafka_dir")
    p.add_argument("out_dir")
    p.add_argument("--top-methods", type=int, default=500)
    args = p.parse_args()

    root = pathlib.Path(args.kafka_dir)
    classes, methods, work = {}, {}, {}
    for xml in sorted(root.glob("**/build/test-results/*/TEST-*.xml")):
        # metadata/build/test-results/test/TEST-x.xml -> :metadata:test
        rel = xml.relative_to(root).parts
        idx = rel.index("build")
        task = ":" + ":".join(rel[:idx] + (rel[idx + 2],))
        try:
            suite = ET.parse(xml).getroot()
        except ET.ParseError:
            continue
        name = suite.get("name", "")
        sec = float(suite.get("time") or 0)
        tests = int(suite.get("tests") or 0)
        old = classes.get((task, name))
        if old is None or sec > old[0]:
            classes[(task, name)] = (sec, tests)
        work[(task, name)] = work.get((task, name), 0.0)
        for case in suite.iter("testcase"):
            key = (task, case.get("classname", ""), case.get("name", ""))
            t = float(case.get("time") or 0)
            methods[key] = max(methods.get(key, 0.0), t)
            work[(task, name)] += t

    out = pathlib.Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "classes.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["seconds", "suite_seconds", "tests", "task", "class"])
        for key in sorted(classes, key=lambda k: -work[k]):
            sec, tests = classes[key]
            w.writerow([f"{work[key]:.1f}", f"{sec:.1f}", tests, *key])
    with open(out / "methods.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["seconds", "task", "class", "method"])
        for (task, cls, name), sec in sorted(methods.items(), key=lambda kv: -kv[1])[: args.top_methods]:
            w.writerow([f"{sec:.1f}", task, cls, name])
    print(f"{len(classes)} classes, {len(methods)} methods -> {out}")


if __name__ == "__main__":
    main()
