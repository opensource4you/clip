#!/usr/bin/env python3
"""從 Comet 的 workflow 讀出 Rust、Comet 自己的測試、PyArrow UDF、TPC 和各種檢查怎麼跑，這樣它加測試或改參數時 clip 不用跟著改。

讀的是 pr_build_linux.yml，加上 QUEUE 裡那幾個官方在合併前才跑的，還有每天才跑的其他 Spark 版本、Delta 和 Miri。

用法（在 comet 目錄裡跑）:
  pr_build.py list          每行一組和它的種類 (rust、comet、pyarrow、tpc、checks)，用 tab 分開
  pr_build.py list-nightly  同上，官方每天才跑的，多一欄是要用哪一份編譯好的 Comet（沒有就是 -）
  pr_build.py builds        每天才跑的那些要另外編譯的 Comet：名稱和 Maven 參數，用 tab 分開
  pr_build.py key <Maven 參數>  這個參數編譯出來的 Comet 叫什麼，例如 spark3.5_2.12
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
# 官方每天才跑的 Delta，每個 Spark 版本一次
DELTA = "delta_contrib_test.yml"
# 要有 Docker 才能跑，這裡沒有
DELTA_SKIP = ("contrib-delta-s3",)
# 官方每天才跑的 Miri，檢查 Rust 的記憶體安全
MIRI = "miri.yml"
MIRROR = ".github/actions/maven-central-mirror/action.yaml"


def load(path):
    return yaml.safe_load(pathlib.Path(path).read_text())


def profiles(tier):
    return json.loads(subprocess.check_output([sys.executable, "dev/ci/linux-test-profiles.py", "--profiles", tier]))


def profile():
    found = profiles("pr")
    if len(found) != 1:
        sys.exit(f"PR 上的 Spark 組合不是一種，要更新 clip 的 pr_build.py: {found}")
    return found[0]


def build_key(maven_opts):
    """編譯好的 Comet 用 Spark 和 Scala 版本分，名字跟 Comet 的 artifact 一樣，例如 spark3.5_2.12。"""
    spark = re.search(r"-Pspark-([\d.]+)", maven_opts)[1]
    scala = re.search(r"-Pscala-([\d.]+)", maven_opts)
    if not scala:
        pom = pathlib.Path("pom.xml").read_text()
        scala = re.search(rf"<id>spark-{re.escape(spark)}</id>.*?<scala\.binary\.version>([\d.]+)<", pom, re.S)
    return f"spark{spark}_{scala[1]}"


def nightly():
    """官方每天才跑的：{組: (種類, 用哪一份編譯好的 Comet, 印 script 的函式)}，還有要另外編譯的 {名稱: Maven 參數}。"""
    jobs = load(WORKFLOW)["jobs"]
    suites = jobs["linux-test"]["strategy"]["matrix"]["suite"]
    default = build_key(profile()["maven_opts"])
    found, builds = {}, {}
    for prof in profiles("nightly"):
        key = build_key(prof["maven_opts"])
        builds[key] = prof["maven_opts"]
        for suite in suites:
            found[f"comet-{suite['name']}-{key}"] = ("comet", key, lambda s=suite, p=prof: emit_suite(jobs["linux-test"], s, p))
    path = pathlib.Path(WORKFLOW).with_name(MIRI)
    if path.exists():
        job = load(path)["jobs"]["miri"]
        for row in job["strategy"]["matrix"]["include"]:
            found[f"miri-{slug(row['suite'])}"] = ("checks", "-", lambda j=miri(job), v={f"matrix.{k}": text(x) for k, x in row.items()}: emit_job(j, v))
    path = pathlib.Path(WORKFLOW).with_name(DELTA)
    if not path.exists():
        return found, builds
    workflow = load(path)
    for caller in load(pathlib.Path(WORKFLOW).with_name("ci.yml"))["jobs"].values():
        if not caller.get("uses", "").endswith(f"/{DELTA}"):
            continue
        values = {f"inputs.{k}": str(v) for k, v in caller["with"].items()} | {f"env.{k}": str(v) for k, v in workflow.get("env", {}).items()}
        for name, job in workflow["jobs"].items():
            only = re.fullmatch(r"inputs\.spark == '([\d.]+)'", job.get("if", ""))
            if name in DELTA_SKIP or (only and only[1] != values["inputs.spark"]):
                continue
            job = {**job, "if": "", "env": {**workflow.get("env", {}), **job.get("env", {})}}
            if name == "contrib-delta":
                key = build_key(f"-Pspark-{values['inputs.spark']}")
                # native library 已經用一樣的參數編譯好了，放在 native/target/ci
                steps = [s for s in job["steps"] if "cargo build --profile ci" not in s.get("run", "")]
                if len(steps) != len(job["steps"]) - 1:
                    sys.exit("Delta 的編譯步驟跟預期的不一樣，要更新 clip 的 pr_build.py")
                if key != default:
                    builds.setdefault(key, f"-Pspark-{values['inputs.spark']}")
                found[f"delta-{key}"] = ("delta", key if key != default else "-", lambda j=job | {"steps": steps}, v=values: emit_job(j, v))
            else:
                # 名字裡沒有 delta 的補上，才看得出是哪裡來的
                found[name if "delta" in name else f"delta-{name}"] = ("checks", "-", lambda j=job, v=values: emit_job(j, v))
    return found, builds


def miri(job):
    """編譯工具容器裡都有了。好幾組共用一份 Rust，要輪流裝 nightly。rustup 是 Ubuntu 的套件，不能自己更新。"""
    tmp = os.environ.get("CLIP_TMP", "/tmp")
    steps = [dict(s) for s in job["steps"] if s.get("name") != "Install Build Dependencies"]
    for s in steps:
        if "rustup" in s.get("run", ""):
            s["run"] = f"exec 9> {shlex.quote(tmp + '/../rustup.lock')}\nflock 9\n" + s["run"].replace("toolchain install", "toolchain install --no-self-update")
    # RUSTFLAGS 官方沒有設，不要沿用 run_tests.sh 的
    return {**job, "if": "", "steps": steps, "env": {"RUSTFLAGS": None, "RUNNER_TEMP": tmp, **job.get("env", {})}}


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
SKIP = ("actions/cache", "actions/setup-node@", "actions/setup-python@", "coursier/setup-action@",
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


def emit_suite(job, suite, prof):
    """Comet 自己的一組 Scala 測試，用指定的 Spark 版本。"""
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
    env = job.get("container", {}).get("env", {})
    # 容器預設是 JDK 17
    emit(steps, env if prof["java_version"] == "17" else {**env, "JAVA_HOME": f"/opt/jdk{prof['java_version']}"})


def main(args):
    if args == ["mirror"]:
        if pathlib.Path(MIRROR).exists():
            print("\n".join(fill(s["run"], {}) for s in load(MIRROR)["runs"]["steps"]))
        return
    if len(args) == 2 and args[0] == "key":
        print(build_key(args[1]))
        return
    if args in (["list-nightly"], ["builds"]) or (len(args) == 2 and args[0] == "script"):
        found, builds = nightly()
        if args == ["builds"]:
            print("\n".join(f"{k}\t{v}" for k, v in builds.items()))
        elif args == ["list-nightly"]:
            print("\n".join(f"{g}\t{kind}\t{key}" for g, (kind, key, _) in found.items()))
        elif args[1] in found:
            found[args[1]][2]()
        if args[0] != "script" or args[1] in found:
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
        emit_suite(job, suites[args[1]], profile())
    elif len(args) == 2 and args[0] == "script" and args[1] in others:
        emit_job(*others[args[1]][1:])
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
