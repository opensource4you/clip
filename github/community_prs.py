#!/usr/bin/env python3
"""List community members' PRs across repos as one HTML page.

Reads logins from a people file (people_all.json by default, same format
gh_activity.py uses) and queries
GitHub via `gh api graphql`, batching several authors per request.

Usage:
  python3 community_prs.py --people-file people_all.json        # open PRs, all repos in the file
  python3 community_prs.py --people-file people_all.json --repo apache/kafka --repo apache/ozone
  python3 community_prs.py --people-file people_all.json --state merged --since 2026-10-01
  python3 community_prs.py --people-file people_all.json --max-age 60   # reuse results < 60 min old
  python3 community_prs.py --people brandboat,m1a2st --out prs.html
  python3 community_prs.py --people-file people_all.json --role reviewer --state any --since 2026-10-01
  python3 community_prs.py --people-file people_all.json --role requested

The generated page has a repo dropdown, so one fetch covers every project.
For open PRs it also shows how long the PR has gone without progress, worked out
from recent commits, reviews and comments.

--role reviewer lists the PRs each person reviewed (submitted a review on) instead
of the ones they wrote, with their own verdict and review count. Plain conversation
comments without a review don't count. --since then means "reviewed on or after".

--role requested lists the open PRs that wait for a review from each person (GitHub's
review-requested: search), with who wrote them. GitHub clears the request once that
person submits a review, so the page also lists the PRs they reviewed without approving
where the author has pushed or replied since: those wait for another look.

people file: {"users": [...], "repos": [...]}; a plain list of logins also works.
Auth: uses whatever `gh auth login` set up; no separate token needed.
"""

import argparse
import datetime as dt
import glob
import hashlib
import html
import json
import os
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

# Cache directory, same convention as gh_activity.py: default ~/.cache/community_prs,
# override with env COMMUNITY_PRS_CACHE or --cache-dir; --no-cache turns it off.
CACHE_DIR = os.environ.get("COMMUNITY_PRS_CACHE") or os.path.join(os.path.expanduser("~"), ".cache", "community_prs")

BATCH = 5           # authors per GraphQL request (bigger batches hit GitHub's 502 timeout)
PER_AUTHOR = 20     # PRs per page per author; more pages are fetched when needed. GitHub bills a query by
                    # this page size, not by what comes back, so keep it near what people really have
WORKERS = 8         # concurrent requests
RETRIES = 4
TIMELINE = 30       # recent commits/reviews/comments per open PR, used to work out who the PR is waiting on
WAIT_DAYS = 14      # no progress for this long counts as idle


def load_config(path, cli_people, cli_repos):
    """Return (people, repos). Config may be {"users": [...], "repos": [...]} or a plain list."""
    data = {}
    if not cli_people or not cli_repos:
        with open(path) as f:
            data = json.load(f)
    people = [p.strip() for p in cli_people.split(",") if p.strip()] if cli_people else load_people(data)
    repos = cli_repos or (data.get("repos") if isinstance(data, dict) else None) or ["apache/kafka"]
    return people, repos


def load_people(data):
    if isinstance(data, dict):
        data = data.get("users") or data.get("people") or list(data.keys())
    out = []
    for p in data:
        if isinstance(p, str):
            out.append(p)
        elif isinstance(p, dict):
            for k in ("github", "login", "id", "name"):
                if p.get(k):
                    out.append(p[k])
                    break
    seen, uniq = set(), []
    for p in out:
        if p.lower() not in seen:
            seen.add(p.lower())
            uniq.append(p)
    return uniq


def owner_scope(repos):
    """Search strings are capped at 256 chars, so 20 repo: qualifiers won't fit.
    Scoping by owner (user:apache user:kubernetes-sigs ...) keeps the search small
    enough and already drops forks and unrelated repos; exact repos are filtered
    client-side afterwards."""
    owners = []
    for r in repos:
        o = r.split("/")[0]
        if o not in owners:
            owners.append(o)
    scope = " ".join(f"user:{o}" for o in owners)
    return scope if len(scope) <= 180 else ""


def search_string(login, state, since, scope="", role="author"):
    who = {"reviewer": f"reviewed-by:{login}", "requested": f"review-requested:{login}",
           "again": f"reviewed-by:{login} -author:{login}"}.get(role, f"author:{login}")
    q = f"{scope} is:pr {who}".strip()
    if state != "any":
        q += f" is:{state}"
    if since:
        if role == "reviewer" or state in ("open", "any"):
            # submitting a review bumps updatedAt, so this keeps every PR reviewed since then;
            # the exact review time is checked client-side
            q += f" updated:>={since}"
        elif state == "merged":
            q += f" merged:>={since}"
        elif state == "closed":
            q += f" closed:>={since}"
    if len(q) > 256 and role == "again":   # keep the owner scope as long as possible: without it the search reaches
        q = q.replace(f" -author:{login}", "")   # organizations that refuse this token; own PRs are dropped client-side too
    if len(q) > 256 and scope:   # search length cap; drop the owner scope, repos are filtered client-side anyway
        return search_string(login, state, since, "", role)
    return q


def build_query(authors, state, since, scope="", cursors=None, role="author", per=PER_AUTHOR):
    # only open PRs need the timeline; it makes the query noticeably heavier
    headline = " messageHeadline" if role == "again" else ""
    timeline = f'''
      timelineItems(last: {TIMELINE}, itemTypes: [PULL_REQUEST_COMMIT, PULL_REQUEST_REVIEW, ISSUE_COMMENT]) {{
        filteredCount
        nodes {{
          __typename
          ... on PullRequestCommit {{ commit {{ committedDate{headline} }} }}
          ... on PullRequestReview {{ submittedAt state author {{ __typename login }} }}
          ... on IssueComment {{ createdAt author {{ __typename login }} }}
        }}
      }}''' if state == "open" else ""
    parts = []
    for i, a in enumerate(authors):
        q = search_string(a, state, since, scope, role).replace('"', '\\"')
        after = f', after: "{cursors[a]}"' if cursors and cursors.get(a) else ""
        # reviewer and again mode: this person's own reviews on the PR (verdict, count, when)
        mine = (f'\n      mine: reviews(author: "{a}", last: 20) {{ totalCount nodes {{ state submittedAt }} }}'
                if role in ("reviewer", "again") else "")
        # mergeable and the CI rollup are the expensive fields, and only open PRs show them;
        # asking for them on merged/closed PRs is what trips GitHub's per-query resource limit
        checks = "" if role == "reviewer" or state not in ("open", "any") else '''
      mergeable
      commits(last: 1) { nodes { commit { statusCheckRollup { state } } } }'''
        parts.append(f'''
  a{i}: search(type: ISSUE, query: "{q}", first: {per}{after}) {{
    issueCount
    pageInfo {{ hasNextPage endCursor }}
    nodes {{ ... on PullRequest {{
      number title url isDraft createdAt updatedAt mergedAt state reviewDecision
      authorAssociation additions deletions
      author {{ __typename login }}{checks}
      repository {{ nameWithOwner }}
      labels(first: 6) {{ nodes {{ name }} }}
      comments {{ totalCount }}
      reviews(first: 1) {{ totalCount }}{mine}{timeline}
    }} }}
  }}''')
    return "query {" + "".join(parts) + "\n  rateLimit { cost remaining resetAt }\n}"


