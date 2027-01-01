"""PR 以外的公開貢獻：提案（KIP / AIP）、開發者 mailing list、發版。給 gh_activity.py 用，結果存在同一個快取目錄。

這些來源不一定抓得到，所以規則是「盡量抓，抓不到就放棄」：
  - 每個請求 TIMEOUT 秒、最多試 TRIES 次；同一個網站連續失敗 GIVE_UP 次，這次執行就不再碰它。
  - 失敗只印一行，舊資料留著，不會讓整次執行失敗。
  - 每個來源抓到哪一段、缺哪一段記在 coverage.json。看資料的人要先看它：沒抓到不等於沒貢獻。

這裡存的東西會被 --cache-push 上傳成公開附件，所以：
  - 只收公開的 mailing list（LIST_OK）、匿名就讀得到的 wiki、已發布的 release。
  - 不存 email 位址；信裡引用別人的段落也拿掉。
  - public_view 是上傳前的檢查，欄位沒列在裡面的檔案不會上傳。新增欄位要一起改。
"""
import glob
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

TIMEOUT, TRIES, GIVE_UP = 20, 2, 3
MAIL_TEXT_MAX = 600         # 一次執行最多抓幾封信的全文（只抓名單上的人寫的）；剩下的下次執行再補。
                            # --sources-only 是特地來補的，不設上限
MAIL_WORKERS = 4            # 同時抓幾封信。對方是 ASF 大家共用的機器，不要開太大
TEXT_MAX = 6000             # 一封信最多存幾個字
LISTS_API = "https://lists.apache.org/api"
WIKI_API = "https://cwiki.apache.org/confluence/rest/api/content/search"
WIKI = {"apache/kafka": ("KAFKA", "KIP"), "apache/airflow": ("AIRFLOW", "AIP")}   # repo → (wiki space, 提案的字首)
LIST_OK = re.compile(r"(dev|users?)@([a-z0-9-]+)\.apache\.org")   # private@、security@ 這類永遠不收
EMAIL = re.compile(r"[\w.+%-]+@[\w-]+(?:\.[\w-]+)+")
FOLDERS = ("lists", "wiki", "issues", "releases")


# ---- 抓資料，失敗就放棄 --------------------------------------------------------
_fails = Counter()      # 網站 → 連續失敗幾次


def fetch_json(url, headers=None):
    """抓一個 JSON，失敗回傳 None，不丟例外。"""
    host = urllib.parse.urlsplit(url).netloc
    for attempt in range(TRIES):
        if _fails[host] >= GIVE_UP:
            return None
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "gh-activity", "Accept": "application/json", **(headers or {})})
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                data = json.loads(r.read().decode())
            _fails[host] = 0
            return data
        except Exception as e:      # 連線、逾時、HTTP 錯誤、壞掉的 JSON：對這裡來說都一樣，就是沒抓到
            _fails[host] += 1
            why = f"HTTP {e.code}" if isinstance(e, urllib.error.HTTPError) else type(e).__name__
            if attempt == TRIES - 1 or _fails[host] >= GIVE_UP:
                more = "，這次不再試這個網站" if _fails[host] >= GIVE_UP else ""
                print(f"  抓不到 {url.split('?')[0]}（{why}）{more}", file=sys.stderr)
                return None
            time.sleep(2)


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def day(epoch):
    return datetime.fromtimestamp(float(epoch), timezone.utc).strftime("%Y-%m-%d")


def month_after(m):
    y, n = map(int, m.split("-"))
    return f"{y + n // 12}-{n % 12 + 1:02d}"


# ---- 用名字認人 ---------------------------------------------------------------
# mailing list 和 wiki 只有顯示名稱，沒有 GitHub 帳號。順序（Tsai Chia-Ping）、標點、大小寫不同都算同一個名字；
# 只有一個英文單字的名字太容易撞名，不拿來認人。同一個名字對到兩個帳號就兩個都不認。
def name_keys(name):
    name = "".join(c for c in unicodedata.normalize("NFKD", name or "") if not unicodedata.combining(c)).lower()
    words = re.findall(r"[a-z]+|[\u3400-\u9fff]+", name)
    latin, han = [w for w in words if w < "\u3400"], [w for w in words if w >= "\u3400"]
    keys = {w for w in han if len(w) >= 2}
    if "(" in name:
        keys |= name_keys(re.sub(r"\([^)]*\)?", " ", name))      # Siao-Ming(Tom) Wang：括號裡的別名有沒有寫都算
    if len(latin) >= 2:
        keys |= {k for i in range(len(latin)) for k in ["".join(latin[i:] + latin[:i])] if len(k) >= 6}
    return keys


