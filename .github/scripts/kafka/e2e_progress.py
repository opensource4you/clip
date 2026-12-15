#!/usr/bin/env python3
"""把 kafka-e2e 的輸出整理成看得出進度的 console，給 GitHub Actions 用。

用法:
    ... | e2e_progress.py build                # ducker-ak up：建 image、啟動容器
    ... | e2e_progress.py test [--parallel N]  # run_tests.sh：ducktape 跑測試

只整理 console，不改變任何結果：完整輸出由呼叫端另外 tee 到 e2e.log，exit code 也由呼叫端決定。
這支腳本自己出錯時會把剩下的輸入原樣印出來，不會讓上游卡住。

build: 每個 Dockerfile STEP 一個收合的 group（標題是 STEP 和開始時已經過的時間），
       看最後一個 group 就知道建到哪；啟動容器的指令收成一個 group。
test:  gradle 等準備輸出收成一個 group。ducktape 開始後，每個測試結束印一行
       `[37/412] PASS <test_id> (2m10s)`；重跑 (deflake) 印一行原因；最後失敗的測試印出錯誤的最後一行，
       完整 traceback 放在收合的 group，並加上 ::error 註記。很久沒有測試結束時，每 10 分鐘印一行還在跑的測試。
       ducktape 的 SESSION REPORT 收成一個 group，前面印一行統計。

ducktape 的格式（0.12 和 0.17 一樣）：
    [INFO:2026-12-15 08:06:58,818]: RunnerClient: <test_id>: on run 1/3
    [INFO:...]: RunnerClient: <test_id>: PASS | FLAKY | FAIL: <訊息，可能多行>   每次嘗試一行
    [INFO:...]: RunnerClient: <test_id>: Data: ...                              測試結束時一定有一行
    [ERROR:...]: <test_id>: Test aborted: <原因> | Test not run: <原因>          runner 放棄的測試，沒有 Data
"""
from collections import defaultdict, deque
from datetime import datetime
import os
import re
import select
import sys
import time

# 測試時可以用環境變數調短
HEARTBEAT_SECONDS = int(os.environ.get("E2E_PROGRESS_HEARTBEAT_SECONDS", "600"))
FAIL_DETAIL_LINES = 60
MAX_ANNOTATIONS = 10

RECORD = re.compile(r"^\[(DEBUG|INFO|WARNING|WARN|ERROR|CRITICAL)[:\s]")
DUCKTAPE_LOG = re.compile(r"^\[(DEBUG|INFO|WARNING|WARN|ERROR|CRITICAL):(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)[,.]\d+\]: (.*)$")
CLIENT_EVENT = re.compile(
    r"^RunnerClient: (?P<id>.+?): (?P<event>on run (?P<run>\d+)/(?P<runs>\d+)|Setting up\.\.\.|Running\.\.\.|"
    r"Tearing down\.\.\.|PASS|FLAKY|IGNORE|FAIL(?:: (?P<msg>.*))?|Data: .*)$")
RUNNER_ABORT = re.compile(r"^(?P<id>\S+): (?P<what>Test aborted|Test not run): (?P<reason>.*)$")
TEST_WARNING = re.compile(r"^\[(WARNING|WARN) - \d{4}-")
DISCOVERED = re.compile(r"^Discovered (\d+) tests to run")
TRIGGERING = re.compile(r"^Triggering test \d+ of (\d+)")
NODES_UNUSED = re.compile(r"^RunnerClient: .+: Test requested \d+ nodes, used only \d+$")
DUCKTAPE_CMD = re.compile(r"exec .*ducker01 .*ducktape ")
BUILD_STEP = re.compile(r"^(\[\d+/\d+\] STEP \d+/\d+: |STEP \d+/\d+: |Step \d+/\d+ : )")

RESET = "\x1b[0m"
COLOR = {"PASS": "\x1b[32m", "FLAKY": "\x1b[33m", "FAIL": "\x1b[31m", "IGNORE": "\x1b[36m"}


def out(text=""):
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


def fmt_duration(seconds):
    seconds = max(0, int(seconds))
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    if h:
        return f"{h}h{m:02d}m"
    if m:
        return f"{m}m{s:02d}s"
    return f"{s}s"


def clip(text, limit):
    text = text.strip()
    return text if len(text) <= limit else text[:limit] + "…"