class Transient(Exception):
    """GitHub kept timing out (502/503/504) or cut the response short on this request."""


# stderr fragments that mean "GitHub gave up on this request, try again".
# A timed-out query sometimes comes back as an empty or cut-off body instead of a
# clean 502, which gh reports as a JSON parse error.
class TooHeavy(Transient):
    """GitHub refused the query as too expensive; retrying the same request can't help."""


TOO_HEAVY = "Resource limits for this query exceeded"
TRANSIENT = ("502", "503", "504", "timeout", "rate limit",
             "unexpected end of JSON input", "unexpected EOF", "invalid character",
             "connection reset", "stream error")


# GraphQL rate-limit points spent by this run, taken from the rateLimit field of every response.
QUOTA = {"requests": 0, "cost": 0, "remaining": None, "resetAt": None}
QUOTA_LOCK = threading.Lock()


def gh_graphql(query, retries=RETRIES):
    for attempt in range(retries):
        r = subprocess.run(["gh", "api", "graphql", "-f", f"query={query}"],
                           capture_output=True, text=True)
        why = (r.stderr.strip().splitlines() or ["no error message"])[-1]
        transient = r.returncode != 0 and any(c in r.stderr for c in TRANSIENT)
        if TOO_HEAVY in r.stderr or TOO_HEAVY in r.stdout:
            raise TooHeavy(TOO_HEAVY)
        data = None
        if r.returncode == 0:
            try:
                data = json.loads(r.stdout)
            except ValueError:   # exit 0 but the body was cut off
                transient, why = True, "truncated response"
        if transient and attempt < retries - 1:
            wait = 3 * (attempt + 1)
            print(f"  transient error ({why}), retry in {wait}s", file=sys.stderr)
            time.sleep(wait)
            continue
        if transient:
            raise Transient(r.stderr or why)
        if r.returncode != 0:
            sys.exit(f"gh api failed:\n{r.stderr}")
        if data.get("errors"):
            sys.exit(f"GraphQL errors:\n{json.dumps(data['errors'], indent=2)}")
        rl = data["data"].get("rateLimit")
        if rl:
            with QUOTA_LOCK:
                QUOTA["requests"] += 1
                QUOTA["cost"] += rl["cost"]
                # requests run concurrently, so the lowest "remaining" seen is the latest one
                if QUOTA["remaining"] is None or rl["remaining"] < QUOTA["remaining"]:
                    QUOTA["remaining"], QUOTA["resetAt"] = rl["remaining"], rl["resetAt"]
        return data["data"]


MIN_PER = 5    # smallest page size tried before giving up on a request