class People:
    """顯示名稱 → GitHub login。names 是 {login: [名字, ...]}。"""

    def __init__(self, names):
        self.names = {u: sorted(set(filter(None, ns))) for u, ns in names.items()}
        self.logins = {u.lower(): u for u in names}
        self._index()

    def _index(self):
        self.by_key = {}
        for u, ns in self.names.items():
            for k in {k for n in ns for k in name_keys(n)}:
                self.by_key[k] = u if self.by_key.get(k, u) == u else None

    def find(self, name, account=None):
        """account 是那個網站上的帳號，和 GitHub login 完全相同就算同一個人（和 JIRA 的規則一樣）。"""
        if account and account.lower() in self.logins:
            return self.logins[account.lower()]
        squeezed = re.sub(r"[\W_]+", "", name or "").lower()
        if len(squeezed) >= 6 and squeezed in self.logins:       # 名字就是帳號：XiaoMing Li → XiaoMingLi
            return self.logins[squeezed]
        hits = {self.by_key.get(k) for k in name_keys(name)} - {None}
        return hits.pop() if len(hits) == 1 else None

    def learn(self, pairs):
        """pairs 是 [(login, 名字)]，來自其他公開來源。"""
        for u, name in pairs:
            u = self.logins.get((u or "").lower())
            if u and name and name not in self.names[u]:
                self.names[u] = sorted([*self.names[u], name])
        self._index()


SAME_AUTHOR_MIN = 3


def names_from_proposals(store):
    """有人寄信用的名字和 GitHub 上完全不同（一邊中文一邊英文）。提案的頁面是用帳號建的，討論串通常是作者自己開，
    所以同一個寄件人開的串，至少 SAME_AUTHOR_MIN 個提案、八成以上都是同一個人寫的，就當成是他。回傳 [(login, 名字)]。"""
    authors = {p["proposal"]: p["login"] for space, _ in WIKI.values() for p in (store.load(f"wiki/{space}.json") or {"pages": {}})["pages"].values()}
    started = defaultdict(set)
    for path in glob.glob(os.path.join(store.root, "lists", "*", "*.json")):
        for m in (store.load(os.path.relpath(path, store.root)) or {}).get("messages", []):
            if m["starts_thread"] and m["topic"] in ("discuss", "vote") and m["proposal"] in authors and "(email)" not in m["name"]:
                started[m["name"]].add(m["proposal"])
    out = []
    for name, props in started.items():
        login, n = Counter(authors[p] for p in props).most_common(1)[0]
        if login and n >= SAME_AUTHOR_MIN and n >= 0.8 * len(props):
            out.append((login, name))
    return out


# ---- 快取檔案和涵蓋範圍 ---------------------------------------------------------
class Store:
    """快取目錄裡的這幾種檔案，加上記錄每個來源抓到哪裡的 coverage.json。"""

    def __init__(self, root):
        self.root = root
        self.coverage = self.load("coverage.json") or {}
        self.coverage.setdefault("sources", {})

    def load(self, rel):
        try:
            with open(os.path.join(self.root, rel)) as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def save(self, rel, doc):
        path = os.path.join(self.root, rel)
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path + ".tmp", "w") as f:
                json.dump(doc, f, ensure_ascii=False)
            os.replace(path + ".tmp", path)
        except OSError as e:
            print(f"  寫不進快取 {rel}（{e.strerror}）", file=sys.stderr)

    def note(self, source, status, since=None, until=None, why=None):
        """status：ok 抓齊了、partial 有缺、failed 這次沒抓到、none 這個來源不存在。
        since / until 是「確定抓齊」的範圍；這次失敗不會動到之前記的範圍。"""
        old = self.coverage["sources"].get(source) or {}
        row = {"status": status, "checked_at": now(), "since": old.get("since"), "until": old.get("until")}
        if status == "ok" and since:
            touching = old.get("since") and old["since"] <= until and since <= old["until"]
            row["since"] = min(since, old["since"]) if touching else since
            row["until"] = max(until, old["until"]) if touching else until
        if why:
            row["why"] = why
        self.coverage["sources"][source] = row
        self.coverage["updated_at"] = now()
        self.save("coverage.json", self.coverage)


# ---- mailing list（Apache 的 Pony Mail）---------------------------------------
NOTICE = re.compile(r"^(re:\s*)*\[(jira|pr|i|gh|github)\]|jenkins|build (failed|fixed)", re.I)
VOTE = re.compile(r"^\W{0,3}([+-]\s?[01](?:\.\d+)?)(?![\d.])\s*(\((?:non[- ]?)?binding\))?", re.I | re.M)
PROPOSAL = re.compile(r"\b([A-Z]IP|FLIP)-(\d+)\b")


