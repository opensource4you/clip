#!/usr/bin/env python3
"""gh_activity.py 的測試，用假資料，不連網路。跑法：python3 -m unittest test_gh_activity（需要 zstd）

最重要的是快取上傳那一段：Release 的附件誰都能下載，非公開的內容一個字都不能進去。"""
import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gh_activity as g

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

    def test_unknown_sources_are_left_out(self):
        self.pr(PUBLIC, 1, {"reviews": [review(PUBLIC, 1)]})
        self.pr(HIDDEN, 1, {"reviews": []}, old=True)                                    # 空的舊檔案，看不出來源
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
        both = [review(PUBLIC, 1, "sent"), review(PUBLIC, 1, SECRET, "PENDING")]
        self.pr(PUBLIC, 1, {"reviews": both, "events": events})
        self.pr(PUBLIC, 2, {"reviews": both[1:]}, old=True)
        self.etag(f"{API}/repos/{PUBLIC}/pulls/1/reviews", both)
        self.etag(f"{API}/repos/{PUBLIC}/issues/1/events", events)
        got = self.push()
        text = "".join(got.values())
        self.assertEqual(len(got), 2)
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


if __name__ == "__main__":
    unittest.main()