def fetch_chunk(chunk, state, since, scope, role="author"):
    """Fetch every page for these logins. A request that keeps timing out, or that GitHub
    rejects as too expensive, is retried smaller: first fewer PRs per page, then fewer
    people per request."""
    out = {login: [] for login in chunk}
    cursors, pending = {}, list(chunk)
    per, width = PER_AUTHOR, len(chunk)
    while pending:
        batch = pending[:width]
        shrinkable = per > MIN_PER or width > 1
        try:
            data = gh_graphql(build_query(batch, state, since, scope, cursors, role, per),
                              retries=2 if shrinkable else RETRIES)
        except Transient as ex:
            if not shrinkable:
                sys.exit(f"gh api failed:\n{ex}")
            if per > MIN_PER:
                per = max(MIN_PER, per // 2)
            else:
                width = max(1, width // 2)
            why = "too expensive" if isinstance(ex, TooHeavy) else "timed out"
            print(f"  {why}, shrinking request to {width} people x {per} PRs", file=sys.stderr)
            continue
        nxt = []
        for j, login in enumerate(batch):
            block = data[f"a{j}"]
            out[login].extend(n for n in block["nodes"] if n)
            if block["pageInfo"]["hasNextPage"]:
                cursors[login] = block["pageInfo"]["endCursor"]
                nxt.append(login)
        pending = nxt + pending[width:]
    return out


def fetch(people, repos, state, since, all_repos=False, role="author"):
    wanted = {r.lower() for r in repos}
    scope = "" if all_repos else owner_scope(repos)
    chunks = [people[i:i + BATCH] for i in range(0, len(people), BATCH)]
    result, done, t0 = {}, 0, time.time()
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        for out in ex.map(lambda c: fetch_chunk(c, state, since, scope, role), chunks):
            result.update(out)
            done += len(out)
            print(f"fetched {done}/{len(people)} ({time.time() - t0:.0f}s)", file=sys.stderr)
    print(f"rate limit: {QUOTA['requests']} requests cost {QUOTA['cost']} points, "
          f"{QUOTA['remaining']} left until {QUOTA['resetAt']}", file=sys.stderr)
    if not all_repos:
        for login in result:
            result[login] = [p for p in result[login]
                             if p["repository"]["nameWithOwner"].lower() in wanted]
    if role == "reviewer":
        # drop their own PRs, and PRs whose reviews by them all predate --since
        for login in result:
            keep = []
            for p in result[login]:
                if ((p.get("author") or {}).get("login") or "").lower() == login.lower():
                    continue
                subs = submitted(p)
                if subs and (not since or subs[-1]["submittedAt"][:10] >= since):
                    keep.append(p)
            result[login] = keep
    return result


def submitted(pr):
    """The group owner's own submitted reviews on pr, oldest first (reviewer mode)."""
    nodes = (pr.get("mine") or {}).get("nodes") or []
    return sorted((r for r in nodes if r and r.get("submittedAt") and r.get("state") != "PENDING"),
                  key=lambda r: r["submittedAt"])


def verdict(subs):
    """A reviewer's standing verdict, the way GitHub shows it: the latest approve /
    request-changes / dismissed wins over later plain comments."""
    for r in reversed(subs):
        if r["state"] in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            return r["state"]
    return "COMMENTED" if subs else ""


def days_ago(iso):
    t = dt.datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return (dt.datetime.now(dt.timezone.utc) - t).days


def review_label(pr):
    if pr["state"] == "MERGED":
        return "merged", "ok"
    if pr["state"] == "CLOSED":
        return "closed", "muted"
    if pr["isDraft"]:
        return "draft", "muted"
    d = pr["reviewDecision"]
    if d == "APPROVED":
        return "approved", "ok"
    if d == "CHANGES_REQUESTED":
        return "changes requested", "warn"
    if pr["reviews"]["totalCount"] == 0:
        return "no review", "bad"
    return "in review", "info"


def ci_state(pr):
    """SUCCESS / FAILURE / PENDING / None (no checks or unknown)."""
    try:
        st = pr["commits"]["nodes"][0]["commit"]["statusCheckRollup"]["state"]
    except (KeyError, IndexError, TypeError):
        return None
    return {"SUCCESS": "SUCCESS", "FAILURE": "FAILURE", "ERROR": "FAILURE",
            "PENDING": "PENDING", "EXPECTED": "PENDING"}.get(st)


def answered(pr, login):
    """When the author first pushed or replied after login's last review or comment on this open PR,
    or "" when there is nothing new for login to look at: no answer yet, already approved, or a draft.
    Merging the target branch into the PR doesn't count as an answer."""
    subs, login = submitted(pr), login.lower()
    author = ((pr.get("author") or {}).get("login") or "").lower()
    if not subs or author == login or verdict(subs) == "APPROVED" or pr["isDraft"] or WIP.search(pr["title"]):
        return ""
    mine, theirs = [subs[-1]["submittedAt"]], []
    for n in (pr.get("timelineItems") or {}).get("nodes") or []:
        if not n:
            continue
        if n.get("__typename") == "PullRequestCommit":
            if not (n["commit"].get("messageHeadline") or "").startswith(("Merge branch ", "Merge remote-tracking ")):
                theirs.append(n["commit"]["committedDate"])
            continue
        who, when = ((n.get("author") or {}).get("login") or "").lower(), n.get("submittedAt") or n.get("createdAt")
        if when and who in (login, author):
            (mine if who == login else theirs).append(when)
    return min((t for t in theirs if t > max(mine)), default="")


def ball(pr):
    """Who an open PR is waiting on: ("reviewer" | "merge" | "author", since_iso), or None.

    Walks the PR's recent commits, reviews and comments in time order:
      - a commit or comment by the PR author hands the ball to reviewers; if it was
        already theirs, the wait keeps counting from the first unanswered author action
      - any other person's review or comment hands it back to the author
      - an approval leaves the author nothing to do, so it becomes "merge" from then on
    Bots are ignored. Drafts, closed PRs and results without a timeline return None.
    """
    if pr["state"] != "OPEN" or pr["isDraft"] or not pr.get("timelineItems"):
        return None
    tl = pr["timelineItems"]
    me = ((pr.get("author") or {}).get("login") or "").lower()
    events = []
    for n in tl["nodes"]:
        if not n:
            continue
        t = n.get("__typename")
        if t == "PullRequestCommit":
            events.append((n["commit"]["committedDate"], "author"))
            continue
        when = n.get("submittedAt") if t == "PullRequestReview" else n.get("createdAt")
        a = n.get("author") or {}
        login = (a.get("login") or "").lower()
        if not when or not login or a.get("__typename") == "Bot" or login.endswith("[bot]"):
            continue
        if login == me:
            events.append((when, "author"))
        elif t == "PullRequestReview" and n.get("state") == "APPROVED":
            events.append((when, "merge"))
        else:
            events.append((when, "reviewer"))
    events.sort()
    # Before anything happens the PR waits for its first review. If the timeline was
    # cut off, start from the oldest event we have instead of the creation time.
    truncated = tl.get("filteredCount", 0) > len(tl["nodes"])
    whose, since = "reviewer", (events[0][0] if truncated and events else pr["createdAt"])
    for when, side in events:
        if side == "author":
            if whose == "author":
                whose, since = "reviewer", when
        elif side == "merge":
            whose, since = "merge", when
        else:
            whose, since = "author", when
    return whose, since


def dispatch_target(cli):
    """(owner/repo, workflow file) for the page's refresh link.
    --dispatch owner/repo:file.yml, or auto-detected inside GitHub Actions."""
    if cli:
        repo, _, wf = cli.partition(":")
        return (repo, wf) if repo and wf else None
    ref = os.environ.get("GITHUB_WORKFLOW_REF", "")   # owner/repo/.github/workflows/x.yml@refs/heads/main
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if ref and repo and "/.github/workflows/" in ref:
        return repo, ref.split("/.github/workflows/")[1].split("@")[0]
    return None


# verdict -> (shown text, css class, word for the filter box)
VERDICT = {"APPROVED": ("✓ approved", "mv-ok", "approved"),
           "CHANGES_REQUESTED": ("± changes requested", "mv-cr", "changes requested"),
           "COMMENTED": ("💬 commented", "mv-c", "commented"),
           "DISMISSED": ("✕ dismissed", "mv-c", "dismissed")}


SITE_NAME = "源來適你 Dashboard"   # 每一頁左上角的網站名，gcp_cost.html 也有寫
SITE_URL = "https://opensource4you.github.io/clip/"
SITE_ABOUT = "源來適你社群的成員在各個開源專案開了哪些 PR、哪些在等 review，每 30 分鐘更新一次。"
JOIN_URL = "https://github.com/opensource4you/readme/issues/new?template=join.yml"
SLACK_URL = "https://opensource4you.tw/slack/join"
MENTOR_URL = "https://github.com/opensource4you/readme#比較熱鬧的專案"

HERE = os.path.dirname(os.path.abspath(__file__))
SLEEP_DAYS = 90     # requested mode: no activity at all for this long is folded away by default
SMALL_LABELS = 3    # labels shown per PR; the rest go into a "+N"
NOISE_LABELS = ("cncf-cla:", "release-note", "size/", "size:")   # say nothing a mentor needs, or are shown another way


def load_projects(path=os.path.join(HERE, "projects.json")):
    """projects.json: several repos that belong to one project, and that project's public Slack channel.
    A repo that isn't listed is a project of its own, named after the repo."""
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


PROJECTS = load_projects()
PROJECT_OF = {r.lower(): name for name, p in PROJECTS.items() for r in p.get("repos", [])}


def project_of(repo):
    return PROJECT_OF.get(repo.lower(), repo.split("/")[-1])


def is_bot(author):
    login = (author or {}).get("login") or ""
    return (author or {}).get("__typename") == "Bot" or login.endswith("[bot]") or login in ("dependabot", "renovate", "github-actions")


def activity(pr):
    """(people who reviewed this open PR, newest first; what happened last, as {"who", "what", "at"}) from the fetched timeline."""
    seen, last = [], None
    author = ((pr.get("author") or {}).get("login") or "").lower()
    events = []
    for n in (pr.get("timelineItems") or {}).get("nodes") or []:
        if not n:
            continue
        t = n.get("__typename")
        if t == "PullRequestCommit":
            events.append((n["commit"]["committedDate"], (pr.get("author") or {}).get("login") or "ghost", "push"))
            continue
        a, when = n.get("author") or {}, n.get("submittedAt") if t == "PullRequestReview" else n.get("createdAt")
        if not when or not a.get("login") or is_bot(a):
            continue
        what = "comment" if t == "IssueComment" else {"APPROVED": "approve", "CHANGES_REQUESTED": "request changes"}.get(n.get("state"), "review")
        events.append((when, a["login"], what))
        if t == "PullRequestReview" and a["login"].lower() != author:
            seen.append((when, a["login"]))
    if events:
        at, who, what = max(events)
        last = {"who": who, "what": what, "at": at}
    names = []
    for _, who in sorted(seen, reverse=True):
        if who not in names:
            names.append(who)
    return names, last


def next_step(d):
    """One line for the author of an open PR: what to do now."""
    if d["draft"]:
        return "還是 draft。準備好就按 Ready for review，reviewer 才會開始看"
    todo = []
    if d["ci"] == "failed":
        todo.append("CI 沒過，先看是哪個測試")
    if d["conflict"]:
        todo.append("有 conflict，要 rebase")
    if d["turn"] == "author":
        todo.append("reviewer 要求修改，還沒改完" if d["status"] == "changes requested" else "有人看過或留言了，還沒回")
    if d["turn"] == "author" and d["wait"] >= SLEEP_DAYS:
        todo.append(f"超過 {SLEEP_DAYS} 天沒動了，還要做就回一下，不做可以先關掉")
    if todo:
        return "；".join(todo)
    if d["turn"] == "merge":
        return "有人 approve 了，可以問 committer 還差什麼才能 merge"
    if d["turn"] == "reviewer":
        return ("等很久了，可以到 Slack 請大家幫忙看" if d["wait"] >= 7 else "等 reviewer，這幾天先放著就好")
    return ""


def describe(login, p, role, members=()):
    """Everything the pages, the JSON and the AI-readable lists say about one PR in login's group."""
    status, cls = review_label(p)
    author = (p.get("author") or {}).get("login") or "ghost"
    is_open = p["state"] == "OPEN"
    draft = bool(is_open and (p["isDraft"] or WIP.search(p["title"])))   # [WIP] in the title means the same as a draft
    b = None if draft else ball(p)
    reviewers, last = activity(p) if is_open else ([], None)
    d = {
        "login": login, "author": author, "repo": p["repository"]["nameWithOwner"], "number": p["number"],
        "title": p["title"], "url": p["url"], "state": p["state"].lower(), "status": status,
        "project": project_of(p["repository"]["nameWithOwner"]), "draft": draft,
        "turn": b[0] if b else "draft" if draft else "", "since": b[1] if b else "",
        "wait": days_ago(b[1]) if b else 0,
        "ci": {"SUCCESS": "passed", "FAILURE": "failed", "PENDING": "pending"}.get(ci_state(p), "") if is_open else "",
        "conflict": bool(is_open and p.get("mergeable") == "CONFLICTING"),
        "created": p["createdAt"], "updated": p["updatedAt"], "merged": p.get("mergedAt") or "",
        "comments": p["comments"]["totalCount"], "labels": [l["name"] for l in p["labels"]["nodes"]],
        "additions": p.get("additions"), "deletions": p.get("deletions"),
        # GraphQL answers NONE for these authors where REST says FIRST_TIME_CONTRIBUTOR; both mean no commit in the repo yet
        "first": p.get("authorAssociation") in ("FIRST_TIME_CONTRIBUTOR", "FIRST_TIMER", "NONE") and p["state"] != "MERGED" and not is_bot(p.get("author")),
        "bot": is_bot(p.get("author")), "member": author.lower() in members,
        "reviewers": reviewers, "last": last, "cls": cls,
    }
    if b:
        d["stale"] = d["wait"] >= WAIT_DAYS
    else:   # drafts, or results cached before the timeline was fetched
        d["stale"] = is_open and not draft and days_ago(p["updatedAt"]) >= WAIT_DAYS
    if role == "reviewer":
        subs = submitted(p)
        mv = verdict(subs)
        d.update(verdict=mv, my_reviews=len(subs), reviewed=subs[-1]["submittedAt"] if subs else p["updatedAt"],
                 # still open and not approved by this reviewer: the PRs they may still owe a look,
                 # whatever the PR's overall status says (others may already have approved it)
                 pending=bool(is_open and not p["isDraft"] and mv != "APPROVED"))
    if p.get("again"):
        d["again"] = p["again"]
    if role == "author" and is_open:
        d["next"] = next_step(d)
    return d


def took(d):
    """days from opening to merge (or to last update for closed-unmerged)."""
    a, b = (dt.datetime.fromisoformat(x.replace("Z", "+00:00")) for x in (d["created"], d["merged"] or d["updated"]))
    return max(0, (b - a).days)


def arrange(prs, role, state):
    """Order inside one person's group."""
    if role == "reviewer":     # most recently reviewed first
        return sorted(prs, key=lambda d: d["reviewed"], reverse=True)
    if role == "requested":    # what this person can act on first, longest wait on top; then what waits for its author; drafts last
        return sorted(prs, key=lambda d: ({"reviewer": 0, "merge": 0, "author": 1}.get(d["turn"], 2), d["since"], d["updated"]))
    if state == "open":        # the PR that has gone longest without progress first; drafts last
        return sorted(prs, key=lambda d: (0, d["since"], d["updated"]) if d["since"] else (1, "", d["updated"]))
    return sorted(prs, key=lambda d: d["updated"], reverse=True)


def web_assets(ext):
    """CSS or JS put inside the page, so one HTML file is enough: every web/pages/*.<ext> in name order."""
    out = []
    for path in sorted(glob.glob(os.path.join(HERE, "web", "pages", "*." + ext))):
        with open(path, encoding="utf-8") as f:
            out.append(f.read())
    return "".join(out)


def esc(s):
    return html.escape(str(s))


def title_html(s):
    """PR titles use `code` a lot; show it as code."""
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", esc(s))


def date_cell(iso):
    return f'<td class="n" title="{esc(iso[:10])}">{days_ago(iso)}d</td>'


def user_link(login):
    return f'<a href="https://github.com/{esc(login)}" target="_blank" rel="noopener">{esc(login)}</a>'


def nav_html(nav, out_name, sides=()):
    """The links between pages. sides are the two halves of one page (see --side): the link to either is the current one on both."""
    here = os.path.basename(out_name)
    group = {here} | ({href for _, href in sides} if any(href == here for _, href in sides) else set())
    items = [f'<a href="{esc(href)}"{" aria-current=page" if href in group else ""}>{esc(label)}</a>' for label, href in nav or []]
    return '<nav class="pages" aria-label="頁面">' + "".join(items) + "</nav>" if items else ""


def sides_html(sides, out_name):
    here = os.path.basename(out_name)
    if not any(href == here for _, href in sides):
        return ""
    return '<nav class="sides" aria-label="Review">' + "".join(
        f'<a href="{esc(href)}"{" aria-current=page" if href == here else ""}>{esc(label)}</a>' for label, href in sides) + "</nav>"


ICON = ("data:image/svg+xml," + "%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='7' fill='%230645ad'/%3E"
        "%3Cg fill='none' stroke='%23fff' stroke-width='2.6'%3E%3Ccircle cx='10' cy='9' r='3'/%3E%3Ccircle cx='10' cy='23' r='3'/%3E%3Ccircle cx='22' cy='23' r='3'/%3E"
        "%3Cpath d='M10 12v8M22 20v-6a5 5 0 0 0-5-5h-2'/%3E%3C/g%3E%3C/svg%3E")

ABOUT = f'''<dialog id="about" aria-labelledby="about-t"><form method="dialog"><button class="x" aria-label="關閉">×</button></form>
<h2 id="about-t">這個網站怎麼看</h2>
<p>{SITE_ABOUT}名單是 GitHub 上 <a href="https://github.com/opensource4you" target="_blank" rel="noopener">opensource4you</a> 組織的成員。</p>
<h3>想讓自己的 PR 出現在這裡</h3>
<p>用你的 GitHub 帳號<a href="{esc(JOIN_URL)}" target="_blank" rel="noopener">開一張申請單</a>，收到邀請後按接受，之後開的 PR 就會自動列進來。還沒進 Slack 的話，<a href="{SLACK_URL}" target="_blank" rel="noopener">從這裡加入</a>；想知道每個專案該找誰，看 <a href="{MENTOR_URL}" target="_blank" rel="noopener">mentor 名單</a>。</p>
<h3>標記是什麼意思</h3>
<dl>
<dt>等 reviewer</dt><dd>作者最後有動作（開 PR、push、回覆），正在等別人看。天數從還沒人回應的那一次算起。</dd>
<dt>等作者</dt><dd>最後是別人 review 或留言，輪到作者處理。</dd>
<dt>等 merge</dt><dd>已經有人 approve，剩下 merge。</dd>
<dt>紅色的天數</dt><dd>超過 {WAIT_DAYS} 天沒有進展。</dd>
<dt>no review</dt><dd>還沒有任何人交過 review。</dd>
<dt>🌱 第一次</dt><dd>作者還沒有 commit 進過這個 repo，很需要有人帶一下。</dd>
<dt>🔁 看過後有更新</dt><dd>在 Review 頁：這個人看過之後，作者又 push 或回覆了，而他還沒 approve，要再看一次。</dd>
<dt>+12 −3</dt><dd>改了幾行，想先看小的可以用「排隊」再選「改動最小」。</dd>
</dl>
<h3>小技巧</h3>
<p>按 <kbd>/</kbd> 直接搜尋，可以打好幾個字，前面加 <code>-</code> 是排除，例如 <code>kafka streams -draft</code>。篩選條件會寫在網址上，複製網址給別人就看到一樣的畫面。</p>
<p>按名字旁邊的「只看這個人」，每個 PR 會寫下一步該做什麼，也可以複製訊息到 Slack 請人看。</p>
<h3>給 AI 和程式讀</h3>
<p>請 AI 掃 PR 時給它 <a href="llms.txt">llms.txt</a>，裡面有每個專案的精簡清單和 JSON，不用讀整個網頁。</p>
</dialog>'''


def shell(title, desc, nav, out_name, head, body, scripts, now, refresh="", feed="", conf=None, sides=()):
    """The frame every generated page shares."""
    og = f'<meta property="og:title" content="{esc(title)} · {SITE_NAME}"><meta property="og:description" content="{esc(desc)}"><meta property="og:type" content="website"><meta property="og:site_name" content="{SITE_NAME}">'
    with open(os.path.join(HERE, "web", "shell.js"), encoding="utf-8") as f:
        shell_js = f.read()
    conf_json = json.dumps(conf or {}, ensure_ascii=False).replace("</", "<\\/")
    alt = f'<link rel="alternate" type="application/json" href="{esc(feed)}">' if feed else ""
    return f'''<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>{esc(title)} · {SITE_NAME}</title>
<meta name="description" content="{esc(desc)}">{og}{alt}
<link rel="icon" href="{ICON}">
<script>try{{var t=localStorage.getItem('cprs.theme');if(t)document.documentElement.setAttribute('data-theme',t);}}catch(e){{}}</script>
<style>
{web_assets("css")}</style></head><body>
<a class="skip" href="#main">跳到內容</a>
<div class="layout">
<aside class="side"><div class="head">
<div class="tools"><button id="about-b" type="button">說明</button><button id="theme" type="button" title="顏色：跟系統 / 淺色 / 深色">跟系統</button></div>
<h1>{SITE_NAME}</h1>
{nav_html(nav, out_name, sides)}
<h2 class="sub">{esc(title)}</h2>
{sides_html(sides, out_name)}
<p class="desc">{esc(desc)}</p>
<div class="meta"><time id="built" datetime="{now.isoformat(timespec="seconds")}">generated {now.strftime("%Y-%m-%d %H:%M")} (Taipei)</time>{refresh} · <a href="llms.txt" title="精簡清單和 JSON，請 AI 掃 PR 時給它這個">給 AI 讀的版本</a></div>
{head}</aside>
{body}
</div>
{ABOUT}
<script>
var CPRS={conf_json};
{shell_js}{scripts}</script></body></html>'''


def taipei_now():
    try:
        from zoneinfo import ZoneInfo
        return dt.datetime.now(ZoneInfo("Asia/Taipei"))
    except Exception:
        return dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))


