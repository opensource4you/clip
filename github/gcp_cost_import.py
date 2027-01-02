#!/usr/bin/env python3
"""把 gcp_costs/ 裡的帳單 CSV 轉成費用頁讀的 JSON。community-prs workflow 每次產生網頁時會跑。

步驟看 gcp_costs/README.md。檔名隨意，日期和標籤鍵都看檔案內容：
  team         各組花多少，一定要有。總額只看這份
  pr           每組底下的明細，連到 GitHub。值是 org_repo_編號，例如 sgl-project_sglang_57179
  clip-runner  clip 的 runner。值是 scale set 的名字，開頭是組名和 workflow，例如 kafka-e2e-gcp 算在 kafka，
               連到 kafka-e2e.yml，kafka-long-run-gcp 連到 long-run.yml。同一個 workflow 的不同機器合成一項
後兩種少了只是看不到明細。同一天出現在好幾份裡時，只用最新的那份（資料到最後面的），不會加兩次。
"""
import argparse, csv, datetime as dt, json, os, pathlib, re, sys, urllib.request
from collections import defaultdict
from decimal import Decimal as D

DAY, LABEL, RAW = "日期", "標籤", "未經捨入的小計 ($)"
DETAIL = ("clip-runner", "pr")
ORGS = ("sgl-project", "cruise-control-for-kafka")   # 名稱裡有 - 的 org，寫成 org-repo-編號 時才切得對
WORKFLOWS = sorted((p.stem for p in (pathlib.Path(__file__).resolve().parent.parent / ".github/workflows").glob("*.yml")), key=len, reverse=True)
# 這天以前的 team 和 pr 標籤是事後補的，GCP 上沒有。之後下載的檔案包含這幾天時，還是用補好的那兩份
RELABELED, RELABELED_THROUGH = "2026-12-relabeled-", "2026-12-29"
NOT_TEAMS = {"long-run"}   # 貼錯的 team 標籤，不是真的組，跟沒貼的一起算在「其他」
NOTE = "數字從 GCP 帳單報表手動匯入，不是每天自動更新。"

def github(path):
    req = urllib.request.Request("https://api.github.com/repos/" + path, headers={"Authorization": f"Bearer {os.environ['GH_TOKEN']}"})
    with urllib.request.urlopen(req, timeout=30) as f: return json.load(f)

def read(path):
    """回傳 (標籤鍵, {(日, 標籤值): 費用})"""
    keys, out = set(), defaultdict(D)
    with open(path, encoding="utf-8-sig", newline="") as f:
        r = csv.DictReader(f)
        if not {DAY, LABEL, RAW} <= set(r.fieldnames or []): raise ValueError(f"欄位不對，分組依據要選「日期 > 標籤」：{r.fieldnames}")
        for row in r:
            try: day = dt.date.fromisoformat(row[DAY] or "").isoformat()
            except ValueError: continue   # 頁尾的合計列
            k, _, v = (row[LABEL] or "").partition(":")
            if k: keys.add(k)
            out[day, v] += D(row[RAW].replace(",", ""))
    # 整份都沒有標籤，代表那段時間沒有機器貼，略過也不會少什麼
    if len(keys) != 1 or keys - {"team", *DETAIL}: raise ValueError(f"標籤鍵要選 team、pr 或 clip-runner，現在是 {sorted(keys) or '空白'}")
    return keys.pop(), out

def pr_link(x):
    """org_repo_編號 -> 說明和 PR 網址。也收 org-repo-編號"""
    org = next((o for o in ORGS if x.startswith(o + "-")), None)
    m = re.fullmatch(r"([a-z0-9-]+)_(.+)_(\d+)", x) or re.fullmatch(rf"({org or '[a-z0-9]+'})-(.+)-(\d+)", x)
    if not m: return None
    text = f"{m[2]} #{m[3]}"
    try:   # 有 token（在 workflow 裡）就把 PR 標題也寫上，抓不到只顯示編號
        if os.environ.get("GH_TOKEN"): text += "：" + github(f"{m[1]}/{m[2]}/pulls/{m[3]}")["title"]
    except (OSError, ValueError, KeyError) as e: print(f"::warning::{text} 的標題抓不到：{e}")
    return {"text": text, "link": f"https://github.com/{m[1]}/{m[2]}/pull/{m[3]}"}

