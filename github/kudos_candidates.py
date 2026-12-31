#!/usr/bin/env python3
"""從 gh_activity.py 的快取整理出「最近 N 天」每個人可以寫進 kudos.json 的素材，給人（或 Claude）寫稱讚句用。

kudos.json 的句子不是程式產生的：這支只負責把素材挑出來，並對照現有的 kudos.json 告訴你
  - 哪些句子連到的 PR / review 已經掉出時間窗（該刪）
  - 哪些人在窗內有新素材、但還沒有句子或句子不到 3 句（該補）
句子本身還是要讀過 PR 才寫，原則見 README.md 的「kudos.json」一節。

用法：
  python gh_activity.py --cache-pull                    # 先把 clip Release 上的快取拉下來
  python kudos_candidates.py                            # 最近 60 天，輸出 markdown 到 stdout
  python kudos_candidates.py --days 60 --until 2026-12-18 --out /tmp/kudos-candidates.md
  python kudos_candidates.py --prune                    # 直接把掉出時間窗的句子從 kudos.json 拿掉

只讀快取（~/.cache/gh_activity/pr/，或 GH_ACTIVITY_CACHE / --cache-dir），不打 GitHub API。
快取裡只有被 gh_activity.py 抓過的 PR；還沒補過基本資料的舊檔案（見 gh_activity.py --backfill）標題會是空的，寫句子前自己去看。
"""
import argparse
import glob
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
BOTS = re.compile(r"\[bot\]$|^(github-actions|dependabot|codecov|asfgit|asf-ci)$")
PR_URL = re.compile(r"github\.com/([^/]+/[^/]+)/pull/(\d+)")
API_URL = re.compile(r"api\.github\.com/repos/([^/]+/[^/]+)/pulls/(\d+)")


def login(o):
    return ((o or {}).get("user") or {}).get("login") or ""


def pr_ref(data):
    """從快取內容認出這是哪個 PR（owner/repo#number）。"""
    d = data.get("detail") or {}
    for url in [d.get("html_url")] + [x.get("html_url") for x in data.get("reviews") or []] \
            + [x.get("pull_request_url") for x in data.get("review_comments") or []]:
        m = PR_URL.search(url or "") or API_URL.search(url or "")
        if m:
            return f"{m.group(1)}#{m.group(2)}"
    return None


def details(c):
    """PR 的作者、標題、日期、描述。只被 review 過的 PR 沒有 detail，就用每個 PR 都會存的基本資料（pr）。"""
    m = c.get("pr") or {}
    basic = {"title": m.get("title"), "user": {"login": m.get("author")}, "state": "open" if m.get("state") == "open" else "closed",
             "html_url": m.get("url"), **{k: m.get(k) for k in ("created_at", "merged_at", "closed_at")}} if m else {}
    return {**basic, **((c.get("data") or {}).get("detail") or {})}


def day(ts):
    return (ts or "")[:10]


def opened_day(data):
    """PR 是哪天開的。只被 review 過的 PR 快取裡常沒有 detail，就拿最早的一筆 review、留言或 commit 的日期代替。"""
    d = data.get("detail") or {}
    if d.get("created_at"):
        return day(d["created_at"])
    stamps = [r.get("submitted_at") for r in data.get("reviews") or []]
    stamps += [c.get("created_at") for c in (data.get("review_comments") or []) + (data.get("issue_comments") or [])]
    stamps += [((c.get("commit") or {}).get("author") or {}).get("date") for c in data.get("commits") or []]
    stamps = [x for x in stamps if x]
    return day(min(stamps)) if stamps else ""


def clip(s, n):
    s = re.sub(r"\s+", " ", re.sub(r"<!--.*?-->", "", s or "", flags=re.S)).strip()
    return s if len(s) <= n else s[:n] + "…"


def collect(cache_dir, users, since, until, old_before=""):
    """回傳 {login: {ref: {"authored": {...} 或 None, "reviews": [...]}}}。
    authored：自己開的 PR，在窗內 merged、在窗內開而還開著，或在窗內關掉的。
    關掉但沒 merge 的標成 closed：YuniKorn 這類由 committer 直接 commit 的 repo 常是這樣，寫之前確認有沒有進 default branch。
    reviews：在窗內對別人的 PR 送出的 review 與 inline 留言（自己的 PR 不算）。
    在 old_before 之前就開的 PR 上的 review 不收：那是在舊 PR 上追問（例如 2019 年 merge 的 PR），
    不是 review 正在進行的貢獻，寫成稱讚句會連到一個看起來和他無關的舊 PR。"""
    users_l = {u.lower(): u for u in users}
    out = {}
    files = glob.glob(os.path.join(cache_dir, "pr", "*.json"))
    for path in files:
        try:
            with open(path) as f:
                c = json.load(f)
            data = dict(c["data"], detail=details(c))
        except (ValueError, KeyError, OSError):
            continue
        ref = pr_ref(data)
        if not ref:
            continue
        d = data.get("detail") or {}
        author = login(d)
        title = d.get("title") or ""
        opened = opened_day(data)
        if author.lower() in users_l:
            merged, created, closed = day(d.get("merged_at")), day(d.get("created_at")), day(d.get("closed_at"))
            state = "merged" if merged else "open" if d.get("state") == "open" else "closed"
            when = {"merged": merged, "open": created, "closed": closed}[state]
            if since <= when <= until:
                e = out.setdefault(users_l[author.lower()], {}).setdefault(ref, {"title": title, "reviews": []})
                e["authored"] = {"state": state, "date": when,
                                 "body": clip(d.get("body"), 600)}
        acts = [(login(r), day(r.get("submitted_at")), r.get("state"), r.get("body"))
                for r in data.get("reviews") or []]
        acts += [(login(c), day(c.get("created_at")), "INLINE", (c.get("path") or "") + ": " + (c.get("body") or ""))
                 for c in data.get("review_comments") or []]
        if old_before and opened and opened < old_before:
            acts = []
        for who, when, state, body in acts:
            u = users_l.get(who.lower())
            if not u or BOTS.search(who) or (author and who.lower() == author.lower()):
                continue
            if not (since <= when <= until):
                continue
            e = out.setdefault(u, {}).setdefault(ref, {"title": title, "reviews": []})
            e.setdefault("pr_author", author)
            e.setdefault("opened", opened)
            e["reviews"].append({"date": when, "state": state, "body": clip(body, 400)})
    return out


