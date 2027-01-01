#!/usr/bin/env python3
"""The Fellowship page: who is a fellow now, in which track, for which months.

  python3 fellowship.py <readme checkout>/fellowship --out site/fellowship.html --json site/fellowship.json

Everything comes from the public nomination files in opensource4you/readme, fellowship/<track>/<github-id>.md:
the date, who nominated, and the suggested level. Whether and when TAIONE paid is not recorded there, so the
page only speaks of nominations. A nomination counts for MONTHS months at BASE a month, starting the month after
it is dated (one dated in October covers November to January). Level 3 萬 and a later 加發 1 萬 are the same
thing, written two ways: the month after that nomination gets the extra.
"""
import argparse
import glob
import json
import os
import re
import sys

from community_prs import HERE, dispatch_target, esc, refresh_link, shell, taipei_now

MONTHS = 3
BASE = 2       # 萬 a month
REPO = "https://github.com/opensource4you/readme"
DESC = f"TAIONE「AI 開源新勢力」計畫的 fellow，依 track 分組。資料來自公開的提名紀錄，從提名的下個月起算 {MONTHS} 個月。"

# open at the newest months, and say so only when there is something to scroll to
SCROLL = """
(function(){
  var box=document.querySelector('.months'); if(!box||box.scrollWidth<=box.clientWidth+1) return;
  document.getElementById('swipe').hidden=false; box.scrollLeft=box.scrollWidth;
})();
"""


def number(ym):
    """'2026-10' -> months since year 0, so months can be counted with plain arithmetic"""
    return int(ym[:4]) * 12 + int(ym[5:7]) - 1


def ym(m):
    return f"{m // 12}-{m % 12 + 1:02d}"


def first(nomination):
    """the first month a nomination pays for: the one after its date"""
    return number(nomination["date"]) + 1


def label(m, year=True):
    return (f"{m // 12}/" if year else "") + str(m % 12 + 1)


def parse(text):
    """[{date, by, level | extra}], newest first. Reads the format in use (提名人 X · 建議等級 2 萬) and the one in the README's template."""
    out = []
    for part in re.split(r"^## +", text, flags=re.M)[1:]:
        lines = [line.strip() for line in part.splitlines() if line.strip()]
        date = re.match(r"(20\d\d)-(0[1-9]|1[0-2])-\d\d\b", lines[0]) if lines else None
        if not date:
            continue
        head = "\n".join(lines[1:4])
        by = re.search(r"提名人[：:\s]\s*([^·\n]+)", head)
        level, extra = re.search(r"建議等級[：:\s]\s*(\d+)\s*萬", head), re.search(r"加發\s*(\d+)\s*萬", head)
        if level or extra:
            out.append({"date": date[0], "by": by[1].strip() if by else "", **({"level": int(level[1])} if level else {"extra": int(extra[1])})})
    return sorted(out, key=lambda n: n["date"], reverse=True)


def load(root):
    fellows = []
    for path in sorted(glob.glob(os.path.join(root, "*", "*.md"))):
        track, login = os.path.basename(os.path.dirname(path)), os.path.basename(path)[:-3]
        if login.lower() == "readme":
            continue
        with open(path, encoding="utf-8") as f:
            noms = parse(f.read())
        amounts = {}      # {month: 萬}
        for n in noms:
            for i in range(MONTHS if "level" in n else 0):
                amounts[first(n) + i] = min(n["level"], BASE)
        for n in noms:    # after every base amount is in place
            extra = n["extra"] if "extra" in n else n["level"] - BASE
            if extra > 0:
                amounts[first(n)] = amounts.get(first(n), 0) + extra
        if not amounts:
            print(f"::warning::{track}/{login}.md: no nomination with a date and a level", file=sys.stderr)
            continue
        fellows.append({"login": login, "track": track, "url": f"{REPO}/blob/main/fellowship/{track}/{login}.md", "nominations": noms, "months": sorted(amounts), "amounts": amounts})
    return fellows


def spans(months):
    """'2026/10 到 12 月' for each unbroken run of months"""
    runs = []
    for m in months:
        if runs and m == runs[-1][1] + 1:
            runs[-1][1] = m
        else:
            runs.append([m, m])
    return "、".join(label(a) + ("" if a == b else f" 到 {label(b, a // 12 != b // 12)}") + " 月" for a, b in runs)


def raised(f, m):
    """title="" text for a month above BASE: when it was nominated and by whom"""
    return "、".join(f"{n['date']} {n['by']} 提名" for n in f["nominations"] if first(n) == m)


def money(f, m):
    n = f["amounts"][m]
    return f'<b class="amt more" title="{esc(raised(f, m))}">{n} 萬</b>' if n > BASE else f'<b class="amt">{n} 萬</b>'


