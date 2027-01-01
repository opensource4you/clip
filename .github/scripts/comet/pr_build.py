#!/usr/bin/env python3
"""從 Comet 的 workflow 讀出 Rust、Comet 自己的測試、PyArrow UDF、TPC 和各種檢查怎麼跑，這樣它加測試或改參數時 clip 不用跟著改。

讀的是 pr_build_linux.yml，加上 QUEUE 裡那幾個官方在合併前才跑的。

用法（在 comet 目錄裡跑）:
  pr_build.py list          每行一組和它的種類 (rust、comet、pyarrow、tpc、checks)，用 tab 分開
  pr_build.py script <組>   印出這組的 bash script，內容是官方 workflow 的 run 步驟，不含快取和上傳
  pr_build.py maven-opts    印出 PR 上用的 Maven 參數
  pr_build.py mirror        印出改用 Maven Central 鏡像站的 bash script，環境變數寫到 GITHUB_ENV。分支沒有這個設定時不印

看不懂的寫法會直接失敗，不會少跑測試還顯示通過。
"""
import itertools
import json
import os
import pathlib
import re
import shlex
import subprocess
import sys

import yaml

WORKFLOW = ".github/workflows/pr_build_linux.yml"
# 官方在合併前才跑的 workflow，這裡先跑：{檔名: 種類}。分支太舊沒有的就跳過
QUEUE = {"pyarrow_udf_test.yml": "pyarrow", "delta_build_gate.yml": "checks", "pr_benchmark_check.yml": "checks"}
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
        print(f"unset {name}" if value is None else f"export {name}={shlex.quote(str(value))}")
    for name, script, step_env in steps:
        prefix = " ".join(f"{k}={shlex.quote(str(v))}" for k, v in step_env.items())
        print(f"\necho {shlex.quote('##[step] ' + name)}")
        print(f"env {prefix} bash --noprofile --norc -eo pipefail -c {shlex.quote(script)}")
        print('while IFS= read -r line; do export "${line?}"; done < "$GITHUB_ENV"; : > "$GITHUB_ENV"')


def slug(value):
    return re.sub(r"[^a-z0-9.]+", "-", str(value).lower()).strip("-")


def text(value):
    return str(value).lower() if isinstance(value, bool) else str(value)


def other_jobs(jobs, queue_kind=None):
    """Rust 和 Comet 測試以外的 job，例如格式檢查、TPC-H：{組: (種類, job, 要代入的值)}。

    種類是 tpc（要用編譯好的 native library）或 checks（只要原始碼），QUEUE 裡的另外指定。官方加新的 job 時會自己出現在這裡。
    """
    found = {}
    for key, job in jobs.items():
        if key in ("build-native", "linux-test", "linux-test-rust"):
            continue
        needs = job.get("needs", [])
        kind = queue_kind or ("tpc" if "build-native" in ([needs] if isinstance(needs, str) else needs) else "checks")
        name = key.removeprefix("verify-benchmark-results-")
        matrix = job.get("strategy", {}).get("matrix", {})
        if set(matrix) == {"include"}:
            for row in matrix["include"]:
                found[f"{name}-{slug(row['name'])}"] = (kind, job, {f"matrix.{k}": text(v) for k, v in row.items()})
            continue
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


def applies(condition, values):
    condition = str(condition).removeprefix("${{").removesuffix("}}").strip()
    if condition.startswith(SAVE_CACHE):
        return False
    if values.get(condition) in ("true", "false"):
        return values[condition] == "true"
    if condition and not all(TRUE.fullmatch(t.strip()) for t in condition.split("&&")):
        sys.exit(f"看不懂的條件，要更新 clip 的 pr_build.py: {condition}")
    return True


def local(script):
    """官方每個 job 各用一台機器，路徑寫死也不會撞到，這裡要換成這一組自己的。

    Python 用容器裡的版本，官方是 3.11。pytest 加上 JUnit 報告，summary 才列得出失敗的測試。
    """
    numbers = itertools.count(1)
    script = script.replace("/tmp/venv", f"{os.environ.get('CLIP_TMP', '/tmp')}/venv")
    script = script.replace("python3.11", f"python3.{sys.version_info.minor}")
    return re.sub(r"-m pytest\b", lambda m: f"{m[0]} --junitxml=target/surefire-reports/TEST-pytest-{next(numbers)}.xml", script)


def emit_job(job, values):
    applies(job.get("if", ""), values)
    env = {**job.get("container", {}).get("env", {}), **job.get("env", {})} if isinstance(job.get("container"), dict) else dict(job.get("env", {}))
    steps = []
    for s in job["steps"]:
        name, uses, given = s.get("name", s.get("uses")), s.get("uses", ""), s.get("with", {})
        if not applies(s.get("if", ""), values):
            continue
        if "run" in s:
            steps.append((name, local(fill(s["run"], values)), {k: local(fill(str(v), values)) for k, v in s.get("env", {}).items()}))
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
    for name, kind in QUEUE.items():
        path = pathlib.Path(WORKFLOW).with_name(name)
        if not path.exists():
            continue
        workflow = load(path)
        for group, (_, queue_job, values) in other_jobs(workflow["jobs"], kind).items():
            # 沒有寫 RUSTFLAGS 的就是用預設值，不要沿用 run_tests.sh 的
            env = {"RUSTFLAGS": None, **workflow.get("env", {}), **queue_job.get("env", {})}
            others[group] = (kind, {**queue_job, "env": env}, values)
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