def refresh_link(dispatch):
    if not dispatch:
        return ""
    repo, wf = dispatch
    return (f' · <a href="https://github.com/{esc(repo)}/actions/workflows/{esc(wf)}" target="_blank" rel="noopener" '
            f'title="到 GitHub Actions 按 Run workflow，幾分鐘後這頁就會更新">馬上更新</a>')


TURN = {"reviewer": "等 reviewer", "author": "等作者", "merge": "等 merge"}


def page_text(role, state, since):
    """(title, one-line description, text between the PR count and the people count)"""
    if role == "reviewer":
        return "看過的 PR", f"社群成員從 {since} 起 review 過的別人的 PR，依 reviewer 分組。" if since else "社群成員 review 過的別人的 PR。", " 個 PR，review 的有 "
    if role == "requested":
        return "該看的 PR", "GitHub 上指定社群成員 review 的，加上他們看過之後、作者又有更新的。依該看的人分組，看完就會從這裡消失。還在等作者的排後面。", " 個 PR，該看的有 "
    if state == "open":
        return "Open PR", "社群成員開的、還沒 merge 的 PR。每個人底下最久沒進展的排最前面。", " 個 PR，來自 "
    if state == "merged":
        return "已 merge", f"社群成員從 {since} 起 merge 進各個專案的 PR。" if since else "社群成員 merge 進各個專案的 PR。", " 個 PR，來自 "
    return ("所有 PR" if state == "any" else f"{state.capitalize()} PR") + (f"（{since} 起）" if since else ""), "社群成員的 PR。", " 個 PR，來自 "