QUOTE_HEAD = re.compile(r"^(?:On|在|Le|Am|El) (?:[^\n]*\n){0,2}?[^\n]*(?:wrote|寫道|写道|a écrit|schrieb|escribió)\s*[:：]\s*$", re.M)


def own_text(body):
    """一封信裡本人寫的部分：拿掉引用的段落和「某某 wrote:」，遮掉 email 位址。"""
    body = (body or "").replace("\r\n", "\n")
    body = re.split(r"(?m)^\s*-{2,}\s*(?:Original Message|Forwarded message)\s*-{2,}|^_{10,}$|^From: .*\n(?:Sent|Date): ", body)[0]
    body = QUOTE_HEAD.sub(lambda m: "" if re.search(r"\d{4}|\d:\d\d|<", m.group()) else m.group(), body)
    lines = [l for l in body.split("\n") if not l.lstrip().startswith((">", "|"))]
    text = re.sub(r"\n{3,}", "\n\n", EMAIL.sub("(email)", "\n".join(lines))).strip()
    return text[:TEXT_MAX]


def list_row(mail, people):
    """一封信的摘要；系統通知或不是公開的回傳 None。"""
    subject = re.sub(r"\s+", " ", mail.get("subject") or "").strip()
    name = re.sub(r"<[^>]*>", "", mail.get("from") or "").strip().strip('"')
    name = re.sub(r"\s+via \w+$", "", name).strip()
    if mail.get("private") is not False or NOTICE.search(subject) or re.search(r"\((jira|via github|gitbox)\)|jenkins|\[bot\]", name, re.I):
        return None
    tag = re.search(r"\[\s*(vote|discuss|discussion|announce|result|proposal)\b", subject, re.I)
    prop = PROPOSAL.search(subject)
    return {"id": mail["id"], "date": day(mail["epoch"]), "subject": EMAIL.sub("(email)", subject),
            "name": EMAIL.sub("(email)", name), "login": people.find(name),
            "topic": tag.group(1).lower().replace("discussion", "discuss") if tag else None,
            "proposal": f"{prop.group(1)}-{prop.group(2)}" if prop else None,
            "starts_thread": not mail.get("in-reply-to") and not subject.lower().startswith("re:"),
            "url": f"https://lists.apache.org/thread/{mail['id']}"}


def collect_list(store, people, address, since, until, budget):
    """把一個 list 在 since ~ until 的信存成一個月一個檔。budget 是 [還能抓幾封全文]。"""
    who, domain = address.split("@")
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    month, missing, short, seen = since[:7], [], 0, False
    while month <= until[:7]:
        rel = f"lists/{address}/{month}.json"
        doc = store.load(rel)
        if not (doc and doc.get("complete")):
            data = fetch_json(f"{LISTS_API}/stats.lua?" + urllib.parse.urlencode({"list": who, "domain": domain, "d": month}))
            if not isinstance(data, dict) or not isinstance(data.get("emails"), list) or data.get("list") not in (None, address):
                missing.append(month)
            elif not data.get("active_months"):
                store.note(f"list:{address}", "none", why="沒有這個 list，或不公開")
                return
            else:
                texts = {m["id"]: m for m in (doc or {}).get("messages", [])}
                rows = [r for r in (list_row(m, people) for m in data["emails"] if m.get("id") and m.get("epoch")) if r]
                for r in rows:
                    r.update({k: texts[r["id"]][k] for k in ("text", "vote") if k in texts.get(r["id"], {})})
                # 月份過完兩天以上才算抓齊，之後不再重抓
                done = (datetime.strptime(month_after(month) + "-01", "%Y-%m-%d") + timedelta(days=2)).strftime("%Y-%m-%d") <= today
                doc = {"list": address, "month": month, "fetched_at": now(), "complete": done, "messages": rows}
                store.save(rel, doc)
        if doc:
            seen = True
            changed = False
            todo = []
            for r in doc["messages"]:
                r_login = people.find(r["name"])      # 名單或名字後來補了，舊的月份也跟著認得出來
                if r_login != r["login"]:
                    r["login"], changed = r_login, True
                if r["login"] and "text" not in r:
                    todo.append(r)
            now_, later = todo[:max(budget[0], 0)], todo[max(budget[0], 0):]
            budget[0] -= len(now_)
            short += len(later)
            with ThreadPoolExecutor(max_workers=MAIL_WORKERS) as pool:
                mails = list(pool.map(lambda r: fetch_json(f"{LISTS_API}/email.lua?" + urllib.parse.urlencode({"id": r["id"]})), now_))
            for r, mail in zip(now_, mails):
                if not isinstance(mail, dict) or mail.get("private") is not False:
                    short += 1
                    continue
                r["text"], changed = own_text(mail.get("body")), True
                v = VOTE.search(r["text"]) if r["topic"] == "vote" else None
                if v:
                    r["vote"] = v.group(1).replace(" ", "") + (" " + v.group(2).lower() if v.group(2) else "")
            if changed:
                store.save(rel, doc)
        month = month_after(month)
    why = "、".join(filter(None, [f"缺 {', '.join(missing)}" if missing else "", f"{short} 封還沒抓到全文" if short else ""]))
    store.note(f"list:{address}", "ok" if not why else "partial" if seen else "failed", since, until, why or None)


