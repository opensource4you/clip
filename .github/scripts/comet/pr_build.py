#!/usr/bin/env python3
"""從 Comet 的 pr_build_linux.yml 讀出 Rust、Comet 自己的測試、TPC 和各種檢查怎麼跑，這樣它加測試或改參數時 clip 不用跟著改。

用法（在 comet 目錄裡跑）:
  pr_build.py list          每行一組和它的種類 (rust、comet、tpc、checks)，用 tab 分開
  pr_build.py script <組>   印出這組的 bash script，內容是官方 workflow 的 run 步驟，不含快取和上傳
  pr_build.py maven-opts    印出 PR 上用的 Maven 參數
  pr_build.py mirror        印出改用 Maven Central 鏡像站的 bash script，環境變數寫到 GITHUB_ENV。分支沒有這個設定時不印

看不懂的寫法會直接失敗，不會少跑測試還顯示通過。
"""
import itertools
import json
import pathlib
import re
import shlex
import subprocess
import sys

import yaml

WORKFLOW = ".github/workflows/pr_build_linux.yml"
MIRROR = ".github/actions/maven-central-mirror/action.yaml"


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
    print('set -euo pipefail\nexport GITHUB_ENV=$(mktemp) GITHUB_OUTPUT=$(mktemp) GITHUB_WORKSPACE=$PWD')
    for name, value in env.items():
        print(f"export {name}={shlex.quote(str(value))}")
    for name, script, step_env in steps:
        prefix = " ".join(f"{k}={shlex.quote(str(v))}" for k, v in step_env.items())
        print(f"\necho {shlex.quote('##[step] ' + name)}")
        print(f"env {prefix} bash --noprofile --norc -eo pipefail -c {shlex.quote(script)}")
        print('while IFS= read -r line; do export "${line?}"; done < "$GITHUB_ENV"; : > "$GITHUB_ENV"')


def slug(value):
    return re.sub(r"[^a-z0-9.]+", "-", str(value).lower()).strip("-")


def other_jobs(jobs):
    """Rust 和 Comet 測試以外的 job，例如格式檢查、TPC-H：{組: (種類, job, 要代入的值)}。

    種類是 tpc（要用編譯好的 native library）或 checks（只要原始碼）。官方加新的 job 時會自己出現在這裡。
    """
    found = {}
    for key, job in jobs.items():
        if key in ("build-native", "linux-test", "linux-test-rust"):
            continue
        needs = job.get("needs", [])
        kind = "tpc" if "build-native" in ([needs] if isinstance(needs, str) else needs) else "checks"
        name = key.removeprefix("verify-benchmark-results-")
        matrix = job.get("strategy", {}).get("matrix", {})
        for picked in itertools.product(*matrix.values()):
            values = {"inputs.profiles": "pr"}
            parts = [name]
            for axis, value in zip(matrix, picked):
                fields = value if isinstance(value, dict) else {}
                values |= {f"matrix.{axis}.{k}": str(v) for k, v in fields.items()} or {f"matrix.{axis}": str(value)}
                parts.append(slug(fields.get("name", value)))
            found["-".join(parts)] = (kind, job, values)
    return found


# 在這裡一定成立的條件：是 PR，不是只更新快取，而且沒有快取
TRUE = re.compile(r"!inputs\.cache-refresh-only|inputs\.profiles != 'nightly'|steps\.[\w-]+\.outputs\.cache-hit != 'true'")
# 只在 main 上存快取
SAVE_CACHE = "github.ref == 'refs/heads/main' && "
# 容器裡已經有的東西，或這裡用不到的
SKIP = ("actions/cache", "actions/setup-node@", "coursier/setup-action@",
        "./.github/actions/setup-builder", "./.github/actions/download-artifact-retry")


def applies(condition):
    condition = str(condition).removeprefix("${{").removesuffix("}}").strip()
    if condition.startswith(SAVE_CACHE):
        return False
    if condition and not all(TRUE.fullmatch(t.strip()) for t in condition.split("&&")):
        sys.exit(f"看不懂的條件，要更新 clip 的 pr_build.py: {condition}")
    return True


def emit_job(job, values):
    applies(job.get("if", ""))
    env = {**job.get("container", {}).get("env", {}), **job.get("env", {})} if isinstance(job.get("container"), dict) else dict(job.get("env", {}))
    steps = []
    for s in job["steps"]:
        name, uses, given = s.get("name", s.get("uses")), s.get("uses", ""), s.get("with", {})
        if not applies(s.get("if", "")):
            continue
        if "run" in s:
            steps.append((name, fill(s["run"], values), {k: fill(str(v), values) for k, v in s.get("env", {}).items()}))
        elif uses.startswith("actions/checkout@"):
            if "repository" in given:
                url, path = f"https://github.com/{given['repository']}", given["path"]
                ref = shlex.quote(str(given.get("ref", "HEAD")))
                steps.append((name, f"rm -rf {shlex.quote(path)}; git init -q {shlex.quote(path)}; cd {shlex.quote(path)}; "
                                    f"git fetch -q --depth 1 {shlex.quote(url)} {ref}; git checkout -q FETCH_HEAD", {}))
        elif not uses.startswith(SKIP):
            sys.exit(f"看不懂的步驟，要更新 clip 的 pr_build.py: {uses}")
        if "jdk-version" in given:
            env["JAVA_HOME"] = f"/opt/jdk{fill(str(given['jdk-version']), values)}"
    emit(steps, env)


def main(args):
    if args == ["mirror"]:
        if pathlib.Path(MIRROR).exists():
            print("\n".join(fill(s["run"], {}) for s in load(MIRROR)["runs"]["steps"]))
        return
    jobs = load(WORKFLOW)["jobs"]
    job, others = jobs["linux-test"], other_jobs(jobs)
    suites = {f"comet-{s['name']}": s for s in job["strategy"]["matrix"]["suite"]}
    if args == ["list"]:
        print("\n".join(["rust\trust", *(f"{g}\tcomet" for g in suites), *(f"{g}\t{kind}" for g, (kind, _, _) in others.items())]))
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
    elif len(args) == 2 and args[0] == "script" and args[1] in others:
        emit_job(*others[args[1]][1:])
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
