#!/usr/bin/env python3
"""把 comet-ci 跑到哪裡寫到 check run，還在跑的時候就看得到，也能用 API 讀。

用法:
  progress.py create                 建立 check run「進度 #<編號>」，印出網址
  progress.py watch <log 的根目錄>   每分鐘看一次，有變就更新，沒變也每 5 分鐘更新一次。一直跑，放在背景
  progress.py finish <輸出目錄> <success|failure|cancelled>

log 的根目錄是 test-comet.sh 的 -l，裡面的 <時間>/ 是 run_tests.sh 的輸出目錄：
status.tsv 是跑完的組，progress.tsv 是正在準備、正在跑和還沒開始的。

要有環境變數 GH_TOKEN (checks: write)。只有這支拿得到，跑測試的容器裡沒有。
"""
import json
import os
import pathlib
import sys
import time
import urllib.request

ID = pathlib.Path("progress.id")


def rows(path):
    try:
        return [r for r in (line.split("\t") for line in path.read_text().splitlines()) if len(r) == 3]
    except OSError:
        return []


def table(title, head, lines):
    return f"### {title}（{len(lines)}）\n\n| 組 | {head} |\n|---|---|\n" + "".join(f"| {a} | {b} |\n" for a, b in lines) + "\n" if lines else ""


def render(out, now):
    """回傳 (標題, 內容)。"""
    done, state = rows(out / "status.tsv") if out else [], rows(out / "progress.tsv") if out else []
    if not done and not state:
        return "正在開始", "正在裝工具和下載原始碼，還沒開始編譯。"
    finished = {name.removeprefix("spark-sql-") for name, _, _ in done}
    part = {k: [(n, int(t)) for s, n, t in state if s == k and n not in finished] for k in ("preparing", "running", "waiting")}
    failed = [(n, f"{int(t) / 60:.0f} 分鐘") for n, r, t in done if r == "failed"]
    passed = [(n, f"{int(t) / 60:.0f} 分鐘") for n, r, t in done if r == "passed"]
    total = len(done) + len(part["running"]) + len(part["waiting"])
    # default 是預設版本，跑 all 就是用這些
    part["preparing"] = [({"comet": "Comet", "default": "預設版本的 Spark 和 Iceberg"}.get(n, n), t) for n, t in part["preparing"]]
    minutes = lambda items: [(n, f"{(now - t) / 60:.0f} 分鐘") for n, t in sorted(items, key=lambda x: x[1])]
    title = f"跑完 {len(done)} / {total} 組，失敗 {len(failed)}"
    if part["running"]:
        title += f"，正在跑 {len(part['running'])} 組"
    elif part["preparing"]:
        title += "，還在下載和編譯"
    text = (table("❌ 失敗", "花了", failed) + table("正在跑", "已經跑了", minutes(part["running"]))
            + table("正在下載和編譯", "已經做了", minutes(part["preparing"])))
    if part["waiting"]:
        text += f"### 還沒開始（{len(part['waiting'])}）\n\n" + "、".join(n for n, _ in part["waiting"]) + "\n\n"
    return title, text + table("✅ 通過", "花了", sorted(passed))


def call(method, path, body):
    env = os.environ
    request = urllib.request.Request(
        f"{env['GITHUB_API_URL']}/repos/{env['GITHUB_REPOSITORY']}/check-runs{path}", json.dumps(body).encode(), method=method,
        headers={"Authorization": "Bearer " + env["GH_TOKEN"], "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def body(out, **more):
    env, now = os.environ, time.time()
    title, text = render(out, now)
    run = f"{env['GITHUB_SERVER_URL']}/{env['GITHUB_REPOSITORY']}/actions/runs/{env['GITHUB_RUN_ID']}"
    what = f"`{env['ACCOUNT']}/{env['BRANCH']}`，{env['SUITE']}，{env.get('MACHINE') or ''}".rstrip("，")
    summary = f"{what}\n\n[這次的 run]({run})，更新於 {time.strftime('%m/%d %H:%M', time.gmtime(now + 8 * 3600))}（台灣時間）"
    return {"output": {"title": title, "summary": summary, "text": text[:65000]}, **more}


def main(argv):
    env = os.environ
    mode = argv[1] if len(argv) > 1 else ""
    if mode == "create":
        made = call("POST", "", body(None, name=f"進度 #{env['GITHUB_RUN_NUMBER']}", head_sha=env["GITHUB_SHA"],
                                     status="in_progress", external_id=env["GITHUB_RUN_ID"]))
        ID.write_text(str(made["id"]))
        print(f"::notice title=進度表::{made['html_url']}")
    elif mode == "watch":
        last, sent = None, 0
        while True:
            time.sleep(float(env.get("POLL", 60)))
            outs = sorted(p for p in pathlib.Path(argv[2]).glob("*/") if p.is_dir())
            out = outs[-1] if outs else None
            # 比對哪幾組在哪個狀態，不比對分鐘數
            key = [rows(out / f) for f in ("status.tsv", "progress.tsv")] if out else None
            if out is None and last:  # 跑完，log 已經被搬走了
                continue
            if key == last and time.time() - sent < 300:
                continue
            try:
                call("PATCH", "/" + ID.read_text(), body(out))
                last, sent = key, time.time()
            except OSError as e:  # 下一分鐘再試，測試不受影響
                print("進度表更新失敗:", e, flush=True)
    elif mode == "finish":
        call("PATCH", "/" + ID.read_text(), body(pathlib.Path(argv[2]), status="completed", conclusion=argv[3]))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv)