def render(result, repos, state, since, dispatch=None, nav=None, out_name="", role="author", members=(), feed="", sides=()):
    e = esc
    revmode, reqmode, openmode = role == "reviewer", role == "requested", state == "open"
    mode = "review" if revmode else "open" if openmode else "done"
    title, desc, counted = page_text(role, state, since)
    members = {m.lower() for m in (members or result)}
    groups = {login: arrange([describe(login, p, role, members) for p in prs], role, state) for login, prs in result.items()}

    sumcols = ('<th data-k="ap" title="目前的結論是 approve 的 PR">approved</th><th data-k="rp" title="幾個不同的 repo">repo</th>' if revmode else
               f'<th data-k="nr" title="還沒有任何人 review">no review</th><th data-k="st" title="{WAIT_DAYS} 天以上沒有進展">≥{WAIT_DAYS} 天</th>' if openmode else
               '<th data-k="rp" title="幾個不同的 repo">repo</th><th data-k="ad" title="從開 PR 到 merge 平均幾天">平均天數</th>')
    # dropdown lists every configured repo; ones without PRs in this page are marked.
    # Private repos never have PRs here (the token can't read them), so they are left out.
    counts = {}
    for prs in groups.values():
        for d in prs:
            counts[d["repo"]] = counts.get(d["repo"], 0) + 1
    listed = sorted((r for r in set(repos) | set(counts) if not r.endswith("-private") or counts.get(r)), key=str.lower)
    options = "".join(f'<option value="{e(name)}">{e(name)}（{n} 個 repo）</option>' for name, n in
                      ((name, sum(project_of(r) == name for r in listed)) for name in PROJECTS) if n > 1)
    options += "".join(f'<option value="{e(r)}">{e(r)}{"" if counts.get(r) else " (0)"}</option>' for r in listed)

    body = []
    for login, prs in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0].lower())):
        if not prs:
            continue
        link = f'<a class="own-page" href="?view=queue&amp;who={e(login)}">只看這個人</a>'
        body.append(
            f'<tr class="grp" id="u-{e(login)}" data-login="{e(login)}"><td colspan="7">'
            f'{user_link(login)} <small></small> <span class="gstat"></span>{link}</td></tr>')
        body.extend(row_html(d, role, mode) for d in prs)
    if revmode:
        heads = ('<th class="n" title="這個人在這個 PR 交了幾次 review">次數</th>'
                 '<th class="n" title="這個人最後一次 review 是幾天前">review</th><th class="n" title="PR 最後更新是幾天前">更新</th>')
    elif openmode:
        heads = ('<th class="n" title="改了幾行">改動</th><th class="n" title="幾天前開的">開了</th>'
                 '<th class="n" title="最後更新是幾天前，push、留言、貼標籤都算">更新</th>')
    else:
        heads = ('<th class="n" title="改了幾行">改動</th><th class="n" title="從開 PR 到 merge 花了幾天">花了</th>'
                 '<th class="n" title="幾天前 merge 的">merge</th>')
    main = ('<main id="main" tabindex="-1"><div id="projects" hidden></div><div id="bar" hidden></div><div id="note" hidden></div>'
            '<table class="prs"><colgroup><col class="c-repo"><col class="c-num"><col class="c-title">'
            '<col class="c-st"><col class="c-n"><col class="c-n"><col class="c-n"></colgroup>'
            '<thead><tr><th class="repo">repo</th><th>#</th><th>標題</th><th>狀態</th>' + heads
            + '</tr></thead><tbody>' + "\n".join(body) + '</tbody></table>'
            '<div id="empty" hidden></div></main>')
    head = f'''<select id="repo" aria-label="只看哪個專案"><option value="">全部 {len(listed)} 個 repo</option>{options}</select>
<input id="q" type="search" placeholder="搜尋：帳號、標題、#編號、狀態" aria-label="搜尋 PR">
<div id="count" role="status"></div>
<div id="fchip" hidden></div>
</div>
<details class="people" open><summary>依人看</summary><table class="summary"><thead><tr><th data-k="login">帳號</th><th data-k="n">PR</th>{sumcols}</tr></thead><tbody id="sum"></tbody></table></details>
'''
    # 表格上面那一排按鈕：tabs 一次選一個（data-turn），toggles 可以疊加（data-<欄位>="1"）
    tabs = [["reviewer", "等 reviewer", "作者做完了，等別人看"], ["merge", "等 merge", "已經有人 approve"],
            ["author", "等作者", "有人看過或留言了，輪到作者"], ["draft", "draft", "作者還沒準備好"]] if openmode else []
    toggles = ([["first", "🌱 第一次", "作者還沒有 commit 進過這個 repo"]] if openmode else []) + (
              [["again", "🔁 看過後有更新", "他 review 過，之後作者又 push 或回覆了"]] if reqmode else []) + (
              [["todo", "還沒 approve", "PR 還開著，而且這個人還沒 approve"]] if revmode else []) + (
              [["member", "夥伴的 PR", "PR 的作者也是社群成員"]] if revmode or reqmode else [])
    conf = {"mode": mode, "role": role, "tabs": tabs, "toggles": toggles, "waitDays": WAIT_DAYS, "sleepDays": SLEEP_DAYS, "counted": counted,
            "projects": {name: {k: v for k, v in p.items() if k != "repos"} for name, p in PROJECTS.items()}, "mentors": MENTOR_URL}
    return shell(title, desc, nav, out_name, head, main, web_assets("js"), taipei_now(), refresh_link(dispatch), feed, conf, sides), groups