# ---- wiki 上的提案 -------------------------------------------------------------
def collect_wiki(store, people, space, prefix, since, until):
    rel = f"wiki/{space}.json"
    doc = store.load(rel) or {"space": space, "pages": {}}
    start, pages, total = 0, {}, 1
    while start < total:
        q = {"cql": f'space={space} and type=page and title~"{prefix}" and created>="{since}" order by created',
             "expand": "history", "limit": 100, "start": start}
        data = fetch_json(WIKI_API + "?" + urllib.parse.urlencode(q))
        try:
            results, total = data["results"], data.get("totalSize", 0)
            for p in results:
                m = re.match(rf"\s*{prefix}-(\d+)\b", p["title"])
                if not m:
                    continue       # 樣板、索引頁之類的，不是一個提案
                h = p["history"]
                by = h.get("createdBy") or {}
                pages[p["id"]] = {"proposal": f"{prefix}-{m.group(1)}", "title": p["title"].strip(), "date": h["createdDate"][:10],
                                  "name": EMAIL.sub("(email)", by.get("displayName") or ""),
                                  "login": people.find(by.get("displayName"), by.get("username")),
                                  "url": f"https://cwiki.apache.org/confluence/pages/viewpage.action?pageId={int(p['id'])}"}
        except (TypeError, KeyError, ValueError):
            store.note(f"wiki:{space}", "failed", why="這次沒抓到")
            return
        if not results:
            break
        start += len(results)
    for old in doc["pages"].values():
        old["login"] = people.find(old["name"]) or old["login"]
    doc["pages"].update(pages)
    doc["fetched_at"] = now()
    store.save(rel, doc)
    store.note(f"wiki:{space}", "ok", since, until)


# ---- 出題和發版：資料來自 GitHub，由 gh_activity.py 傳進來 ---------------------------
def repo_file(folder, repo):
    return f"{folder}/{repo.replace('/', '__')}.json"


def save_handed_off(store, repo, since, until, rows):
    """rows 是 [{題目 …, closed_by: PR …}]，同一個題目以新的為準。"""
    rel = repo_file("issues", repo)
    doc = store.load(rel) or {"repo": repo, "issues": {}}
    for r in rows:
        doc["issues"][r["url"]] = r
    doc["fetched_at"] = now()
    store.save(rel, doc)
    store.note(f"issues:{repo}", "ok", since, until)


def save_releases(store, repo, releases):
    """releases 是 GitHub 的 /releases 回應。草稿只有維護者看得到，不收。"""
    rows = [{"tag": r["tag_name"], "name": r.get("name") or "", "login": (r.get("author") or {}).get("login"),
             "date": r["published_at"][:10], "prerelease": bool(r.get("prerelease")), "url": r["html_url"]}
            for r in releases if r.get("draft") is False and r.get("published_at")]
    store.save(repo_file("releases", repo), {"repo": repo, "fetched_at": now(), "releases": rows})
    store.note(f"releases:{repo}", "ok" if rows else "none", why=None if rows else "這個 repo 不用 GitHub release，看 mailing list 的 [VOTE] / [ANNOUNCE]")


# ---- 全部跑一遍 ----------------------------------------------------------------
def lists_of(repos, extra=()):
    """apache/kafka、apache/kafka-site → dev@kafka.apache.org。extra 是設定檔 lists 欄位多給的。"""
    found = [f"dev@{r.split('/')[1].split('-')[0]}.apache.org" for r in repos if r.startswith("apache/")] + list(extra)
    bad = [a for a in found if not LIST_OK.fullmatch(a)]
    if bad:
        print(f"  不收這些 list（只收公開的 dev@、user@、users@）：{'、'.join(bad)}", file=sys.stderr)
    return [a for a in dict.fromkeys(found) if a not in bad]