def escape_command(text):
    """GitHub workflow command 的訊息要跳脫 %、\\r、\\n"""
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def safe_group_title(text):
    # group 標題裡不能有換行，也避免被當成另一個 workflow command
    return text.replace("::", ": :").replace("\r", " ").replace("\n", " ")


def lines(timeout):
    """一行一行讀 stdin；超過 timeout 秒沒有新行時 yield None，讓呼叫端印心跳"""
    fd = sys.stdin.fileno()
    buf = b""
    while True:
        ready, _, _ = select.select([fd], [], [], timeout)
        if not ready:
            yield None
            continue
        chunk = os.read(fd, 65536)
        if not chunk:
            break
        buf += chunk
        *complete, buf = buf.split(b"\n")
        for raw in complete:
            yield raw.decode("utf-8", errors="replace").rstrip("\r")
    if buf:
        yield buf.decode("utf-8", errors="replace").rstrip("\r")


class Groups:
    def __init__(self):
        self.open = False

    def start(self, title):
        self.end()
        out(f"::group::{safe_group_title(title)}")
        self.open = True

    def end(self):
        if self.open:
            out("::endgroup::")
            self.open = False


class Build:
    """ducker-ak up 的輸出：每個 Dockerfile STEP 一個 group"""

    def __init__(self):
        self.groups = Groups()
        self.start = time.monotonic()
        self.phase = "build"
        self.steps = 0
        self.containers = 0

    def elapsed(self):
        return fmt_duration(time.monotonic() - self.start)

    def line(self, line):
        if line is None:
            return
        if self.phase == "build":
            if BUILD_STEP.match(line):
                self.steps += 1
                self.groups.start(f"{clip(line, 150)}  (+{self.elapsed()})")
            elif line.startswith("ducker_up: Bringing up"):
                self.groups.end()
                out(f"image 準備好了，用時 {self.elapsed()}")
                out(line)
                self.phase = "up"
                self.groups.start("啟動容器的指令")
                return
            elif not self.groups.open:
                # 第一個 STEP 之前的輸出 (build 指令本身、拉 base image) 放在自己的 group
                self.groups.start("建 ducker image" if self.steps == 0 else "建 ducker image (續)")
            out(line)
        else:
            if re.search(r" run .*--name ducker\d+", line):
                self.containers += 1
            out(line)

    def finish(self):
        self.groups.end()
        if self.phase == "up":
            out(f"啟動了 {self.containers} 個容器，總用時 {self.elapsed()}")


