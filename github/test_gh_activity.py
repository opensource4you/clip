#!/usr/bin/env python3
"""gh_activity.py 的測試，用假資料，不連網路。跑法：python3 -m unittest test_gh_activity（需要 zstd）

最重要的是快取上傳那一段：Release 的附件誰都能下載，非公開的內容一個字都不能進去。"""
import contextlib
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import unittest
import urllib.parse
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import community_sources as src
import gh_activity as g
import kudos_candidates

API = "https://api.github.com"
SECRET = "TOP-SECRET-TEXT"
PUBLIC, HIDDEN = "org/open", "org/hidden"


def sha(s):
    return hashlib.sha1(s.encode()).hexdigest() + ".json"


def review(repo, n, body="ok", state="APPROVED", user="u"):
    return {"id": 1, "user": {"login": user}, "body": body, "state": state, "submitted_at": "2026-12-01T00:00:00Z",
            "html_url": f"https://github.com/{repo}/pull/{n}#pullrequestreview-1",
            "pull_request_url": f"{API}/repos/{repo}/pulls/{n}"}


def comment(repo, n, body="hi", user="u"):
    return {"id": 2, "user": {"login": user}, "body": body, "created_at": "2026-12-01T00:00:00Z",
            "url": f"{API}/repos/{repo}/issues/comments/2", "html_url": f"https://github.com/{repo}/pull/{n}#issuecomment-2"}


class CacheCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = os.path.join(tmp.name, "cache")
        self.out = os.path.join(tmp.name, "out.tar.zst")
        os.makedirs(self.dir)
        self.visible = {PUBLIC: "false public", HIDDEN: "true private"}
        self.uploads, self.asked = [], []
        for name, value in (("CACHE_DIR", self.dir), ("_gh", self.gh), ("_cache_enabled", True), ("CACHE_ZSTD_LONG", 20),
                            ("CACHE_ZSTD_LEVEL", 1)):
            p = mock.patch.object(g, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.err = io.StringIO()
        r = contextlib.redirect_stderr(self.err)
        r.__enter__()
        self.addCleanup(r.__exit__, None, None, None)

    def gh(self, *args):
        ok = lambda out="": subprocess.CompletedProcess(args, 0, out, "")
        if args[0] == "api":
            repo = args[1].removeprefix("repos/")
            self.asked.append(repo)
            v = self.visible.get(repo, 404)
            return ok(v + "\n") if isinstance(v, str) else subprocess.CompletedProcess(args, 1, "", f"gh: x (HTTP {v})")
        if args[:2] == ("release", "upload"):
            self.uploads.append(self.unpack(args[3]))
        return ok()

    def write(self, rel, doc):
        path = os.path.join(self.dir, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            json.dump(doc, f)

    def pr(self, repo, n, data, old=False):
        doc = {"updated_at": "2026-12-01T00:00:00Z", "data": data}
        self.write("pr/" + sha(f"{repo}#{n}"), doc if old else dict(doc, repo=repo, number=n))

    def etag(self, url, data, repo=None, old=False):
        doc = {"etag": "x", "next": None, "data": data}
        self.write(sha(url), doc if old else dict(doc, url=url, repo=repo or g._url_repo(url)))

    def unpack(self, path):
        raw = subprocess.run(["zstd", "-dc", "--long=31", path], capture_output=True, check=True).stdout
        with tarfile.open(fileobj=io.BytesIO(raw)) as t:
            return {m.name: t.extractfile(m).read().decode() for m in t}

    def push(self):
        """上傳成功回傳附件內容 {檔名: 內文}，沒上傳回傳 None。"""
        ok = g.cache_push("org/backup")
        self.assertEqual(ok, bool(self.uploads))
        return self.uploads[-1] if self.uploads else None


@unittest.skipUnless(g.shutil.which("zstd"), "需要 zstd")
class PushOnlyPublic(CacheCase):
    def test_new_and_old_files_of_a_hidden_repo_stay_local(self):
        for repo, text in ((PUBLIC, "fine"), (HIDDEN, SECRET)):
            for n, old in ((1, False), (2, True)):
                self.pr(repo, n, {"reviews": [review(repo, n, text)], "issue_comments": [comment(repo, n, text)]}, old)
                self.etag(f"{API}/repos/{repo}/pulls/{n}/reviews?per_page=100", [review(repo, n, text)], old=old)
            # 第二頁的網址只有 repo 的數字 id
            self.etag(f"{API}/repositories/9/issues/3/comments?page=2", [comment(repo, 3, text)], repo=repo)
            self.etag(f"{API}/repositories/8/issues/3/comments?page=2&{repo}", [comment(repo, 3, text)], old=True)
        got = self.push()
        self.assertEqual(len(got), 5)        # 兩個 repo 的第二頁共用同一個檔名，最後寫的是非公開的那份
        self.assertNotIn(SECRET, "".join(got.values()))
        self.assertNotIn(HIDDEN, "".join(got.values()))

    def test_empty_old_files_are_traced_by_their_name(self):
        for repo in (PUBLIC, HIDDEN):
            self.pr(repo, 40, {"reviews": [review(repo, 40)]})
            self.pr(repo, 7, {"reviews": []}, old=True)
            for tail in ("pulls/7/comments", "issues/7/comments", "pulls/7/files", "issues/7/events"):
                self.etag(f"{API}/repos/{repo}/{tail}?per_page=100", [], old=True)
        self.etag(f"{API}/repos/{HIDDEN}/something/else", [], old=True)
        got = self.push()
        self.assertEqual(len(got), 6)
        self.assertNotIn(HIDDEN, "".join(got.values()))
        self.assertEqual(json.loads(got["pr/" + sha(f"{PUBLIC}#7")])["number"], 7)
        self.assertRegex(self.err.getvalue(), "不上傳 6 個檔案：來源 repo 不是公開的")
        self.assertRegex(self.err.getvalue(), "不上傳 1 個檔案：舊檔案")

    def test_unknown_sources_are_left_out(self):
        self.pr(PUBLIC, 1, {"reviews": [review(PUBLIC, 1)]})
        self.pr(HIDDEN, 9000, {"reviews": []}, old=True)                                 # 空的舊檔案，看不出來源
        self.pr(PUBLIC, 2, {"reviews": [review(PUBLIC, 2)], "notes": [{"body": SECRET}]})  # 不認得的欄位
        self.etag(f"{API}/repos/{HIDDEN}/pulls/1/files", [], old=True)
        self.etag(f"{API}/search/issues?q=x", {"items": [comment(HIDDEN, 1, SECRET)]})
        self.etag(f"{API}/repos/{PUBLIC}/x", [comment(PUBLIC, 1), {"body": SECRET}], old=True)
        self.write("stray.json", {"body": SECRET})
        self.write("other/x.json", {"body": SECRET})
        self.assertEqual(list(self.push()), ["pr/" + sha(f"{PUBLIC}#1")])

    def test_a_wrong_label_is_not_trusted(self):
        self.pr(PUBLIC, 1, {"reviews": [review(PUBLIC, 1)]})
        doc = {"updated_at": "x", "repo": PUBLIC, "number": 7, "data": {"reviews": []}}
        self.write("pr/" + sha(f"{HIDDEN}#7"), doc)                                      # 標示和檔名對不上
        self.pr(PUBLIC, 8, {"reviews": [review(HIDDEN, 8, SECRET)]})                      # 標示公開，內容不是
        self.etag(f"{API}/repos/{HIDDEN}/pulls/9", {"title": SECRET}, repo=PUBLIC)
        self.assertEqual(list(self.push()), ["pr/" + sha(f"{PUBLIC}#1")])

    def test_unsent_reviews_and_foreign_events_are_removed(self):
        events = [{"event": "referenced", "commit_url": f"{API}/repos/{HIDDEN}/commits/abc", "commit_id": "abc"},
                  {"event": "closed", "commit_id": "def", "commit_url": f"{API}/repos/{PUBLIC}/commits/def"}]
        for e in events:
            e["url"] = f"{API}/repos/{PUBLIC}/issues/events/1"
        both = [review(PUBLIC, 1, "sent"), review(PUBLIC, 1, SECRET, "PENDING")]
        self.pr(PUBLIC, 1, {"reviews": both, "events": events})
        self.pr(PUBLIC, 2, {"reviews": both[1:]}, old=True)
        self.etag(f"{API}/repos/{PUBLIC}/pulls/1/reviews", both)
        self.etag(f"{API}/repos/{PUBLIC}/issues/1/events", events)
        got = self.push()
        text = "".join(got.values())
        self.assertEqual(len(got), 4)
        self.assertEqual(len(json.loads(got[sha(f"{API}/repos/{PUBLIC}/issues/1/events")])["data"]), 1)
        self.assertIn("sent", text)
        self.assertIn("closed", text)
        self.assertNotIn(SECRET, text)
        self.assertNotIn(HIDDEN, text)

    def test_jira(self):
        issue = lambda k, base="https://issues.apache.org/jira": {"key": k, "url": f"{base}/browse/{k}", "description": "d"}
        self.write("jira/KAFKA-1.json", issue("KAFKA-1"))
        self.write("jira/KAFKA-2.json", None)
        self.write("jira/CORP-1.json", issue("CORP-1", "https://jira.corp.example"))
        self.assertEqual(list(self.push()), ["jira/KAFKA-1.json"])

    def test_no_upload_when_visibility_cannot_be_checked(self):
        self.pr(PUBLIC, 1, {"reviews": [review(PUBLIC, 1)]})
        for status in (403, 500):
            self.visible[PUBLIC] = status
            self.assertIsNone(self.push())
        for answer in (404, "true private", "true internal", "", "null null"):
            self.visible[PUBLIC] = answer
            self.assertIsNone(self.push())

    def test_final_check_stops_the_upload(self):
        self.pr(PUBLIC, 1, {"reviews": [review(PUBLIC, 1)]})
        self.pr(HIDDEN, 1, {"reviews": [review(HIDDEN, 1, SECRET)]})
        real = g._select_public
        # 假裝挑選那一步出錯，把非公開的也放進來
        with mock.patch.object(g, "_select_public", lambda: (g._cache_files(), *real()[1:])):
            self.assertIsNone(self.push())
        # 標示和最外層都對，但深處的欄位指到非公開的 repo
        self.pr(PUBLIC, 1, {"detail": dict(comment(PUBLIC, 1), head={"repo": {"url": f"{API}/repos/{HIDDEN}"}})})
        self.assertIsNone(self.push())
        self.assertIn("沒有上傳", self.err.getvalue())

    def test_public_text_may_mention_anything(self):
        body = f'see "url": "https://github.com/{HIDDEN}/pull/1" and https://github.com/{HIDDEN}/pull/2'
        self.pr(PUBLIC, 1, {"issue_comments": [comment(PUBLIC, 1, body)]})
        self.pr(HIDDEN, 1, {"issue_comments": [comment(HIDDEN, 1, SECRET)]})
        self.assertEqual(len(self.push()), 1)

    def test_pull_reads_what_push_wrote(self):
        self.pr(PUBLIC, 1, {"reviews": [review(PUBLIC, 1)]})
        g._pack_cache(self.out)
        with mock.patch.object(g, "CACHE_DIR", self.dir + "2"):
            self.assertEqual(g._unpack_cache(self.out), (1, 0))
            c = g.PRCache(PUBLIC, {"number": 1, "updated_at": "2026-12-01T00:00:00Z"})
            self.assertEqual(c.get("reviews", None)[0]["body"], "ok")


class Labels(CacheCase):
    """抓資料時要把來源記下來，連翻頁（網址只剩數字 id）也要記對。"""

    def test_pages_and_old_files_get_a_label(self):
        first, second = f"{API}/repos/{PUBLIC}/issues/1/comments?per_page=100", f"{API}/repositories/9/issues/1/comments?page=2"
        self.etag(first, [comment(PUBLIC, 1)], old=True)
        with open(os.path.join(self.dir, sha(first))) as f:
            doc = json.load(f)
        self.etag(first, None)
        self.write(sha(first), dict(doc, next=second))

        def request(url, headers, method="GET", body=None):
            if url == first:
                return 304, {}, b""
            return 200, {"ETag": "y"}, json.dumps([comment(PUBLIC, 1)]).encode()
        with mock.patch.object(g, "_request", request):
            self.assertEqual(len(g.get_all(f"{API}/repos/{PUBLIC}/issues/1/comments")), 2)
        for url in (first, second):
            with open(os.path.join(self.dir, sha(url))) as f:
                doc = json.load(f)
            self.assertEqual((doc["url"], doc["repo"]), (url, PUBLIC))


class FakeGitHub:
    """假的 GitHub API：兩個 repo（一個公開、一個不是），各有 alice 開的 PR、bob 的 review、別人接走 alice 出的題。"""

    def __init__(self, repos):
        self.repos, self.log, self.broken_batches = repos, [], 0

    def pull(self, repo, n):
        text = "hello" if self.repos[repo] else SECRET
        author = {1: "alice", 2: "carol"}[n]
        return {"number": n, "title": f"KAFKA-{n}: {text}", "url": f"https://github.com/{repo}/pull/{n}", "state": "MERGED", "isDraft": False,
                "createdAt": "2026-12-01T00:00:00Z", "updatedAt": "2026-12-05T00:00:00Z", "mergedAt": "2026-12-05T00:00:00Z",
                "closedAt": "2026-12-05T00:00:00Z", "authorAssociation": "CONTRIBUTOR", "author": {"login": author},
                "body": text, "comments": {"totalCount": 1}, "additions": 100 * n, "deletions": n, "changedFiles": 3,
                "closingIssuesReferences": {"nodes": [
                    {"number": 50, "title": text, "url": f"https://github.com/{repo}/issues/50", "createdAt": "2026-11-01T00:00:00Z",
                     "body": text, "author": {"login": "alice"}, "repository": {"nameWithOwner": repo, "isPrivate": not self.repos[repo]}},
                    # 公開的 PR 連到非公開的 issue：用維護者的 token 看得到
                    {"number": 51, "title": SECRET, "url": f"https://github.com/{HIDDEN}/issues/51", "createdAt": "2026-11-01T00:00:00Z",
                     "body": SECRET, "author": {"login": "alice"}, "repository": {"nameWithOwner": HIDDEN, "isPrivate": True}}]}}

    def graphql(self, q, v):
        if "search(" in q:
            out = {}
            for i in range(q.count("search(query")):
                text = v[f"q{i}"]
                repo = re.search(r"repo:(\S+)", text).group(1)
                nums = [1, 2] if "is:unmerged" not in text else []
                out[f"s{i}"] = {"issueCount": len(nums), "pageInfo": {"hasNextPage": False, "endCursor": None},
                                "nodes": [self.pull(repo, n) for n in nums]}
            return out, []
        if "pullRequest(" in q:
            nums = [int(n) for n in re.findall(r"number: (\d+)", q)]
            if len(nums) > 1 and self.broken_batches:
                return None, []
            repo = f"{v['o']}/{v['n']}"
            return {"repository": {f"p{n}": self.pull(repo, n) for n in nums if n in (1, 2)}}, [{"type": "NOT_FOUND"}] * (max(nums) > 2)
        if "isPrivate" in q:
            return {a: {"isPrivate": not self.repos[f"{o}/{n}"]} for a, o, n in re.findall(r'(r\d+): repository\(owner: "([^"]+)", name: "([^"]+)"', q)}, []
        names = {"alice": "Alice Wonder", "bob": None}
        return {a: {"name": names[u]} for a, u in re.findall(r'(u\d+): user\(login: "([^"]+)"', q)}, []

    def request(self, url, headers, method="GET", body=None):
        self.log.append(url)
        if url == g.GRAPHQL:
            q = json.loads(body)
            data, errors = self.graphql(q["query"], q["variables"])
            return (200, {}, json.dumps({"data": data, "errors": errors}).encode()) if data else (502, {}, b"")
        m = re.match(rf"{API}/repos/([^/]+/[^/?]+)/([^?]*)", url)
        if not m:      # JIRA
            return 200, {}, json.dumps({"issues": []}).encode()
        repo, rest = m.groups()
        text = "please fix this race, it can lose data when the leader changes" if self.repos[repo] else SECRET * 5
        n = int((re.search(r"/(\d+)", "/" + rest) or [0, 0])[1])
        rows = {"commits": [{"sha": "a", "url": f"{API}/repos/{repo}/commits/a", "author": {"login": "bob"},
                             "commit": {"message": "x (#1)", "author": {"name": "Robert Builder"}, "committer": {"date": "2026-12-05T00:00:00Z"}}}],
                "releases": [{"tag_name": t, "name": text, "draft": d, "published_at": "2026-12-06T00:00:00Z", "author": {"login": "bob"},
                              "url": f"{API}/repos/{repo}/releases/{t}", "html_url": f"https://github.com/{repo}/releases/tag/{t}"}
                             for t, d in (("v1", False), ("v2-" + SECRET, True))],
                f"issues/{n}/comments": [comment(repo, n, text, "bob")],
                f"pulls/{n}/reviews": [review(repo, n, text, user="bob"), review(repo, n, SECRET, "PENDING", "alice")],
                f"pulls/{n}/comments": [dict(comment(repo, n, text, "bob"), path="A.java", diff_hunk="@@", url=f"{API}/repos/{repo}/pulls/comments/1")],
                f"pulls/{n}/commits": [{"sha": "b", "url": f"{API}/repos/{repo}/commits/b", "commit": {"committer": {"date": "2026-12-04T00:00:00Z"}}}],
                f"pulls/{n}/files": [{"filename": "src/A.java", "contents_url": f"{API}/repos/{repo}/contents/src/A.java"}],
                f"pulls/{n}": {"title": text, "state": "closed", "url": f"{API}/repos/{repo}/pulls/{n}", "html_url": f"https://github.com/{repo}/pull/{n}",
                               "merged_at": "2026-12-05T00:00:00Z", "created_at": "2026-12-01T00:00:00Z", "additions": 100 * n, "deletions": n,
                               "changed_files": 3, "user": {"login": "alice"}, "body": text}}[rest]
        return 200, {"ETag": "e"}, json.dumps(rows).encode()


def mail(i, name, subject, body="", private=False, reply="<x>"):
    return {"id": i, "epoch": 1797000000, "subject": subject, "from": f"{name} <xx...@example.com>", "private": private,
            "in-reply-to": reply, "body": body}


MAILS = [mail("m1", "Alice Wonder via dev", "[DISCUSS] KIP-9: Better things", "I propose this.\n\nask me at alice@example.com", reply=""),
         mail("m2", '"Builder, Robert"', "Re: [VOTE] KIP-9: Better things",
              "+1 (binding)\n\nThanks\n\nOn Tue, Dec 1, 2026 at 1:02 AM Someone <s@example.com>\nwrote:\n\n> the original mail"),
         mail("m3", "Alice Wonder (Jira) via dev", "[jira] [Created] (KAFKA-1) x"),
         mail("m4", "Stranger Danger", "Re: [VOTE] 4.4.0 RC1", "-1"),
         mail("m5", "Alice Wonder", SECRET, SECRET, private=True)]


def fake_fetch(url, headers=None):
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
    if "stats.lua" in url:
        return {"active_months": {"2026-12": 5}, "emails": MAILS if q["d"] == "2026-12" else []}
    if "email.lua" in url:
        return next(m for m in MAILS if m["id"] == q["id"])
    return {"totalSize": 2, "results": [
        {"id": "7", "title": "KIP-9: Better things", "history": {"createdDate": "2026-12-02T00:00:00.000Z",
                                                                 "createdBy": {"username": "alice", "displayName": "A"}}},
        {"id": "8", "title": "KIP Template", "history": {"createdDate": "2026-12-02T00:00:00.000Z", "createdBy": {}}}]}


@unittest.skipUnless(g.shutil.which("zstd"), "需要 zstd")
class WholeRun(CacheCase):
    """從評比、收各種來源到上傳，整個跑一遍。"""

    def setUp(self):
        super().setUp()
        self.visible = {"apache/kafka": "false public", HIDDEN: "true private"}
        self.api = FakeGitHub({"apache/kafka": True, HIDDEN: False})
        self.config = os.path.join(self.dir, "..", "people.json")
        with open(self.config, "w") as f:
            json.dump({"users": ["alice", "bob"], "repos": ["apache/kafka", HIDDEN], "since": "2026-11-20", "until": "2026-12-31",
                       "jira": {"apache/kafka": "", HIDDEN: ""}}, f)
        for target, name, value in ((g, "_request", self.api.request), (g, "TOKEN", "t"), (g, "ensure_quota", lambda *a: None),
                                    (g, "_wait", lambda s: None), (src, "fetch_json", fake_fetch)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def run_main(self, *args):
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["gh_activity.py", *args]), contextlib.redirect_stdout(out):
            g.main()
        return out.getvalue()

    def read(self, rel):
        with open(os.path.join(self.dir, rel)) as f:
            return json.load(f)

    def test_everything_is_collected_and_only_public_things_leave(self):
        table = self.run_main("--config", self.config, "--cache-push")
        self.assertIn("alice", table)
        local = "".join(open(os.path.join(d, f)).read() for d, _, fs in os.walk(self.dir) for f in fs)
        self.assertIn(SECRET, local)               # 非公開的 repo 照樣在本機評分
        got = self.uploads[-1]
        text = "".join(got.values())
        for word in (SECRET, HIDDEN, "example.com", "the original mail"):
            self.assertNotIn(word, text)
        self.assertEqual({k for k in got if k.count("/") and not k.startswith("pr/")},
                         {"lists/dev@kafka.apache.org/2026-11.json", "lists/dev@kafka.apache.org/2026-12.json", "wiki/KAFKA.json",
                          "issues/apache__kafka.json", "releases/apache__kafka.json"})
        # 1. 只被 review 的 PR 也有作者、標題、大小
        pr = json.loads(got["pr/" + sha("apache/kafka#2")])
        self.assertNotIn("detail", pr["data"])
        self.assertEqual([pr["pr"][k] for k in ("author", "title", "additions", "changed_files")], ["carol", "KAFKA-2: hello", 200, 3])
        # 2. mailing list 和 KIP
        mails = {m["id"]: m for m in json.loads(got["lists/dev@kafka.apache.org/2026-12.json"])["messages"]}
        self.assertEqual({k: m["login"] for k, m in mails.items()}, {"m1": "alice", "m2": "bob", "m4": None})
        self.assertEqual((mails["m1"]["topic"], mails["m1"]["starts_thread"], mails["m1"]["text"]),
                         ("discuss", True, "I propose this.\n\nask me at (email)"))
        self.assertEqual((mails["m2"]["vote"], mails["m2"]["text"], mails["m2"]["proposal"]), ("+1 (binding)", "+1 (binding)\n\nThanks", "KIP-9"))
        self.assertNotIn("text", mails["m4"])
        self.assertEqual([p["login"] for p in json.loads(got["wiki/KAFKA.json"])["pages"].values()], ["alice"])
        # 3. 出題，4. 發版
        issue, = json.loads(got["issues/apache__kafka.json"])["issues"].values()
        self.assertEqual((issue["opener_login"], issue["closed_by"]["author"]), ("alice", "alice"))
        self.assertEqual([r["tag"] for r in json.loads(got["releases/apache__kafka.json"])["releases"]], ["v1"])
        cover = json.loads(got["coverage.json"])
        self.assertEqual(cover["sources"]["list:dev@kafka.apache.org"]["status"], "ok")

    def test_login_comes_from_gh_when_no_token_is_set(self):
        seen, plain = set(), self.api.request

        def request(url, headers, *rest):
            seen.add(headers.get("Authorization"))
            return plain(url, headers, *rest)
        out = lambda code, text: lambda *a: subprocess.CompletedProcess(a, code, text, "")
        with mock.patch.object(g, "_request", request), mock.patch.object(g, "TOKEN", None), \
                mock.patch.object(g.shutil, "which", lambda name: "/bin/" + name):
            with mock.patch.object(g, "_gh", out(1, "")), self.assertRaises(SystemExit):
                self.run_main("--config", self.config)
            self.assertEqual(seen, set())
            with mock.patch.object(g, "_gh", out(0, "from-gh\n")):
                self.run_main("--config", self.config)
        self.assertIn("Bearer from-gh", seen)
        self.assertLessEqual(seen, {"Bearer from-gh", None})          # None 是不用登入的 JIRA
        kept = "".join(open(os.path.join(d, f)).read() for d, _, fs in os.walk(self.dir) for f in fs)
        self.assertNotIn("from-gh", kept + self.err.getvalue())

    def test_second_run_asks_for_nothing_new_about_unchanged_prs(self):
        first = self.run_main("--config", self.config)
        n = len(self.api.log)
        self.assertEqual(self.run_main("--config", self.config), first)
        again = self.api.log[n:]
        self.assertFalse([u for u in again if "/pulls/" in u or "/issues/" in u], again)

    def test_sources_that_fail_do_not_break_the_run(self):
        self.run_main("--config", self.config)
        before = self.read("lists/dev@kafka.apache.org/2026-12.json")
        kept = self.read("coverage.json")["sources"]["list:dev@kafka.apache.org"]
        for broken in (lambda *a: None, lambda *a: {"emails": "?"}, lambda *a: [], mock.Mock(side_effect=ValueError)):
            with mock.patch.object(src, "fetch_json", broken):
                self.assertIn("alice", self.run_main("--config", self.config))
            self.assertEqual(self.read("lists/dev@kafka.apache.org/2026-12.json"), before)
        with mock.patch.object(src, "fetch_json", lambda *a: None):
            self.run_main("--config", self.config, "--sources-only")
        now = self.read("coverage.json")["sources"]
        self.assertEqual((now["list:dev@kafka.apache.org"]["status"], now["wiki:KAFKA"]["status"]), ("partial", "failed"))
        self.assertEqual(now["list:dev@kafka.apache.org"]["until"], kept["until"])

    def test_backfill_old_files(self):
        for repo in ("apache/kafka", HIDDEN):
            self.pr(repo, 2, {"reviews": [review(repo, 2, "fine", user="bob")]}, old=True)
        self.pr("apache/kafka", 1, {"issue_comments": [comment("apache/kafka", 1)]}, old=True)
        self.pr("apache/kafka", 9, {"issue_comments": [comment("apache/kafka", 9)]}, old=True)     # 查不到了
        self.pr("apache/kafka", 3, {"reviews": []}, old=True)                                      # 空的，靠檔名認
        self.api.broken_batches = 1                                                                # 一批太多會逾時，要自己拆小
        self.run_main("--backfill", "--cache-push")
        self.assertNotIn("認不出是哪個 PR", self.err.getvalue())
        got = self.uploads[-1]
        self.assertEqual(json.loads(got["pr/" + sha("apache/kafka#2")])["pr"]["author"], "carol")
        self.assertEqual(self.read("pr/" + sha("apache/kafka#1"))["pr"]["title"], "KAFKA-1: hello")
        self.assertNotIn(SECRET, "".join(got.values()))
        found = kudos_candidates.collect(self.dir, ["alice", "bob"], "2026-11-20", "2026-12-31")
        self.assertEqual(found["bob"]["apache/kafka#2"]["title"], "KAFKA-2: hello")
        self.assertEqual(found["alice"]["apache/kafka#1"]["authored"]["state"], "merged")


class Fast(CacheCase):
    """抓資料的順序和分段改了，拿到的東西不能變。"""

    def setUp(self):
        super().setUp()
        self.log = []
        day = lambda n: g.datetime(2026, 1, 1) + g.timedelta(days=n % 365)
        # 3000 個 PR 分散在一年裡，另外有 1500 個在同一天更新
        self.prs = [{"number": n, "title": f"t{n}", "url": f"https://github.com/{PUBLIC}/pull/{n}", "state": "MERGED",
                     "createdAt": "2026-01-01T00:00:00Z", "mergedAt": "x", "author": {"login": f"u{n % 4}"}, "comments": {"totalCount": 0},
                     "updatedAt": ("2026-07-04" if n >= 3000 else day(n).strftime("%Y-%m-%d")) + "T01:00:00Z"} for n in range(4500)]
        self.commits = [{"sha": str(n), "url": f"{API}/repos/{PUBLIC}/commits/{n}",
                         "commit": {"message": "m", "committer": {"date": day(n).strftime("%Y-%m-%dT05:00:00Z")}}} for n in range(2000)]
        for name, value in (("_request", self.request), ("TOKEN", "t")):
            p = mock.patch.object(g, name, value)
            p.start()
            self.addCleanup(p.stop)

    def request(self, url, headers, method="GET", body=None):
        self.log.append(url)
        if method == "GET":
            q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
            rows = [c for c in self.commits if q["since"] <= c["commit"]["committer"]["date"] <= q["until"]]
            page = int(q.get("page", 1))
            if headers.get("If-None-Match") == str(len(rows)):
                return 304, {}, b""
            more = {"Link": f'<{url.split("&page")[0]}&page={page + 1}>; rel="next"'} if len(rows) > page * 100 else {}
            return 200, {"ETag": str(len(rows)), **more}, json.dumps(rows[page * 100 - 100:page * 100]).encode()
        v, out = json.loads(body)["variables"], {}
        for i in range(len(v) // 2):
            text, at = v[f"q{i}"], int(v[f"c{i}"] or 0)
            lo, hi = re.search(r"(?:updated|merged):(?:>=)?([\d-]+)(?:\.\.([\d-]+))?", text).groups()
            who = set(re.findall(r"(?:author|commenter|reviewed-by):(\S+)", text))
            hit = [p for p in self.prs if lo <= p["updatedAt"][:10] <= (hi or "9") and (not who or p["author"]["login"] in who)]
            page = hit[:1000][at:at + 100]
            out[f"s{i}"] = {"issueCount": len(hit), "nodes": page,
                            "pageInfo": {"hasNextPage": at + 100 < min(len(hit), 1000), "endCursor": str(at + 100)}}
        return 200, {}, json.dumps({"data": out}).encode()

    def test_searches_find_everything(self):
        got, _ = g.search_prs(PUBLIC, "2026-02-01", ["u0", "u1", "u2"])
        self.assertEqual({p["number"] for p in got},
                         {p["number"] for p in self.prs if p["updatedAt"] >= "2026-02-01" and p["author"]["login"] != "u3"})
        self.prs = self.prs[:3000]
        got, _ = g.search_date_range(lambda s, u: f"is:pr merged:{s}..{u}", "2026-01-10", "2026-11-30", g.SEARCH_FIELDS)
        self.assertEqual({p["number"] for p in got}, {p["number"] for p in self.prs if "2026-01-10" <= p["updatedAt"][:10] <= "2026-11-30"})
        self.assertNotIn("警告", self.err.getvalue())

    def test_commits(self):
        want = [c["sha"] for c in self.commits if "2026-02-10" <= c["commit"]["committer"]["date"][:10] <= "2026-12-20"]
        at = lambda day: mock.patch.object(g.time, "time", lambda: g.datetime.fromisoformat(day + "T00:00:00+00:00").timestamp())
        with at("2026-12-20"):
            got = g.list_commits(PUBLIC, "2026-02-10", "2026-12-20")
        self.assertEqual(sorted(c["sha"] for c in got), sorted(want))
        dates = [c["commit"]["committer"]["date"] for c in got]
        self.assertEqual(dates, sorted(dates, reverse=True))
        # 隔天再跑：結束超過 90 天的月份（二月到八月）不用問，其他只問有沒有變，而且晚進來的 commit 看得到
        self.log.clear()
        self.commits.append({"sha": "late", "commit": {"message": "m", "committer": {"date": "2026-10-03T00:00:00Z"}}})
        with at("2026-12-21"):
            again = g.list_commits(PUBLIC, "2026-02-10", "2026-12-20")
        self.assertEqual({c["sha"] for c in again} - {c["sha"] for c in got}, {"late"})
        self.assertEqual({u.split("since=")[1][:7] for u in self.log}, {"2026-09", "2026-10", "2026-11", "2026-12"})

    def test_split_days(self):
        for args in (("2024-01-01", "2026-12-31", 22000), ("2026-02-28", "2026-03-01", 9000), ("2024-02-28", "2024-03-02", 1001)):
            parts = g.split_days(*args)
            self.assertEqual((parts[0][0], parts[-1][1]), args[:2])
            d = lambda x: g.datetime.strptime(x, "%Y-%m-%d")
            self.assertTrue(all(a <= b for a, b in parts))
            self.assertTrue(all(d(q[0]) - d(p[1]) == g.timedelta(days=1) for p, q in zip(parts, parts[1:])), parts)

    def test_an_error_stops_the_rest(self):
        ran = []

        def fn(i):
            ran.append(i)
            g.time.sleep(0.01)
            raise RuntimeError("x")
        with self.assertRaises(RuntimeError):
            g._parallel(fn, range(500), 2)
        self.assertLess(len(ran), 50)


class Sources(CacheCase):
    def test_names(self):
        p = src.People({"a": ["LIN, CHI-SHIANG"], "b": ["陳小明 Ming Chen"], "c": ["Same Name"], "d": ["Same Name"], "e": ["Eve"]})
        for name, who in (("Chi-Shiang Lin", "a"), ("ChiShiang Lin", "a"), ("Ming CHEN", "b"), ("陳小明", "b"), ("Same Name", None), ("Eve", None)):
            self.assertEqual(p.find(name), who, name)
        self.assertEqual(p.find("whatever", "E"), "e")
        p = src.People({"tom123": ["WANG SIAO MING"], "XiaoMingLi": ["XiaoMingLi"], "ken99": ["Ken Huang"], "abc": []})
        for name, who in (("Siao-Ming(Tom) Wang", "tom123"), ("XiaoMing Li", "XiaoMingLi"), ("黃小明", None), ("abc", None)):
            self.assertEqual(p.find(name), who, name)
        p.learn([("KEN99", "黃小明"), ("nobody", "No Body"), ("abc", None)])
        self.assertEqual([p.find("黃小明"), p.find("No Body")], ["ken99", None])

    def test_names_from_proposals_and_jira(self):
        store = src.Store(self.dir)
        self.write("wiki/KAFKA.json", {"pages": {str(i): {"proposal": f"KIP-{i}", "login": "ken" if i < 9 else "amy"} for i in range(12)}})
        mails = [("黃小明", i, "discuss") for i in range(5)] + [("Two Kips", 1, "vote"), ("Two Kips", 2, "vote")] \
            + [("Mixed", i, "discuss") for i in range(6, 12)] + [("Announcer", i, "announce") for i in range(5)]
        self.write("lists/dev@kafka.apache.org/2026-01.json",
                   {"messages": [{"name": n, "proposal": f"KIP-{i}", "topic": t, "starts_thread": True} for n, i, t in mails]})
        self.assertEqual(src.names_from_proposals(store), [("ken", "黃小明")])
        for key, who, name in (("KAFKA-1", "Ken", "Ken H"), ("KAFKA-2", "other", "Other O")):
            self.write(f"jira/{key}.json", {"reporter": who, "reporter_name": name})
        self.write("jira/KAFKA-3.json", None)
        self.assertEqual(g.jira_reporters({"ken": "ken"}), [("ken", "Ken H")])

    def test_mail_texts_up_to_the_limit(self):
        people = src.People({"alice": ["Alice Wonder"], "bob": ["Robert Builder"]})
        with mock.patch.object(src, "fetch_json", fake_fetch):
            for limit, n in ((1, 1), (sys.maxsize, 2)):
                store = src.Store(self.dir)
                src.collect_list(store, people, "dev@kafka.apache.org", "2026-12-01", "2026-12-31", [limit])
                got = store.load("lists/dev@kafka.apache.org/2026-12.json")["messages"]
                self.assertEqual(sum("text" in m for m in got), n)

    def test_only_public_lists(self):
        self.assertEqual(src.lists_of(["apache/kafka", "apache/kafka-site", "ray-project/ray"],
                                      ["users@kafka.apache.org", "private@kafka.apache.org", "security@kafka.apache.org", "dev@evil.example"]),
                         ["dev@kafka.apache.org", "users@kafka.apache.org"])

    def test_give_up_on_a_dead_site(self):
        calls = []
        with mock.patch.object(src.urllib.request, "urlopen", lambda *a, **k: calls.append(1) or (_ for _ in ()).throw(TimeoutError())), \
                mock.patch.object(src.time, "sleep", lambda s: None):
            src._fails.clear()
            for _ in range(50):
                self.assertIsNone(src.fetch_json("https://dead.example/x"))
        self.assertEqual(len(calls), src.GIVE_UP)

    def test_votes(self):
        row = lambda t: (m := src.VOTE.search(src.own_text(t))) and m.group(1) + (m.group(2) or "")
        for text, vote in (("+1 (binding)\nthanks", "+1(binding)"), ("Hi,\n\n+1 (non-binding)", "+1(non-binding)"), ("-1, the build fails", "-1"),
                           ("> +1 (binding)\n\nwhy?", None), ("we need +10 more", None), ("*+1* from me", "+1"), ("+0.5", "+0.5")):
            self.assertEqual(row(text), vote, text)

    @unittest.skipUnless(g.shutil.which("zstd"), "需要 zstd")
    def test_new_kinds_of_files_are_not_uploaded_unless_they_look_right(self):
        lst = {"list": "dev@kafka.apache.org", "month": "2026-12", "messages": []}
        row = {"id": "1", "subject": "s", "name": "n"}
        self.write("lists/dev@kafka.apache.org/2026-12.json", dict(lst, messages=[row]))
        for rel, doc in {
            "lists/private@kafka.apache.org/2026-12.json": dict(lst, list="private@kafka.apache.org"),
            "lists/dev@kafka.apache.org/2026-11.json": dict(lst, list="private@kafka.apache.org", month="2026-11"),
            "lists/dev@kafka.apache.org/2026-10.json": dict(lst, month="2026-10", messages=[dict(row, name="a@b.org")]),
            "lists/dev@kafka.apache.org/2026-09.json": dict(lst, month="2026-09", messages=[dict(row, raw=SECRET)]),
            "slack/C9.json": {"channel": "x", "threads": [{"text": SECRET}]},
            "wiki/SECRET.json": {"space": "SECRET", "pages": {}},
            "releases/org__open.json": {"repo": HIDDEN, "releases": []},
            "coverage.json": {"sources": {}, "notes": SECRET},
        }.items():
            self.write(rel, doc)
        self.assertEqual(list(self.push()), ["lists/dev@kafka.apache.org/2026-12.json"])


if __name__ == "__main__":
    unittest.main()