def feed_json(groups, title, since):
    """The page as data: one object per PR (per person and PR on the review pages), without the empty fields."""
    skip = ("cls",)
    items = [{k: v for k, v in d.items() if k not in skip and v not in ("", None, False, [])} for prs in groups.values() for d in prs]
    return {"page": title, "generated": taipei_now().isoformat(timespec="seconds"), "since": since or "", "items": items}


WIP = re.compile(r"^\W*(wip|dnm|do not merge|draft)\b", re.I)


def row_html(d, role, mode):
    e = esc
    revmode = role == "reviewer"
    flags, ftext = [], []
    if d["turn"] in TURN:
        last = f'最後是 {d["last"]["who"]} {d["last"]["what"]}，{days_ago(d["last"]["at"])} 天前' if d["last"] else ""
        flags.append(f'<span class="fl turn t-{d["turn"]}{" stale" if d["stale"] else ""}" title="{e(last)}">{TURN[d["turn"]]} {str(d["wait"]) + "d" if d["wait"] else "今天"}</span>')
        ftext.append(TURN[d["turn"]])
        if d["stale"]:
            ftext.append("idle")
    if d["ci"]:
        icon, cls, tip = {"failed": ("✗", "ci-bad", "最新的 commit 有測試沒過"), "pending": ("…", "ci-wait", "最新的 commit 還在跑測試"),
                          "passed": ("✓", "ci-ok", "最新的 commit 測試都過了")}[d["ci"]]
        flags.append(f'<span class="fl {cls}" title="{tip}">{icon} CI</span>')
        ftext.append("ci " + d["ci"])
    if d["conflict"]:
        flags.append('<span class="fl conflict" title="跟目標 branch 有 conflict，作者要 rebase">⚠ conflict</span>')
        ftext.append("conflict")
    days = took(d)
    if revmode:
        mv = d["verdict"]
        if mv:
            vtext, vcls, vword = VERDICT.get(mv, (mv.lower(), "mv-c", mv.lower()))
            flags.insert(0, f'<button type="button" class="fl mv {vcls}">{e(vtext)}</button>')
            ftext.append(vword)
        if d["pending"]:
            flags.append('<button type="button" class="fl todo" title="PR 還開著，而且這個人還沒 approve，按一下只看這種">● pending</button>')
            ftext.append("pending")
        tail = f'<td class="n">{d["my_reviews"]}</td>' + date_cell(d["reviewed"]) + date_cell(d["updated"])
    else:
        size = (f'<td class="n size"><span class="add">+{d["additions"]}</span> <span class="del">−{d["deletions"]}</span></td>'
                if d["additions"] is not None else '<td class="n"></td>')
        tail = size + (date_cell(d["created"]) + date_cell(d["updated"]) if mode == "open" else
                       f'<td class="n">{days}d</td>' + date_cell(d["merged"] or d["updated"]))
    sub = []
    if role == "author":     # the group header already says who; needed once the list is not grouped
        sub.append(f'<span class="by own">{user_link(d["author"])}</span>')
    else:
        sub.append(f'<span class="by">by {user_link(d["author"])}</span>')
        ftext.append(d["author"])
    if d["first"]:
        sub.append('<span class="seed" title="作者還沒有 commit 進過這個 repo">🌱 第一次</span>')
        ftext.append("第一次")
    if d.get("again"):
        sub.append(f'<span class="again" title="{e(d["login"])} 看過之後，作者在 {days_ago(d["again"])} 天前又 push 或回覆了">🔁 看過後有更新</span>')
        ftext.append("again")
    if d["reviewers"]:
        more = f' 等 {len(d["reviewers"])} 人' if len(d["reviewers"]) > 3 else ""
        sub.append(f'<span class="seen" title="交過 review：{e("、".join(d["reviewers"]))}">👀 {e("、".join(d["reviewers"][:3]))}{more}</span>')
    if d["comments"] and not revmode:
        sub.append(f'<span class="cm" title="留言數">💬 {d["comments"]}</span>')
    labels = [l for l in d["labels"] if not l.lower().startswith(NOISE_LABELS)]
    sub += [f'<span class="lbl">{e(l)}</span>' for l in labels[:SMALL_LABELS]]
    if len(labels) > SMALL_LABELS:
        sub.append(f'<span class="lbl" title="{e("、".join(labels[SMALL_LABELS:]))}">+{len(labels) - SMALL_LABELS}</span>')
    noise = "" if role != "requested" else "bot" if d["bot"] else "old" if days_ago(d["updated"]) >= SLEEP_DAYS else ""
    data = {"login": d["login"], "repo": d["repo"], "proj": d["project"], "status": d["status"], "turn": d["turn"],
            "since": d["since"], "stale": int(d["stale"]), "conflict": int(d["conflict"]), "days": days,
            "created": d["created"], "at": d.get("reviewed") or d["merged"] or d["updated"],
            "size": (d["additions"] or 0) + (d["deletions"] or 0), "first": int(d["first"]), "member": int(d["member"]), "noise": noise,
            "next": d.get("next", ""), "mine": d.get("verdict", ""), "todo": int(d.get("pending", False)), "again": int(bool(d.get("again"))),
            "text": " ".join(ftext + d["labels"][SMALL_LABELS:])}   # 搜尋用，畫面上看不到或寫法不同的字
    attrs = " ".join(f'data-{k}="{e(v)}"' for k, v in data.items() if v not in ("", 0) or k == "days")
    repo = d["repo"].split("/")[-1]
    return (f'<tr class="pr" {attrs}><td class="repo" title="{e(d["repo"])}">{e(repo)}</td>'
            f'<td class="num"><a href="{e(d["url"])}" target="_blank" rel="noopener" tabindex="-1">#{d["number"]}</a></td>'
            f'<td class="title"><span class="mrepo">{e(repo)} #{d["number"]}</span><a class="t" href="{e(d["url"])}" target="_blank" rel="noopener">{title_html(d["title"])}</a><div>{"".join(sub)}</div></td>'
            f'<td><button type="button" class="st {d["cls"]}">{e(d["status"])}</button>{"".join(flags)}</td>{tail}</tr>')


