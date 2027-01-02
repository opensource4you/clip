#!/usr/bin/env bash
# 讓 GCP 上每台 runner 一開機就排好自動關機，當作保險：GARM 沒把機器刪掉、或 job 根本沒開始時，機器也不會一直開著。
#
# 在 GCP 的 garm 那台跑，可以重跑。時間寫在下面的 limits，比 workflow 的 timeout-minutes 長，正常跑完的 job 不會碰到。
# 測試腳本有 sudo，要取消還是取消得掉。外掛支援 max_run_duration 之後 (cloudbase/garm-provider-gcp#157)，改成由 GCP 控制比較好。
# 只影響之後新開的機器，正在跑的不會動。其他 extra specs 照舊。
# 加新的 scale set、或 workflow 的時間上限改長時，改 limits 再跑一次。
set -euo pipefail

# scale set 的名字 -> 開機後幾分鐘關機
limits='{
  "kafka-junit-gcp": 660,
  "kafka-e2e-gcp": 1500,
  "kafka-e2e-32-gcp": 1500,
  "comet-ci-gcp": 300,
  "comet-ci-128-gcp": 300,
  "kafka-long-run-gcp": 720,
  "kafka-long-run-c2d-gcp": 720
}'

LIMITS=$limits python3 - <<'PY'
import base64, json, os, subprocess, sys

KEY, NAME = "pre_install_scripts", "poweroff"


def garm(*args):
    return json.loads(subprocess.run(["garm-cli", "scaleset", *args, "--format", "json"],
                                     check=True, stdout=subprocess.PIPE, text=True).stdout)


def specs(scale_set):
    return scale_set.get("extra_specs") or {}


limits = json.loads(os.environ["LIMITS"])
found = {s["name"]: s for s in garm("list")}
failed = [f"GARM 裡沒有 {name}" for name in limits if name not in found]
failed += [f"{name} 不在 limits 裡，沒有設自動關機" for name in found if name not in limits]

for name, minutes in limits.items():
    if name not in found:
        continue
    scale_set_id = str(found[name]["id"])
    before = specs(garm("show", scale_set_id))
    # cloud-init 每台新機器開機跑一次，在裝 runner 之前
    script = f"#!/bin/bash\nshutdown -P +{minutes}\n"
    want = {**before, KEY: {**before.get(KEY, {}), NAME: base64.b64encode(script.encode()).decode()}}
    print(f"== {name}（ID {scale_set_id}）：開機 {minutes / 60:g} 小時後關機")
    print("   改之前", json.dumps(before, ensure_ascii=False))
    if want != before:
        garm("update", scale_set_id, "--extra-specs", json.dumps(want))
    after = specs(garm("show", scale_set_id))
    print("   改之後", json.dumps(after, ensure_ascii=False))
    if after != want:
        failed.append(f"{name} 改完的內容不對，用「改之前」那行改回去")

print("\n".join(["", "有問題："] + failed) if failed else "\n全部設好了，之後新開的機器會自己關機。")
sys.exit(bool(failed))
PY
