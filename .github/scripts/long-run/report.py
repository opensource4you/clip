#!/usr/bin/env python3
"""把 long-run 的進度寫到 check run，跑到一半也能用 API 讀到。

用法: report.py <狀態目錄> <結果目錄> create | update | finish

要有環境變數 GH_TOKEN (checks: write)。內容是公開的。
"""
import datetime
import json
import os
import pathlib
import shutil
import sys
import urllib.request

LIMIT = 60_000   # check run 的 text 最多 65535 字


def tail(path, limit):
    try:
        data = path.read_bytes()[-limit * 4:].decode(errors="replace")
    except OSError:
        return ""
    return data[-limit:]


def block(text):
    return "```\n" + text.replace("```", "'''").strip("\n") + "\n```\n"


def call(method, url, body):
    req = urllib.request.Request(url, json.dumps(body).encode(), method=method, headers={
        "Authorization": "Bearer " + os.environ["GH_TOKEN"], "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def main(argv):
    state, results, mode = pathlib.Path(argv[1]), pathlib.Path(argv[2]), argv[3]
    env = os.environ
    now = datetime.datetime.now(datetime.timezone.utc)
    deadline = datetime.datetime.fromtimestamp(int((state / "deadline").read_text()), datetime.timezone.utc)
    code = tail(state / "exit", 10).strip()
    free = shutil.disk_usage(results).free / 1e9
    mem = {k: int(v.split()[0]) // 1048576 for k, v in
           (line.split(":") for line in open("/proc/meminfo")) if k in ("MemTotal", "MemAvailable")}
    run = f"{env['GITHUB_SERVER_URL']}/{env['GITHUB_REPOSITORY']}/actions/runs/{env['GITHUB_RUN_ID']}"
    status = (f"結束，結束碼 {code}" if code else "被停掉" if (state / "cut").exists() else "執行中")
    summary = (f"{status}，更新於 {now:%F %T} UTC，時限 {deadline:%F %T} UTC\n\n"
               f"- {' '.join(env['DESCRIPTION'].split())}：{env['REPO']}@{env['REVISION']} {env['SCRIPT']}（{env['MACHINE']}）\n"
               f"- run: {run}\n- load {' '.join(f'{x:.1f}' for x in os.getloadavg())}（{os.cpu_count()} 核）、"
               f"記憶體剩 {mem['MemAvailable']} / {mem['MemTotal']} GB、磁碟剩 {free:.0f} GB\n")

    text = ""
    if (state / "ask.meta").exists():
        rc, sha, when = (state / "ask.meta").read_text().split()
        text += f"## clip-ask {sha}（{when}，結束碼 {rc}）\n\n" + block(tail(state / "ask.out", 25_000))
    progress = tail(results / ("summary.md" if code and (results / "summary.md").exists() else "progress.md"), 15_000)
    if progress:
        text += "## 進度\n\n" + progress + "\n"
    text += "## run.log 最後一段\n\n" + block(tail(results / "run.log", LIMIT - 1000 - len(text)))

    body = {"output": {"title": status, "summary": summary, "text": text}}
    api = f"{env['GITHUB_API_URL']}/repos/{env['GITHUB_REPOSITORY']}/check-runs"
    if mode == "create":
        body |= {"name": f"long-run #{env['GITHUB_RUN_NUMBER']}", "head_sha": env["GITHUB_SHA"],
                 "status": "in_progress", "external_id": env["GITHUB_RUN_ID"]}
        made = call("POST", api, body)
        (state / "check").write_text(str(made["id"]))
        print("進度：", made["html_url"])
        return
    if mode == "finish":
        body |= {"status": "completed", "conclusion": "success" if code == "0" else "neutral" if not code else "failure"}
    call("PATCH", f"{api}/{(state / 'check').read_text()}", body)


if __name__ == "__main__":
    main(sys.argv)