def collect(store, people, repos, since, until, extra_lists=(), text_max=MAIL_TEXT_MAX):
    """repos 只能給確定公開的。text_max 是這次最多抓幾封信的全文。"""
    _fails.clear()
    for repo, (space, prefix) in WIKI.items():
        if repo in repos:
            collect_wiki(store, people, space, prefix, since, until)
    people.learn(names_from_proposals(store))       # 用的是已經存下來的信，第一次跑沒有，下次就認得
    store.coverage["people"] = {u: n for u, n in sorted(people.names.items())}
    budget = [text_max]
    for address in lists_of(repos, extra_lists):
        print(f"  {address} ...", file=sys.stderr)
        collect_list(store, people, address, since, until, budget)
    rows = store.coverage["sources"]
    print("  PR 以外的來源：" + "；".join(f"{k} {v['status']}" + (f"（{v['why']}）" if v.get("why") else "")
                                 for k, v in rows.items() if not k.startswith(("issues:", "releases:"))), file=sys.stderr)


# ---- 上傳前的檢查 ---------------------------------------------------------------
FIELDS = {
    "lists": ({"list", "month", "fetched_at", "complete", "messages"},
              {"id", "date", "subject", "name", "login", "topic", "proposal", "starts_thread", "url", "text", "vote"}),
    "wiki": ({"space", "fetched_at", "pages"}, {"proposal", "title", "date", "name", "login", "url"}),
    "issues": ({"repo", "fetched_at", "issues"},
               {"id", "source", "title", "url", "opener", "opener_login", "created_at", "desc_len", "body", "closed_by"}),
    "releases": ({"repo", "fetched_at", "releases"}, {"tag", "name", "login", "date", "prerelease", "url"}),
}
ROWS = {"lists": "messages", "wiki": "pages", "issues": "issues", "releases": "releases"}


def public_view(rel, doc, url_repo, public=None):
    """和 gh_activity.py 的 _public_view 一樣的約定：回傳 (要打包的內容, 來源 repo) 或 (None, 原因)。
    public 是確認過公開的 repo；有給的話，牽涉到其他 repo 的那幾筆會拿掉，剩下的照樣可以上傳。"""
    bad = (None, "不認得的檔案")
    if not isinstance(doc, dict):
        return bad
    if rel == "coverage.json":
        if set(doc) - {"sources", "updated_at", "people"}:
            return bad
        repo_of = lambda k: k.split(":", 1)[1].lower() if k.startswith(("issues:", "releases:")) else None
        if public is not None:
            doc = dict(doc, sources={k: v for k, v in doc["sources"].items() if repo_of(k) is None or repo_of(k) in public})
        return doc, {repo_of(k) for k in doc["sources"]} - {None}
    folder = rel.split("/", 1)[0]
    top, inner = FIELDS[folder]
    rows = doc.get(ROWS[folder])
    if set(doc) - top or not isinstance(rows, (list, dict)):
        return bad
    values = list(rows.values()) if isinstance(rows, dict) else rows
    if any(set(r) - inner for r in values):
        return bad
    if folder == "lists":
        ok = LIST_OK.fullmatch(doc["list"]) and rel == f"lists/{doc['list']}/{doc['month']}.json" \
            and not any(EMAIL.search(str(v)) for r in values for v in r.values())
        return (doc, set()) if ok else (None, "不是公開的 mailing list，或還留著 email 位址")
    if folder == "wiki":
        ok = rel == f"wiki/{doc['space']}.json" and doc["space"] in {s for s, _ in WIKI.values()} \
            and all(r["url"].startswith("https://cwiki.apache.org/") for r in values)
        return (doc, set()) if ok else (None, "不是公開的 wiki")
    # issues、releases：檔案本身的 repo，加上每一筆連到的 repo
    if rel != repo_file(folder, doc["repo"]):
        return bad
    own = doc["repo"].lower()

    def repos_in(r):
        urls = [r["url"], (r.get("closed_by") or {}).get("url", f"https://github.com/{own}")]
        jira = r.get("source") == "jira" and r["url"].startswith("https://issues.apache.org/jira/")
        return {own if jira and u is urls[0] else url_repo(u) for u in urls}
    if public is not None:
        keep = lambda r: repos_in(r) <= public
        kept = {k: r for k, r in rows.items() if keep(r)} if isinstance(rows, dict) else [r for r in rows if keep(r)]
        doc = dict(doc, **{ROWS[folder]: kept})
        values = list(kept.values()) if isinstance(kept, dict) else kept
    return doc, {own}.union(*map(repos_in, values)) - {None}