class Test:
    """run_tests.sh 的輸出：每個測試結束印一行進度"""

    def __init__(self, parallel=None):
        self.groups = Groups()
        self.phase = "prep"
        self.parallel = parallel
        self.total = None
        self.done = 0
        self.counts = defaultdict(int)
        self.started_at = None
        self.last_progress = time.monotonic()
        # 同一個 test_id 可能同時跑好幾份 (--repeat)，所以都用 deque
        self.starts = defaultdict(deque)       # test_id -> (容器時間, 本機時間)
        self.statuses = defaultdict(deque)     # test_id -> 這一份最後一次嘗試的狀態
        self.fail_detail = {}                  # test_id -> 最後一次失敗的訊息 (多行)
        self.capture = None                    # 正在收的 FAIL 訊息 (list)
        self.skip_continuation = False         # 略過的多行 log (測試自己的 WARNING) 的後續行
        self.held_rule = None                  # SESSION REPORT 前面那行 =====
        self.report = []
        self.annotations = 0
        self.tail = deque(maxlen=60)

    # ---------- 共用 ----------
    def counter(self):
        total = str(self.total) if self.total else "?"
        return f"[{str(self.done).rjust(len(total))}/{total}]"

    def running(self):
        return sum(len(q) for q in self.starts.values())

    def progress(self, status, test_id, duration, note=""):
        self.done += 1
        self.counts[status] += 1
        self.last_progress = time.monotonic()
        extra = fmt_duration(duration) if duration is not None else "?"
        if note:
            extra += f"，{note}"
        out(f"{self.counter()} {COLOR.get(status, '')}{status:<5}{RESET} {test_id} ({extra})")

    def fail_lines(self, test_id, reason_lines):
        text = [l for l in reason_lines if l.strip()]
        if not text:
            return
        last = clip(text[-1], 300)
        out(f"        └ {last}")
        if self.annotations < MAX_ANNOTATIONS:
            self.annotations += 1
            out(f"::error title=e2e FAIL::{escape_command(test_id + chr(10) + last)}")
        if len(text) > 1:
            self.groups.start(f"失敗原因：{test_id}")
            for l in text[-FAIL_DETAIL_LINES:]:
                out(l)
            self.groups.end()

    def heartbeat(self):
        if self.phase != "tests" or time.monotonic() - self.last_progress < HEARTBEAT_SECONDS:
            return
        self.last_progress = time.monotonic()
        now = time.monotonic()
        running = [(now - q[0][1], tid) for tid, q in self.starts.items() if q]
        msg = f"{self.counter()} 還在跑 {self.running()} 個測試"
        if self.started_at is not None:
            msg += f"，測試已開始 {fmt_duration(now - self.started_at)}"
        if running:
            age, tid = max(running)
            msg += f"；跑最久的是 {tid} ({fmt_duration(age)})"
        out(msg)

    # ---------- 各階段 ----------
    def line(self, line):
        # 沒進度但 log 一直在吐 (例如測試自己的 WARNING) 時也要印心跳
        self.heartbeat()
        if line is None:
            return
        self.tail.append(line)
        if self.phase == "report":
            self.report.append(line)
            return
        if self.phase == "prep":
            if DUCKTAPE_CMD.search(line) or DUCKTAPE_LOG.match(line):
                self.groups.end()
                self.phase = "tests"
                self.started_at = time.monotonic()
                self.last_progress = self.started_at
                if DUCKTAPE_CMD.search(line):
                    out(line)
                    return
            else:
                if not self.groups.open:
                    self.groups.start("準備 (gradle systemTestLibs 等)")
                out(line)
                return
        self.tests_line(line)

    def tests_line(self, line):
        # 收 FAIL 訊息的後續行 (traceback)
        if self.capture is not None:
            if not RECORD.match(line):
                self.capture.append(line)
                return
            self.capture = None
        if self.skip_continuation:
            if not RECORD.match(line):
                return
            self.skip_continuation = False

        if self.held_rule is not None:
            rule, self.held_rule = self.held_rule, None
            if line.startswith("SESSION REPORT"):
                self.phase = "report"
                self.report = [rule, line]
                return
            out(rule)
        if line and set(line) == {"="}:
            self.held_rule = line
            return
        if line.startswith("SESSION REPORT"):
            self.phase = "report"
            self.report = [line]
            return

        if TEST_WARNING.match(line):
            # 測試自己的 logger 印的 WARNING (例如停 service 失敗)，多半是雜訊，完整的在 e2e.log 和 results
            self.skip_continuation = True
            return
        m = DUCKTAPE_LOG.match(line)
        if not m:
            # 測試自己 print 的東西和 thread 的 traceback；ducktape 開始跑之後就不印 (完整的在 e2e.log)。
            # 之前的 (例如 ducktape 參數錯誤) 照印；ducktape 中途掛掉時 finish() 會印最後幾行
            if self.total is None:
                out(line)
            return
        level, ts, msg = m.groups()
        try:
            ts = datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            ts = None

        if msg.startswith("RunnerClient: Loading test "):
            return
        if level in ("WARNING", "WARN") and NODES_UNUSED.match(msg):
            # @cluster 要太多節點；Job Summary 已經有整理好的表 (KAFKA-21758)
            return
        if msg and set(msg) == {"~"}:
            return

        d = DISCOVERED.match(msg)
        if d:
            self.total = int(d.group(1))
            par = f"，max-parallel {self.parallel}" if self.parallel else ""
            out(f"共 {self.total} 個測試{par}，每個測試結束印一行，完整輸出在 artifact 的 e2e.log")
            return
        t = TRIGGERING.match(msg)
        if t:
            if self.total is None:
                self.total = int(t.group(1))
            return
        if msg.startswith(("starting test run with session id", "running ")) and level == "INFO":
            return

        if level == "INFO":
            e = CLIENT_EVENT.match(msg)
            if e:
                self.client_event(e, ts)
                return

        if level in ("ERROR", "CRITICAL"):
            a = RUNNER_ABORT.match(msg)
            if a:
                tid = a.group("id")
                start = self.starts[tid].popleft() if self.starts[tid] else None
                if self.statuses[tid]:
                    self.statuses[tid].popleft()
                duration = (ts - start[0]).total_seconds() if start and start[0] and ts else None
                self.progress("FAIL", tid, duration, a.group("what"))
                self.fail_lines(tid, [a.group("reason")])
                return
        out(line)

    def client_event(self, e, ts):
        tid, event = e.group("id"), e.group("event")
        if e.group("run"):
            run, runs = int(e.group("run")), int(e.group("runs"))
            if run == 1:
                self.starts[tid].append((ts, time.monotonic()))
            else:
                # 上一次嘗試失敗，ducktape 要重跑
                if self.statuses[tid]:
                    self.statuses[tid].pop()
                reason = [l for l in self.fail_detail.get(tid, []) if l.strip()]
                why = f"：{clip(reason[-1], 200)}" if reason else ""
                out(f"        ↻ 重跑 {run}/{runs} {tid}{why}")
            return
        if event in ("Setting up...", "Running...", "Tearing down..."):
            return
        if event.startswith("Data:"):
            status = self.statuses[tid].popleft() if self.statuses[tid] else "?"
            start = self.starts[tid].popleft() if self.starts[tid] else None
            if start and start[0] and ts:
                duration = (ts - start[0]).total_seconds()
            elif start:
                duration = time.monotonic() - start[1]
            else:
                duration = None
            note = ""
            if status == "FLAKY":
                note = "重跑後才通過"
            self.progress(status, tid, duration, note)
            if status == "FAIL":
                self.fail_lines(tid, self.fail_detail.get(tid, []))
            return
        status = "FAIL" if event.startswith("FAIL") else event
        self.statuses[tid].append(status)
        if status == "FAIL":
            self.capture = [e.group("msg") or ""]
            self.fail_detail[tid] = self.capture

    def finish(self):
        if self.held_rule is not None:
            out(self.held_rule)
        self.groups.end()
        if self.phase == "prep":
            out("::error::ducktape 沒有開始跑，下面是最後幾行輸出 (完整的在 artifact 的 e2e.log)")
            for l in self.tail:
                out(l)
            return
        stats = {}
        for l in self.report[:20]:
            m = re.match(r"^(run time|tests run|passed|flaky|failed|ignored):\s+(.*)$", l)
            if m:
                # 只取最前面的統計；後面每個測試也有自己的 run time
                stats.setdefault(m.group(1), m.group(2).strip())
        if stats:
            out(f"ducktape 跑完：{stats.get('tests run', '?')} 個測試，passed {stats.get('passed', '?')}、"
                f"flaky {stats.get('flaky', '?')}、failed {stats.get('failed', '?')}、"
                f"ignored {stats.get('ignored', '?')}，用時 {stats.get('run time', '?')}")
        else:
            counts = "、".join(f"{k} {v}" for k, v in sorted(self.counts.items()))
            out(f"::warning::沒看到 ducktape 的 SESSION REPORT。目前結束 {self.done} 個測試 ({counts or '無'})，"
                f"還在跑 {self.running()} 個。下面是最後幾行輸出")
            for l in self.tail:
                out(l)
        if self.report:
            self.groups.start("ducktape SESSION REPORT (每個測試的狀態、耗時和錯誤)")
            for l in self.report:
                out(l)
            self.groups.end()
            # run_tests.sh 在 ducktape 之後印的訊息 (例如 ducker-ak test failed) 不要藏在 group 裡
            for l in self.report[-5:]:
                if l.startswith("ducker"):
                    out(l)


def main(argv):
    mode = argv[1] if len(argv) > 1 else ""
    if mode == "build":
        handler = Build()
    elif mode == "test":
        parallel = None
        if len(argv) > 3 and argv[2] == "--parallel":
            parallel = argv[3]
        handler = Test(parallel)
    else:
        sys.stderr.write(__doc__)
        return 2
    stream = lines(min(60, HEARTBEAT_SECONDS))
    try:
        for line in stream:
            handler.line(line)
        handler.finish()
    except Exception as e:  # 整理失敗時不能吃掉輸出：關掉 group，剩下的原樣印出來
        out("::endgroup::")
        out(f"::warning::e2e_progress.py 整理輸出時出錯 ({type(e).__name__}: {e})，以下是原始輸出")
        for line in stream:
            if line is not None:
                out(line)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
