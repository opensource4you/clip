#!/usr/bin/env python3
"""從 Comet 的 pr_build_linux.yml 讀出 Rust 測試和 Comet 自己的測試怎麼跑，這樣它加測試或改參數時 clip 不用跟著改。

用法（在 comet 目錄裡跑）:
  pr_build.py list          印出有哪些組: rust、comet-scans、comet-shuffle ...
  pr_build.py script <組>   印出這組的 bash script，內容是官方 workflow 的 run 步驟，不含快取和上傳
  pr_build.py maven-opts    印出 PR 上用的 Maven 參數

看不懂的寫法會直接失敗，不會少跑測試還顯示通過。
"""
import json
import pathlib
import re
import shlex
import subprocess
import sys

import yaml

WORKFLOW = ".github/workflows/pr_build_linux.yml"


def load(path):
    return yaml.safe_load(pathlib.Path(path).read_text())


def profile():
    found = json.loads(subprocess.check_output([sys.executable, "dev/ci/linux-test-profiles.py", "--profiles", "pr"]))
    if len(found) != 1:
        sys.exit(f"PR 上的 Spark 組合不是一種，要更新 clip 的 pr_build.py: {found}")
    return found[0]


def fill(script, values):
    script = re.sub(r"\$\{\{\s*(.+?)\s*\}\}", lambda m: values.get(m[1], m[0]), script)
    if "${{" in script:
        sys.exit(f"看不懂的 workflow 寫法，要更新 clip 的 pr_build.py:\n{script}")
    return script


def emit(steps, env):
    """跟 GitHub 一樣：每個步驟一個 bash -e -o pipefail，步驟之間用 GITHUB_ENV 傳環境變數，失敗就停。"""
    print('set -euo pipefail\nexport GITHUB_ENV=$(mktemp)')
    for name, value in env.items():
        print(f"export {name}={shlex.quote(str(value))}")
    for name, script, step_env in steps:
        prefix = " ".join(f"{k}={shlex.quote(str(v))}" for k, v in step_env.items())
        print(f"\necho {shlex.quote('##[step] ' + name)}")
        print(f"env {prefix} bash --noprofile --norc -eo pipefail -c {shlex.quote(script)}")
        print('while IFS= read -r line; do export "${line?}"; done < "$GITHUB_ENV"; : > "$GITHUB_ENV"')


def main(args):
    job = load(WORKFLOW)["jobs"]["linux-test"]
    suites = {f"comet-{s['name']}": s for s in job["strategy"]["matrix"]["suite"]}
    if args == ["list"]:
        print("\n".join(["rust", *suites]))
    elif args == ["maven-opts"]:
        print(profile()["maven_opts"])
    elif args == ["script", "rust"]:
        steps = load(".github/actions/rust-test/action.yaml")["runs"]["steps"]
        emit([(s["name"], fill(s["run"], {}), s.get("env", {})) for s in steps if "run" in s], {})
    elif len(args) == 2 and args[0] == "script" and args[1] in suites:
        suite, prof = suites[args[1]], profile()
        action = load(".github/actions/java-test/action.yaml")["runs"]["steps"]
        run = [s for s in action if s.get("name") == "Run specified tests"]
        if len(run) != 1:
            sys.exit("java-test 沒有「Run specified tests」這一步，要更新 clip 的 pr_build.py")
        steps = [(run[0]["name"], fill(run[0]["run"], {"inputs.suites": suite["value"], "inputs.maven_opts": prof["maven_opts"]}),
                  run[0].get("env", {}))]
        # 只在某一組跑的額外步驟，例如 scans 的 Lance driver
        for s in (s for s in job["steps"] if "run" in s):
            when = s.get("if", "")
            values = {"matrix.profile.name": prof["name"], "matrix.suite.name": suite["name"]}
            terms = [re.fullmatch(r"(matrix\.\w+\.name) == '([^']*)'", t.strip()) for t in when.split("&&")] if when else []
            if not all(terms):
                sys.exit(f"看不懂的條件，要更新 clip 的 pr_build.py: {when}")
            if all(values.get(t[1]) == t[2] for t in terms):
                steps.append((s["name"], fill(s["run"], values), s.get("env", {})))
        emit(steps, job.get("container", {}).get("env", {}))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