def kudos_html(path):
    """A kudos card under the people table in the sidebar that shows one random line from kudos.json on each load.
    kudos.json: {"<login>": [{"text": "...", "ref": "owner/repo#123"}, ...]}; text reads after the login.
    Returns (card, assets): the card goes at the bottom of the sidebar (top on narrow screens), the style and script before </body>."""
    with open(path) as f:
        kudos = json.load(f)
    data = [[login, [[k["text"], k.get("ref") or ""] for k in lines if k.get("text")]]
            for login, lines in kudos.items()]
    data = [d for d in data if d[1]]
    if not data:
        return "", ""
    blob = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    card = """<section id="kudo" hidden><div class="kh"><b>你知道嗎？</b><button id="kudo-x" title="關閉">×</button></div><p id="kudo-t"></p><button id="kudo-next" title="看下一則">更多優秀貢獻 →</button></section>
"""
    assets = """<style>
#kudo{flex:none;margin:14px 0 0;padding:12px 16px 10px;box-sizing:border-box;
  background:var(--panel);color:var(--fg);border:1px solid var(--line2);border-left:4px solid var(--link);border-radius:8px;font-size:15px;line-height:1.7}
#kudo[hidden]{display:none} #kudo .kh{display:flex;justify-content:space-between;align-items:center}
#kudo .kh b{color:var(--link);font-size:16px;font-weight:700} #kudo button{font:inherit;font-size:13px;background:none;border:0;color:var(--muted);cursor:pointer;padding:2px 6px}
#kudo button:hover{color:var(--fg)} #kudo p{margin:6px 0 4px} #kudo .who{font-weight:600} #kudo .kref{color:var(--muted);font-size:13px;white-space:nowrap}
#kudo #kudo-next{padding:2px 0;color:var(--link)}
</style>
<script>
(function(){
  var D=""" + blob + """, el=document.getElementById('kudo'), t=document.getElementById('kudo-t'), last=-1;
  if(!el)return;
  try{if(sessionStorage.getItem('kudo.off'))return;}catch(e){}
  function esc(s){return s.replace(/[&<>"']/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];});}
  function pick(){
    var i=Math.floor(Math.random()*D.length); if(D.length>1&&i===last)i=(i+1)%D.length; last=i;
    var who=D[i][0], ls=D[i][1], l=ls[Math.floor(Math.random()*ls.length)], ref=l[1], a='';
    if(ref.indexOf('#')>0){var r=ref.split('#');a=' <a class="kref" href="https://github.com/'+esc(r[0])+'/pull/'+esc(r[1])+'" target="_blank" rel="noopener">'+esc(r[0].split('/').pop())+'#'+esc(r[1])+'</a>';}
    t.innerHTML='<a class="who" href="https://github.com/'+esc(who)+'" target="_blank" rel="noopener">'+esc(who)+'</a> '+esc(l[0])+a;
  }
  pick(); el.hidden=false;
  document.getElementById('kudo-next').addEventListener('click',pick);
  document.getElementById('kudo-x').addEventListener('click',function(){el.hidden=true;try{sessionStorage.setItem('kudo.off','1');}catch(e){}});
})();
</script>
"""
    return card, assets


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--people-file", default="people_all.json", help='{"users": [...], "repos": [...]}')
    ap.add_argument("--people", help="comma-separated logins, overrides the file")
    ap.add_argument("--repo", action="append", help="repeatable; overrides repos in the file")
    ap.add_argument("--all-repos", action="store_true", help="don't filter by repo list")
    ap.add_argument("--state", choices=["open", "merged", "closed", "any"], default="open")
    ap.add_argument("--since", help="YYYY-MM-DD; merged/closed on or after (author), reviewed on or after (reviewer), "
                                    "updated on or after (open/any)")
    ap.add_argument("--role", choices=["author", "reviewer", "requested"], default="author",
                    help="author: PRs they opened; reviewer: PRs by others that they reviewed; "
                         "requested: open PRs that wait for their review")
    ap.add_argument("--out", default="community_prs.html")
    ap.add_argument("--cache-dir", default=CACHE_DIR,
                    help=f"where raw results are kept (default {CACHE_DIR}, env COMMUNITY_PRS_CACHE)")
    ap.add_argument("--no-cache", action="store_true", help="neither read nor write the cache")
    ap.add_argument("--dispatch", metavar="OWNER/REPO:FILE.yml",
                    help="add a link to this workflow's Actions page for manual refresh; auto-detected inside GitHub Actions")
    ap.add_argument("--nav", action="append", metavar="LABEL=FILE",
                    help="repeatable; links between generated pages, e.g. --nav open=index.html --nav 'merged 30d=merged.html'")
    ap.add_argument("--side", action="append", metavar="LABEL=FILE",
                    help="repeatable; pages that are the halves of one page, with a switch between them under the title")
    ap.add_argument("--max-age", type=int, default=0, metavar="MIN",
                    help="reuse cached results younger than MIN minutes (0 = always fetch)")
    ap.add_argument("--json", metavar="FILE", help="also write what the page shows as JSON")
    ap.add_argument("--kudos", metavar="FILE",
                    help="kudos.json; show one random line from it in a card under the people table")
    args = ap.parse_args()

    people, repos = load_config(args.people_file, args.people, args.repo)
    if not people:
        sys.exit("no people found")

    nav, sides = ([tuple(n.split("=", 1)) for n in (names or []) if "=" in n] for names in (args.nav, args.side))

    # One cache file per query shape, so kafka-only and all-repos runs don't evict each other.
    key = {"people": sorted(p.lower() for p in people), "repos": sorted(repos),
           "state": args.state, "since": args.since, "all_repos": args.all_repos, "role": args.role,
           "v": 4}   # v4: requested also holds PRs to look at again; bump when the query shape changes
    cache_path = os.path.join(args.cache_dir, hashlib.sha1(json.dumps(key, sort_keys=True).encode()).hexdigest() + ".json")
    result = None
    if args.max_age > 0 and not args.no_cache:
        try:
            with open(cache_path) as f:
                cached = json.load(f)
            age = (time.time() - cached["fetched_at"]) / 60
            if age <= args.max_age:
                result = cached["result"]
                print(f"using cache from {age:.0f} min ago ({cache_path})", file=sys.stderr)
        except (OSError, KeyError, ValueError):
            pass
    if result is None:
        result = fetch(people, repos, args.state, args.since, args.all_repos, args.role)
        if args.role == "requested":
            # PRs without any activity for SLEEP_DAYS are folded away on the page, so don't look for older ones
            recent = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=SLEEP_DAYS)).date().isoformat()
            for login, prs in fetch(people, repos, args.state, recent, args.all_repos, "again").items():
                asked = {p["url"] for p in result.get(login, [])}   # still requested: already on the list
                for p in prs:
                    p["again"] = answered(p, login) if p["url"] not in asked else ""
                result[login] = result.get(login, []) + [p for p in prs if p["again"]]
        if not args.no_cache:
            os.makedirs(args.cache_dir, exist_ok=True)
            tmp = cache_path + ".tmp"
            with open(tmp, "w") as f:
                json.dump({"fetched_at": time.time(), "key": key, "result": result}, f)
            os.replace(tmp, cache_path)

    page, groups = render(result, repos, args.state, args.since, dispatch_target(args.dispatch), nav, args.out, args.role,
                          people, os.path.basename(args.json or ""), sides)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(feed_json(groups, page_text(args.role, args.state, args.since)[0], args.since), f, ensure_ascii=False, separators=(",", ":"))
    with open(args.out, "w", encoding="utf-8") as f:
        if args.kudos:
            card, assets = kudos_html(args.kudos)
            page = page.replace("</aside>", card + "</aside>", 1)
            page = page.replace("</body></html>", assets + "</body></html>")
        f.write(page)
    total = sum(len(v) for v in result.values())
    how = {"reviewer": "reviewed by", "requested": "waiting for a review from"}.get(args.role, "from")
    print(f"{total} PRs {how} {len(people)} people -> {args.out}")


if __name__ == "__main__":
    main()