def which_team(x, days, out):
    """報表一次只能分一個標籤，所以屬於哪一組看金額：每天都放得下的組裡，選名稱出現在標籤值裡的，再來是金額剛好一樣的，還是分不出來就不猜"""
    left = lambda t, d: out.get((d, t, "other"), D(0))
    fit = [t for t in sorted({t for _, t, _ in out if t}) if all(left(t, d) + D("0.01") >= v for d, v in days.items())]
    for pick in ([t for t in fit if t in x], [t for t in fit if all(abs(left(t, d) - v) < D("0.01") for d, v in days.items())], fit):
        if len(pick) == 1: return pick[0]

def month(team, extra, links):
    """一個月的 {(日, 組, 項目): 費用}。明細只是把錢從那一組的「其他」搬到項目裡，總額不變"""
    out = defaultdict(D)
    for (day, t), v in team.items(): out[day, t, "other"] += v
    teams = sorted({t for _, t in team if t}, key=len, reverse=True)
    for key in DETAIL:
        days = defaultdict(dict)
        for (day, x), v in extra[key].items():
            if x and v > 0 and not (key == "clip-runner" and x.startswith(tuple(t + "-" for t in NOT_TEAMS))): days[x][day] = v
        for x, cost in sorted(days.items()):
            t = next((t for t in teams if x.startswith(t + "-")), None) if key == "clip-runner" else which_team(x, cost, out)
            link = pr_link(x) if key == "pr" else None
            if key == "pr" and not link: print(f"::warning::pr:{x} 看不懂，要寫成 org_repo_編號"); continue
            if not t: print(f"::warning::{key}:{x} 分不出是哪一組，沒列成明細"); continue
            if link: links[f"pr:{x}"] = link
            item = f"{key}:{x}"
            if key == "clip-runner" and (w := next((w for w in WORKFLOWS if (x + "-").startswith((w + "-", f"{t}-{w}-"))), None)):
                item = f"clip-runner:{w}"; links[item] = {"text": f"clip 跑的 {w.removeprefix(t + '-')} 測試", "link": f"https://github.com/opensource4you/clip/actions/workflows/{w}.yml"}
            for day, v in cost.items():
                move = min(v, max(out[day, t, "other"], D(0))); out[day, t, "other"] -= move; out[day, t, item] += move
                if v - move > D("0.05"): print(f"::warning::{day} 的 {key}:{x} 比 {t} 剩下的多 {v - move}，多的不算。各份最好同時下載")
    return out

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dir", nargs="?", default="gcp_costs"); ap.add_argument("-o", "--out", default="gcp_costs.json")
    a = ap.parse_args()
    data, dup, files = defaultdict(lambda: defaultdict(dict)), defaultdict(set), []   # data[標籤鍵][日] = {標籤值: 費用}
    for p in sorted(pathlib.Path(a.dir).glob("*.csv")):
        try: files.append((p.name, *read(p)))
        except (ValueError, ArithmeticError) as e: print(f"::warning::略過 {p.name}：{e}")   # 放錯檔案時頁面照用其他份
    # 舊的先放、新的蓋過去，一天一天換，所以時間範圍重疊或分段下載都可以
    for name, key, rows in sorted(files, key=lambda f: (max((d for d, _ in f[2]), default=""), sum(f[2].values()), f[0])):
        days = defaultdict(lambda: defaultdict(D))
        for (day, v), cost in rows.items():
            if key != "clip-runner" and day <= RELABELED_THROUGH and not name.startswith(RELABELED): continue
            days[day]["" if key == "team" and v in NOT_TEAMS else v] += cost
        for day, vals in days.items():
            if day in data[key]: dup[key].add(day)
            data[key][day] = vals
    for key, days in dup.items(): print(f"{key} 有 {len(days)} 天重複（{min(days)} 到 {max(days)}），用比較新的檔案")
    def part(key, m): return {(day, v): c for day, vals in data[key].items() if day[:7] == m for v, c in vals.items()}
    names = sorted({day[:7] for day in data["team"]})
    if not names: sys.exit(f"{a.dir} 裡沒有 team 標籤的 CSV")
    rows, links = [], {}
    for m in names:
        team = part("team", m); got = month(team, {k: part(k, m) for k in DETAIL}, links)
        rows += [{"day": d, "team": t, "item": i, "cost": round(float(v), 4), "promo": 0} for (d, t, i), v in sorted(got.items()) if abs(v) >= D("0.0001")]
        s = defaultdict(D)
        for (_, t), v in team.items(): s[t or "其他"] += v
        print(m, "總額", round(float(sum(team.values())), 2), {k: round(float(v), 2) for k, v in s.items()})
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump({"through": max(data["team"]), "currency": "USD", "rows": rows, "note": NOTE, "links": links}, f, ensure_ascii=False)

if __name__ == "__main__": main()