def table(name, fellows, cols, now):
    heads = "".join(f'<th class="mo{" now" if m == now else ""}"{" aria-current=date" if m == now else ""}>{f"<small>{m // 12}</small> " if len(cols) > 12 and (m == cols[0] or m % 12 == 0) else ""}{m % 12 + 1}<span> 月</span></th>' for m in cols) or "<th>月份和金額</th>"
    rows, tracks = [], {}
    for f in fellows:
        tracks.setdefault(f["track"], []).append(f)
    for track, people in sorted(tracks.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        rows.append(f'<tr class="track"><th colspan="{2 + (len(cols) or 1)}" scope="rowgroup"><span class="stay"><a href="{REPO}/tree/main/fellowship/{esc(track)}" target="_blank" rel="noopener">{esc(track)}</a> <small>{len(people)} 人</small></span></th></tr>')
        for f in sorted(people, key=lambda f: (f["months"][0], f["login"].lower())):
            # one date a person: the nomination that made them a fellow. One that only raised a month is in that month's title
            nom = next((n for n in f["nominations"] if "level" in n), f["nominations"][0])
            cells = "".join(f'<td class="mo{" now" if m == now else ""}">{money(f, m) if m in f["amounts"] else ""}</td>' for m in cols)
            if not cols:
                more = "、".join(f'<span title="{esc(raised(f, m))}">{m % 12 + 1} 月 {f["amounts"][m]} 萬</span>' for m in f["months"] if f["amounts"][m] > BASE)
                cells = f'<td>{spans(f["months"])}，每月 {min(f["amounts"].values())} 萬{f"（{more}）" if more else ""}</td>'
            rows.append(f'<tr><td class="who"><a href="https://github.com/{esc(f["login"])}" target="_blank" rel="noopener">{esc(f["login"])}</a> '
                        f'<a class="why" href="{esc(f["url"])}" target="_blank" rel="noopener" aria-label="看事蹟：{esc(f["login"])}">看事蹟</a></td>'
                        f'<td class="nom">{esc(nom["date"])} <small>{esc(nom["by"])}</small></td>{cells}</tr>')
    return (('<p class="hint" id="swipe" hidden>左右滑可以看其他月份。</p>' if cols else "") + f'<div class="scroll{" months" if cols else ""}" tabindex="0" role="region" aria-label="{name}"><table class="fellows"><thead><tr><th>fellow</th><th>提名</th>'
            f'{heads}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>')


def render(fellows, nav, out_name, dispatch, now_dt):
    now = now_dt.year * 12 + now_dt.month - 1
    current = [f for f in fellows if now in f["months"]]
    later = [f for f in fellows if f["months"][0] > now]
    past = [f for f in fellows if f not in current and f not in later]
    listed = sorted(current + later, key=lambda f: f["track"])
    # every month from the first any of them has to the last; past the screen's width the table scrolls sideways
    cols = list(range(min((f["months"][0] for f in listed), default=now), max((f["months"][-1] for f in listed), default=now) + 1))
    tracks = len({f["track"] for f in current})
    ending = sum(1 for f in current if now + 1 not in f["months"])
    body = [f'<main id="main" tabindex="-1"><h2 class="big">{now_dt.year} 年 {now_dt.month} 月有 {len(current)} 位 fellow，分在 {tracks} 個 track</h2>'
            + (f'<p class="hint">其中 {ending} 位到這個月為止，之後要看有沒有新的提名。</p>' if ending else ""), table("現在的 fellow", listed, cols, now) if listed else '<p>這個月沒有 fellow。</p>']
    if past:
        body.append(f'<h2 class="big">之前的 fellow：{len(past)} 位</h2>' + table("之前的 fellow", past, [], now))
    body.append("</main>")
    with open(os.path.join(HERE, "web", "fellowship.css"), encoding="utf-8") as f:
        css = f.read()
    with open(os.path.join(HERE, "web", "pages", "60-fresh.js"), encoding="utf-8") as f:
        fresh = f.read()
    head = f'''<ul class="notes"><li>從提名的下個月開始，<a href="https://taione.org/#/gosf/about" target="_blank" rel="noopener">TAIONE</a> 每月 20 號發。格子裡是提名時建議的金額：每月 {BASE} 萬，貢獻特別突出的那次多 1 萬。</li>
<li>名單有錯或漏掉，請到 <a href="{REPO}/tree/main/fellowship" target="_blank" rel="noopener">readme 的 fellowship 目錄</a>改，merge 後這頁會跟著更新。</li>
<li>想知道怎麼加入，看 <a href="{REPO}#fellowshipai-開源新勢力" target="_blank" rel="noopener">計畫說明</a>。</li></ul></div><style>{css}</style>'''
    return shell("Fellowship", DESC, nav, out_name, head, "".join(body), fresh + SCROLL, now_dt, refresh_link(dispatch), "fellowship.json", {"mode": "open"})


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("root", help="the fellowship directory of an opensource4you/readme checkout")
    ap.add_argument("--out", default="fellowship.html")
    ap.add_argument("--json", metavar="FILE", help="also write the list as JSON")
    ap.add_argument("--nav", action="append", metavar="LABEL=FILE", help="repeatable; links between generated pages")
    ap.add_argument("--dispatch", metavar="OWNER/REPO:FILE.yml", help="same as in community_prs.py")
    args = ap.parse_args()
    fellows = load(args.root)
    if not fellows:
        sys.exit(f"no nominations under {args.root}")
    now = taipei_now()
    page = render(fellows, [tuple(n.split("=", 1)) for n in args.nav or []], args.out, dispatch_target(args.dispatch), now)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(page)
    if args.json:
        items = [{**f, "months": [ym(m) for m in f["months"]], "amounts": {ym(m): f["amounts"][m] for m in f["months"]}} for f in fellows]
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump({"page": "Fellowship", "generated": now.isoformat(timespec="seconds"), "items": items}, f, ensure_ascii=False, separators=(",", ":"))
    print(f"{len(fellows)} fellows -> {args.out}")


if __name__ == "__main__":
    main()