def main():
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cache-dir", default=os.environ.get("GH_ACTIVITY_CACHE")
                    or os.path.join(os.path.expanduser("~"), ".cache", "gh_activity"))
    ap.add_argument("--people-file", default=os.path.join(HERE, "people_all.json"))
    ap.add_argument("--kudos", default=os.path.join(HERE, "kudos.json"))
    ap.add_argument("--days", type=int, default=60, help="時間窗長度，預設 60 天")
    ap.add_argument("--until", default=today, help="時間窗最後一天（YYYY-MM-DD），預設今天（UTC）")
    ap.add_argument("--old-pr-days", type=int, default=365,
                    help="窗開始前超過這麼多天就開的 PR，上面的 review 不算素材（預設 365；0 表示不過濾）")
    ap.add_argument("--out", help="markdown 寫到這個檔，預設 stdout")
    ap.add_argument("--prune", action="store_true", help="把連到窗外（或快取裡找不到）的句子從 kudos.json 拿掉")
    args = ap.parse_args()

    until = args.until
    since = (datetime.strptime(until, "%Y-%m-%d") - timedelta(days=args.days - 1)).strftime("%Y-%m-%d")
    with open(args.people_file) as f:
        cfg = json.load(f)
    users = cfg["users"] if isinstance(cfg, dict) else cfg
    kudos = {}
    if os.path.exists(args.kudos):
        with open(args.kudos) as f:
            kudos = json.load(f)

    old_before = (datetime.strptime(since, "%Y-%m-%d") - timedelta(days=args.old_pr_days)).strftime("%Y-%m-%d") \
        if args.old_pr_days > 0 else ""
    found = collect(args.cache_dir, users, since, until, old_before)
    newest = max((r["date"] for refs in found.values() for e in refs.values()
                  for r in ([e["authored"]] if e.get("authored") else []) + e["reviews"]), default="")

    # 對照 kudos.json：句子連到的 ref 在窗內還有這個人的活動才留
    stale, kept = [], {}
    for who, lines in kudos.items():
        live = found.get(who, {})
        for line in lines:
            if line.get("ref") in live:
                kept.setdefault(who, []).append(line)
            else:
                stale.append((who, line))

    lines = [f"# kudos 素材 {since} ~ {until}", "",
             f"快取裡最新一筆窗內活動：{newest or '（無）'}。比今天早很多的話，先跑 gh_activity.py 更新快取再推回去。", "",
             f"窗內有活動的人：{len(found)}；kudos.json 現有 {len(kudos)} 人 {sum(len(v) for v in kudos.values())} 句，"
             f"其中 {len(stale)} 句連到窗外。", ""]
    if stale:
        lines += ["## 掉出時間窗的句子（--prune 會刪）", ""]
        lines += [f"- {w} `{l.get('ref')}` {l.get('text')}" for w, l in stale] + [""]
    lines += ["## 每個人的素材", "", "已有句子的 ref 標 ✓。每人寫 2 到 3 句，挑具體、有份量的；修錯字這類太小的不寫。", ""]
    for who in sorted(found, key=str.lower):
        have = {l.get("ref") for l in kept.get(who, [])}
        lines.append(f"### {who}（現有 {len(have)} 句）")
        refs = found[who]
        order = sorted(refs, key=lambda r: (not refs[r].get("authored"), r))
        for ref in order:
            e = refs[ref]
            mark = " ✓" if ref in have else ""
            if e.get("authored"):
                a = e["authored"]
                lines.append(f"- PR {ref}{mark} [{a['state']} {a['date']}] {e['title']}")
                if a["body"]:
                    lines.append(f"  - 描述：{a['body']}")
            if e["reviews"]:
                lines.append(f"- review {ref}{mark}（作者 {e.get('pr_author') or '?'}，{e.get('opened') or '?'} 開的）{e['title']}")
                for r in sorted(e["reviews"], key=lambda r: r["date"])[:6]:
                    if r["body"] or r["state"] != "COMMENTED":
                        lines.append(f"  - {r['date']} {r['state']}: {r['body']}")
        lines.append("")
    text = "\n".join(lines)
    if args.out:
        with open(args.out, "w") as f:
            f.write(text)
    else:
        sys.stdout.write(text)

    if args.prune and stale:
        with open(args.kudos, "w") as f:
            json.dump(kept, f, ensure_ascii=False, indent=1)
            f.write("\n")
    print(f"{since} ~ {until}：{len(found)} 人有素材，kudos.json 有 {len(stale)} 句在窗外"
          + ("（已刪）" if args.prune and stale else ""), file=sys.stderr)


if __name__ == "__main__":
    main()
