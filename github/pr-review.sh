#!/usr/bin/env bash
# pr-review.sh
# Fetch a GitHub PR, merge it (no commit) onto the latest base branch, and write
# ONE markdown bundle for review:
#   PR metadata + description, the JIRA ticket(s) named in the PR title
#   (KAFKA-NNNN), CI check results for the PR head, full discussion (comments,
#   reviews, inline review threads with their resolved state), commit list, what
#   changed since the previous bundle of the same PR, stat, full diff, and full
#   contents of modified files.
#   Only the diff context quoted under each inline thread is shortened (see
#   HUNK_LINES); everything else is complete.
#
# A smaller version for pasting into a chat goes to the clipboard: everything
# above except the full file contents and, for a public repo, the diffs. Whoever
# reviews it can fetch the code by the SHAs in its header. The diffs are included
# when the repo is private or when GitHub did not say whether it is. Uses wl-copy
# (Wayland), xclip (X11) or pbcopy (macOS). Without one of them, or without a
# display, the script says so and carries on; the exit code does not change.
#
# Changes since the last bundle: the PR head recorded in the existing bundle in
# OUT_DIR is compared with the new head. Commits that only came in from the base
# branch (a merge of trunk, a rebase) are left out. Running the script again
# without new commits keeps the last comparison. Needs git 2.38 or newer.
#
# Usage:
#   pr-review.sh <pr-url> [base-branch]         # any GitHub repo, e.g.
#                                               #   pr-review.sh https://github.com/apache/kafka-site/pull/876
#   pr-review.sh <pr-number> [base-branch]      # apache/kafka (legacy form)
#
# base-branch defaults to the PR's own base branch (via `gh`), falling back to
# the repo's default branch (via `git ls-remote`).
#
# Env overrides:
#   REPO_DIR      local clone to operate on; default $HOME/project/<repo-name>,
#                 cloned automatically if missing
#   UPSTREAM      repo URL; derived from <pr-url>, default https://github.com/apache/kafka
#   OUT_DIR       default $HOME/pr-review
#   GITHUB_TOKEN  optional; falls back to `gh auth token`. Without a token the
#                 GitHub API allows 60 requests/hour, which is enough for a few PRs,
#                 but the resolved state of review threads is skipped (GraphQL
#                 needs a token).
#   HUNK_LINES    diff lines quoted under each inline thread; default 12, 0 = the
#                 whole hunk as GitHub returns it
#   GITHUB_API_URL  API root; default https://api.github.com
#   JIRA_URL      JIRA root; default https://issues.apache.org/jira (read without
#                 signing in)
#
# Side effects (same as the manual workflow): the working tree is hard-reset,
# untracked files are removed, <base-branch> is forced to match upstream, and
# the PR changes are left UNSTAGED in the working tree when the script exits.
# The clipboard is overwritten.
# On merge conflict the bundle is still written and the smaller version copied:
# both list the conflicted files and show the PR against its own merge base
# instead of the latest base branch. The merge is aborted, so the working tree is
# plain <base-branch> WITHOUT the PR, and the script exits 1 so that a chained
# test command does not run on it. If git refuses to start the merge at all, the
# script prints git's own error, writes no bundle, copies nothing and exits 1.

set -euo pipefail

ARG="${1:?usage: $(basename "$0") <pr-url|pr-number> [base-branch]}"
OUT_DIR="${OUT_DIR:-$HOME/pr-review}"

# ---- Resolve repo + PR number from the argument -----------------------------
if [[ "$ARG" =~ ^https?://github\.com/([^/]+)/([^/]+)/pull/([0-9]+) ]]; then
  UPSTREAM="https://github.com/${BASH_REMATCH[1]}/${BASH_REMATCH[2]}"
  PR_NUMBER="${BASH_REMATCH[3]}"
elif [[ "$ARG" =~ ^[0-9]+$ ]]; then
  UPSTREAM="${UPSTREAM:-https://github.com/apache/kafka}"
  PR_NUMBER="$ARG"
else
  echo "ERROR: expected a GitHub PR URL or a PR number, got: $ARG" >&2
  exit 2
fi

REPO_SLUG="$(printf '%s' "$UPSTREAM" | sed -E 's#^(https://github\.com/|git@github\.com:)##; s#\.git$##; s#/$##')"
REPO_NAME="${REPO_SLUG##*/}"
REPO_DIR="${REPO_DIR:-$HOME/project/$REPO_NAME}"
GITHUB_TOKEN="${GITHUB_TOKEN:-$(gh auth token 2>/dev/null || true)}"
export GITHUB_TOKEN

# ---- Resolve base branch: explicit arg > PR's base > repo default -----------
MAIN="${2:-${MAIN:-}}"
if [ -z "$MAIN" ] && command -v gh >/dev/null 2>&1; then
  MAIN="$(gh api "repos/$REPO_SLUG/pulls/$PR_NUMBER" --jq .base.ref 2>/dev/null || true)"
fi
if [ -z "$MAIN" ]; then
  MAIN="$(git ls-remote --symref "$UPSTREAM" HEAD 2>/dev/null \
          | sed -nE 's#^ref: refs/heads/([^[:space:]]+)[[:space:]]+HEAD$#\1#p')"
fi
if [ -z "$MAIN" ]; then
  echo "ERROR: could not determine base branch for $REPO_SLUG; pass it as the 2nd argument" >&2
  exit 1
fi

echo "==> Repo $REPO_SLUG, PR #$PR_NUMBER, base branch $MAIN"

if [ ! -d "$REPO_DIR/.git" ]; then
  echo "==> Cloning $UPSTREAM into $REPO_DIR"
  git clone -q "$UPSTREAM" "$REPO_DIR"
fi
cd "$REPO_DIR"

echo "==> Resetting working tree"
git reset -q --hard
git clean -fdq

echo "==> Syncing $MAIN with $UPSTREAM"
git fetch -q "$UPSTREAM" "$MAIN"
# -C creates the branch if the clone has never checked it out (e.g. a release branch).
git switch -q -C "$MAIN" FETCH_HEAD

echo "==> Fetching PR #$PR_NUMBER"
git branch -D "$PR_NUMBER" >/dev/null 2>&1 || true
git fetch -q "$UPSTREAM" "pull/$PR_NUMBER/head:$PR_NUMBER"

BASE_SHA="$(git rev-parse HEAD)"
PR_SHA="$(git rev-parse "$PR_NUMBER")"
MERGE_BASE="$(git merge-base HEAD "$PR_NUMBER")"
BEHIND="$(git rev-list --count "$PR_NUMBER..HEAD")"
COMMITS="$(git log --format='- %h %s (%an, %as)' "$MERGE_BASE..$PR_NUMBER")"

CONFLICTS=""   # conflicted files, one per line; empty means the merge was clean

echo "==> Merging PR #$PR_NUMBER into $MAIN (no commit)"
# The merge is never committed, but `git merge --no-ff` still checks the
# committer identity. Pass a placeholder so the script needs no git config on
# a fresh machine or account.
if ! MERGE_OUT="$(git -c user.name=pr-review -c user.email=pr-review@localhost \
                    merge -q --no-commit --no-ff "$PR_NUMBER" 2>&1)"; then
  CONFLICTS="$(git diff --name-only --diff-filter=U)"
  if [ -z "$CONFLICTS" ]; then
    # Nothing is unmerged: git refused to start the merge, so this is not a conflict.
    echo "ERROR: git could not merge PR #$PR_NUMBER into $MAIN @ $BASE_SHA:" >&2
    printf '%s\n' "$MERGE_OUT" | sed 's/^/  /' >&2
    exit 1
  fi
  git merge --abort
  echo "WARNING: PR #$PR_NUMBER conflicts with $MAIN @ $BASE_SHA in:" >&2
  printf '%s\n' "$CONFLICTS" | sed 's/^/  /' >&2
  echo "Merge aborted. The bundle will show the PR against its own merge base." >&2
fi

# The PR's changes: merged onto the latest base, or, on conflict, the PR head
# against its merge base.
pr_diff() {
  if [ -z "$CONFLICTS" ]; then
    git diff HEAD -M "$@"
  else
    git diff "$MERGE_BASE" "$PR_SHA" -M "$@"
  fi
}

# ---- PR description + discussion from the GitHub API (needs python3) -------
# $1: file that gets "public" or "private"; stays empty if GitHub did not say.
pr_discussion() {
  if ! command -v python3 >/dev/null 2>&1; then
    echo "## PR description"; echo
    echo "_(python3 not found; PR description and discussion skipped)_"; echo
    return
  fi
  python3 - "$REPO_SLUG" "$PR_NUMBER" "$1" <<'PY'
import json, os, re, sys, urllib.request

slug, num = sys.argv[1], sys.argv[2]
token = os.environ.get("GITHUB_TOKEN") or ""
API = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
JIRA = os.environ.get("JIRA_URL", "https://issues.apache.org/jira").rstrip("/")
HUNK_LINES = int(os.environ.get("HUNK_LINES", "12"))

def headers():
    h = {"Accept": "application/vnd.github+json", "User-Agent": "pr-review.sh"}
    if token:
        h["Authorization"] = "Bearer " + token
    return h

def get(path, paginate=False, key=None):
    """GET one object, or all pages of a list. `key` names the list inside a
    wrapped response (check-runs returns {"check_runs": [...]})."""
    url = API + path
    if paginate:
        url += ("&" if "?" in url else "?") + "per_page=100"
    out = []
    while url:
        req = urllib.request.Request(url, headers=headers())
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.load(r)
            link = r.headers.get("Link", "") or ""
        if not paginate:
            return data
        out.extend(data[key] if key else data)
        url = None
        for part in link.split(","):
            if 'rel="next"' in part:
                url = part[part.find("<") + 1:part.find(">")]
    return out

def text(body):
    body = (body or "").strip()
    return body if body else "_(no text)_"

def fence(body):
    """Quote text that is not markdown. JIRA markup uses "#" for numbered lists,
    which would turn into headings, so it goes in a code block that is longer
    than any run of backticks inside it."""
    body = text(body).replace("\r\n", "\n")
    ticks = "`" * max([4] + [len(m) + 1 for m in re.findall("`+", body)])
    return f"{ticks}text\n{body}\n{ticks}"

def jira_get(path):
    req = urllib.request.Request(JIRA + "/rest/api/2" + path, headers={
        "Accept": "application/json", "User-Agent": "pr-review.sh"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)

def jira_ticket(key):
    print(f"## JIRA {key}\n")
    print(f"{JIRA}/browse/{key}\n")
    try:
        issue = jira_get(f"/issue/{key}?fields=summary,issuetype,status,resolution,priority,"
                         "reporter,assignee,created,updated,versions,fixVersions,components,"
                         "labels,parent,issuelinks,description,comment")
        f = issue["fields"]
        page = f.get("comment") or {}
        comments = list(page.get("comments") or [])
        total = page.get("total") or len(comments)
        failed = None
        while len(comments) < total:
            try:
                more = jira_get(f"/issue/{key}/comment?startAt={len(comments)}&maxResults=100")["comments"]
            except Exception as e:
                failed = e
                break
            if not more:
                break
            comments.extend(more)
    except Exception as e:
        print(f"_(JIRA request failed: {e})_\n")
        return

    def name(v):
        return (v or {}).get("displayName") or (v or {}).get("name") or ""
    def names(v):
        return ", ".join(name(x) for x in v or [])
    links = []
    for l in f.get("issuelinks") or []:
        for side, verb in (("outwardIssue", "outward"), ("inwardIssue", "inward")):
            if l.get(side):
                other = l[side]
                links.append(f"{l['type'][verb]} {other['key']} ({(other.get('fields') or {}).get('summary', '')})")
    parent = f.get("parent")
    if issue.get("key") and issue["key"] != key:
        print(f"**Moved to:** {issue['key']}  ")
    for label, value in (
            ("Summary", f.get("summary")), ("Type", name(f.get("issuetype"))),
            ("Status", name(f.get("status"))), ("Resolution", name(f.get("resolution"))),
            ("Priority", name(f.get("priority"))),
            ("Reporter", name(f.get("reporter"))), ("Assignee", name(f.get("assignee"))),
            ("Created", f.get("created")), ("Updated", f.get("updated")),
            ("Affects versions", names(f.get("versions"))),
            ("Fix versions", names(f.get("fixVersions"))),
            ("Components", names(f.get("components"))),
            ("Labels", ", ".join(f.get("labels") or [])),
            ("Parent", f"{parent['key']} ({(parent.get('fields') or {}).get('summary', '')})" if parent else ""),
            ("Links", "; ".join(links))):
        if value:
            print(f"**{label}:** {value}  ")
    print("\n### JIRA description\n")
    print(fence(f.get("description")) + "\n")
    print(f"### JIRA comments ({total})\n")
    if not comments:
        print("_(no comments yet)_\n")
    for c in comments:
        print(f"**{name(c.get('author')) or 'unknown'}** ({c.get('created')}):\n")
        print(fence(c.get("body")) + "\n")
    if len(comments) < total:
        print(f"_({total - len(comments)} more comments could not be read{f': {failed}' if failed else ''})_\n")

def thread_states():
    """Root review-comment id -> True if the thread is resolved. The REST API
    does not expose this, so ask GraphQL, which requires a token."""
    if not token:
        return None, "no GitHub token"
    owner, name = slug.split("/", 1)
    query = """query($o:String!,$n:String!,$p:Int!,$c:String){
      repository(owner:$o,name:$n){pullRequest(number:$p){
        reviewThreads(first:100,after:$c){
          pageInfo{hasNextPage endCursor}
          nodes{isResolved comments(first:1){nodes{databaseId}}}}}}}"""
    states, cursor = {}, None
    try:
        while True:
            body = json.dumps({"query": query, "variables":
                               {"o": owner, "n": name, "p": int(num), "c": cursor}}).encode()
            req = urllib.request.Request(API + "/graphql", data=body, headers=headers())
            with urllib.request.urlopen(req, timeout=30) as r:
                data = json.load(r)
            if data.get("errors"):
                return None, data["errors"][0].get("message", "GraphQL error")
            page = data["data"]["repository"]["pullRequest"]["reviewThreads"]
            for node in page["nodes"]:
                first = node["comments"]["nodes"]
                if first:
                    states[first[0]["databaseId"]] = node["isResolved"]
            if not page["pageInfo"]["hasNextPage"]:
                return states, None
            cursor = page["pageInfo"]["endCursor"]
    except Exception as e:
        return None, str(e)

def ci_checks(sha):
    """Check runs for the PR head: counts, then details of everything that is
    not a plain pass, with failure annotations (these carry the failed tests)."""
    print(f"## CI checks (PR head `{sha[:10]}`)\n")
    try:
        runs = get(f"/repos/{slug}/commits/{sha}/check-runs", True, "check_runs")
    except Exception as e:
        print(f"_(check runs request failed: {e})_\n")
        return
    if not runs:
        print("_(no check runs reported for this commit)_\n")
        return
    def outcome(r):
        return r.get("conclusion") or r.get("status") or "unknown"
    counts = {}
    for r in runs:
        counts[outcome(r)] = counts.get(outcome(r), 0) + 1
    print(", ".join(f"{n} {k}" for k, n in sorted(counts.items())) + "\n")
    quiet = ("success", "skipped", "neutral")
    passed = sorted(r["name"] for r in runs if outcome(r) == "success")
    if passed:
        print("Passed: " + ", ".join(passed) + "\n")
    for r in sorted(runs, key=lambda r: r["name"]):
        if outcome(r) in quiet:
            continue
        print(f"### {r['name']}: {outcome(r)}\n")
        if r.get("html_url"):
            print(r["html_url"] + "\n")
        out = r.get("output") or {}
        if (out.get("title") or "").strip():
            print(f"**{out['title'].strip()}**\n")
        if (out.get("summary") or "").strip():
            print(out["summary"].strip() + "\n")
        if outcome(r) != "failure" or not out.get("annotations_count"):
            continue
        try:
            notes = get(f"/repos/{slug}/check-runs/{r['id']}/annotations", True)
        except Exception as e:
            print(f"_(annotations request failed: {e})_\n")
            continue
        for a in notes:
            if a.get("annotation_level") != "failure":
                continue
            where = a.get("path") or ""
            if where and a.get("start_line"):
                where += f":{a['start_line']}"
            head = " ".join(x for x in (a.get("title") or "", f"`{where}`" if where else "") if x)
            print(f"- {head}".rstrip())
            for line in (a.get("message") or "").strip().splitlines():
                print(f"  {line}")
        print()

print("## PR description\n")
try:
    pr = get(f"/repos/{slug}/pulls/{num}")
    private = ((pr.get("base") or {}).get("repo") or {}).get("private")
    if isinstance(private, bool):
        with open(sys.argv[3], "w") as out:
            out.write("private" if private else "public")
    comments = get(f"/repos/{slug}/issues/{num}/comments", True)
    reviews = get(f"/repos/{slug}/pulls/{num}/reviews", True)
    rcomments = get(f"/repos/{slug}/pulls/{num}/comments", True)
except Exception as e:
    print(f"_(GitHub API request failed: {e})_\n")
    sys.exit(0)

print(f"**Title:** {pr['title']}  ")
print(f"**Author:** {pr['user']['login']}  ")
print(f"**URL:** {pr['html_url']}  ")
print(f"**Base:** {pr['base']['ref']}  ")
state = pr["state"] + (" (draft)" if pr.get("draft") else "")
print(f"**State:** {state}  ")
print(f"**Created:** {pr['created_at']}  ")
labels = ", ".join(l["name"] for l in pr.get("labels", []))
if labels:
    print(f"**Labels:** {labels}  ")
print()
print(text(pr.get("body")))
print()

# dict.fromkeys drops repeats and keeps the order of the title.
for key in dict.fromkeys(k.upper() for k in re.findall(r"\bKAFKA-[0-9]+\b", pr["title"], re.I)):
    try:
        jira_ticket(key)
    except Exception as e:  # an unexpected reply must not cost the rest
        print(f"\n_(could not read the JIRA reply: {e!r})_\n")

ci_checks(pr["head"]["sha"])

# Build one chronological timeline: conversation comments, review verdicts,
# and inline review threads (root comment + replies).
events = []
for c in comments:
    events.append((c["created_at"], "comment", c))
for r in reviews:
    st = r.get("state", "")
    if st == "PENDING":
        continue
    if st == "COMMENTED" and not (r.get("body") or "").strip():
        continue  # empty container for inline comments
    events.append((r.get("submitted_at") or "", "review", r))
threads, roots = {}, []
for rc in sorted(rcomments, key=lambda x: x["created_at"]):
    parent = rc.get("in_reply_to_id")
    if parent and parent in threads:
        threads[parent].append(rc)
    else:
        threads[rc["id"]] = [rc]
        roots.append(rc)
for rc in roots:
    events.append((rc["created_at"], "thread", threads[rc["id"]]))
events.sort(key=lambda e: e[0])

resolved, why = (thread_states() if roots else ({}, None))
print(f"## Discussion ({len(events)} items, chronological)\n")
if not events:
    print("_(no comments yet)_\n")
if resolved is None:
    print(f"_(resolved state of inline threads unavailable: {why})_\n")
elif roots:
    still_open = sum(1 for rc in roots if resolved.get(rc["id"]) is False)
    unknown = sum(1 for rc in roots if rc["id"] not in resolved)
    note = f", {unknown} with unknown state" if unknown else ""
    print(f"Inline threads: {len(roots)} total, {still_open} unresolved{note}.\n")
for ts, kind, obj in events:
    if kind == "comment":
        print(f"### {obj['user']['login']} commented ({ts})\n")
        print(text(obj["body"]))
        print()
    elif kind == "review":
        verdict = obj["state"].replace("_", " ").lower()
        print(f"### {obj['user']['login']} review: {verdict} ({ts})\n")
        print(text(obj.get("body")))
        print()
    else:
        root = obj[0]
        line = root.get("line") or root.get("original_line")
        outdated = " (outdated)" if root.get("line") is None else ""
        state = ""
        if resolved is not None:
            state = {True: " [resolved]", False: " [unresolved]"}.get(resolved.get(root["id"]), " [state unknown]")
        print(f"### Inline thread: `{root['path']}` line {line}{outdated}{state} ({ts})\n")
        hunk = (root.get("diff_hunk") or "").rstrip("\n").split("\n")
        if hunk != [""]:
            shown = hunk[-HUNK_LINES:] if 0 < HUNK_LINES < len(hunk) else hunk
            if len(shown) < len(hunk):
                print(f"_(last {len(shown)} of {len(hunk)} hunk lines; the comment is on the final line)_\n")
            print("````diff")
            print("\n".join(shown))
            print("````")
            print()
        for c in obj:
            print(f"**{c['user']['login']}** ({c['created_at']}):\n")
            print(text(c["body"]))
            print()
PY
}

# ---- Write bundle ----------------------------------------------------------
mkdir -p "$OUT_DIR"
BUNDLE="$OUT_DIR/$REPO_NAME-pr-$PR_NUMBER.md"
# Written next to the bundle and moved over it at the end, so an interrupted run
# does not lose the PR head recorded in the old one.
BUNDLE_TMP="$BUNDLE.tmp"
TMP_DIR="$(mktemp -d)"
FILE_TMP="$TMP_DIR/file"
trap 'rm -rf "$BUNDLE_TMP" "$TMP_DIR"' EXIT

# PREV_SHA is the head to compare with: the head of the last bundle or, when that
# is still the current head, the one the last bundle was compared with. Only the
# header is read, since the rest of a bundle can contain anything.
PREV_SHA="" PREV_TIME="" SAME_HEAD_TIME=""
if [ -f "$BUNDLE" ]; then
  OLD_HEADER="$(sed -n '1,12p' "$BUNDLE")"
  header() { printf '%s\n' "$OLD_HEADER" | sed -nE "s/^- $1\$/\\1/p" | sed -n 1p; }
  # Two repos can share a name (a fork), and so a file name.
  if [[ "$OLD_HEADER" == "# PR #$PR_NUMBER review bundle ($REPO_SLUG)"$'\n'* ]]; then
    PREV_SHA="$(header 'PR head: `([0-9a-f]{40})`')"
    PREV_TIME="$(header 'Generated: ([0-9TZ:-]+)')"
    if [ "$PREV_SHA" = "$PR_SHA" ]; then
      SAME_HEAD_TIME="$PREV_TIME"
      PREV_SHA="$(header 'Compared with: `([0-9a-f]{40})` .*')"
      PREV_TIME="$(header 'Compared with: `[0-9a-f]{40}` \(bundle of ([0-9TZ:-]+)\)')"
    fi
  fi
fi

# What the author changed between PREV_SHA and the current head. The old head is
# first merged with the new head's merge base, so commits that only came in from
# the base branch are on both sides and drop out of the diff.
# $1: "yes" to include the diff, "no" for the commit list only.
changes_since_last() {
  [ -n "$PREV_SHA$SAME_HEAD_TIME" ] || return 0
  echo "## Changes since the last bundle"
  echo
  if [ -n "$SAME_HEAD_TIME" ]; then
    echo "The PR head has not moved since the last bundle ($SAME_HEAD_TIME)."
    [ -n "$PREV_SHA" ] && echo "Below is the last change before that."
    echo
    [ -n "$PREV_SHA" ] || return 0
  fi
  echo "Old head \`$PREV_SHA\` (bundle of $PREV_TIME), new head \`$PR_SHA\`."
  echo
  # After a force push the old head may only exist on GitHub.
  if ! git cat-file -e "$PREV_SHA^{commit}" 2>/dev/null \
     && ! git fetch -q "$UPSTREAM" "$PREV_SHA" >/dev/null 2>&1; then
    echo "_(the old head is no longer available, so there is nothing to compare with)_"
    echo
    return 0
  fi
  if ! git merge-base --is-ancestor "$PREV_SHA" "$PR_SHA"; then
    echo "The branch was force-pushed or rebased, so commits below can be old ones with a new hash."
    echo
  fi
  local new_commits merged tree old_conflicts
  new_commits="$(git log --format='- %h %s (%an, %as)' "$PR_SHA" --not "$PREV_SHA" "$BASE_SHA")"
  echo "New commits:"
  echo
  echo "${new_commits:-_(none)_}"
  echo
  # Exit 1 means conflicts; the tree is still written, with conflict markers.
  merged="$(git merge-tree --write-tree --name-only --no-messages "$MERGE_BASE" "$PREV_SHA" 2>/dev/null)" \
    || [ $? -eq 1 ] || merged=""
  tree="$(printf '%s\n' "$merged" | sed -n 1p)"
  if [ -z "$tree" ]; then
    echo "_(could not compute the difference; it needs git 2.38 or newer)_"
    echo
    return 0
  fi
  old_conflicts="$(printf '%s\n' "$merged" | sed 1d)"
  if git diff --quiet "$tree" "$PR_SHA"; then
    echo "No change to the PR itself, only a merge or rebase of \`$MAIN\`."
    echo
    return 0
  fi
  [ "$1" = yes ] || return 0
  echo "Changes that only came from \`$MAIN\` are left out."
  if [ -n "$old_conflicts" ]; then
    echo "The old head conflicts with \`$MAIN\` in these files, so their old side below has conflict markers and the diff includes how the author resolved them:"
    echo
    printf '%s\n' "$old_conflicts" | sed 's/.*/- `&`/'
  fi
  echo
  echo '```'
  git diff "$tree" "$PR_SHA" -M --stat=10000
  echo '```'
  echo
  echo '````diff'
  git diff "$tree" "$PR_SHA" -M
  echo '````'
  echo
}

lang_of() {
  case "${1##*.}" in
    java) echo java ;;
    scala) echo scala ;;
    py) echo python ;;
    kt|kts) echo kotlin ;;
    gradle|groovy) echo groovy ;;
    sh|bash) echo bash ;;
    go) echo go ;;
    rs) echo rust ;;
    js|mjs) echo javascript ;;
    ts|tsx) echo typescript ;;
    css|scss) echo css ;;
    md) echo markdown ;;
    json) echo json ;;
    yml|yaml) echo yaml ;;
    xml) echo xml ;;
    html|htm) echo html ;;
    properties|conf|cfg) echo properties ;;
    *) echo text ;;
  esac
}

# $1: "bundle" for the file in OUT_DIR, "clipboard" for the smaller version.
write_header() {
  if [ "$1" = bundle ]; then
    echo "# PR #$PR_NUMBER review bundle ($REPO_SLUG)"
  else
    echo "# PR #$PR_NUMBER review summary ($REPO_SLUG)"
  fi
  echo
  echo "- Generated: $GENERATED"
  echo "- Base branch: \`$MAIN\` @ \`$BASE_SHA\`"
  echo "- PR head: \`$PR_SHA\`"
  echo "- Merge base: \`$MERGE_BASE\` (PR is $BEHIND commit(s) behind \`$MAIN\`)"
  if [ -n "$PREV_SHA" ]; then
    echo "- Compared with: \`$PREV_SHA\` (bundle of $PREV_TIME)"
  fi
  if [ -z "$CONFLICTS" ]; then
    echo "- Merge status: clean"
  else
    echo "- Merge status: CONFLICT with the latest \`$MAIN\`"
  fi
  local shown="diff and file contents below are"
  if [ "$1" = clipboard ]; then
    shown="diff below is"
    if [ "$CLIP_DIFF" = yes ]; then
      echo "- Diff: included ($([ "$VISIBILITY" = private ] && echo "private repo" || echo "GitHub did not say whether the repo is public")). Full file contents are not."
    else
      echo "- Diff: NOT included (public repo). Get the same code with \`git fetch https://github.com/$REPO_SLUG $BASE_SHA $PR_SHA\`; \`pull/$PR_NUMBER/head\` is the PR's current head, which may be newer."
    fi
  fi
  echo
  if [ "$1" = clipboard ] && [ "$CLIP_DIFF" = no ]; then
    if [ -n "$CONFLICTS" ]; then
      echo "The PR does not merge onto the latest \`$MAIN\`. Conflicted files:"
    else
      return 0
    fi
  elif [ -z "$CONFLICTS" ]; then
    echo "The $shown the PR merged onto the latest \`$MAIN\`, not the PR's own base commit."
  else
    echo "The $shown the PR at its own head against its merge base, because it does not merge onto the latest \`$MAIN\`. Conflicted files:"
  fi
  if [ -n "$CONFLICTS" ]; then
    echo
    printf '%s\n' "$CONFLICTS" | sed 's/.*/- `&`/'
  fi
  echo
}

# The part that the bundle and the clipboard version share, after the header.
# $1: "yes" to include the diffs.
write_body() {
  cat "$TMP_DIR/discussion"
  echo "## Commits in PR"
  echo
  echo "${COMMITS:-_(none)_}"
  echo
  changes_since_last "$1"
  echo "## Changed files"
  echo
  echo '```'
  # Wide enough that git never abbreviates long paths with "...".
  pr_diff --stat=10000
  echo '```'
  echo
  [ "$1" = yes ] || return 0
  echo "## Diff"
  echo
  echo '````diff'
  pr_diff
  echo '````'
  echo
}

# Copy file $1 to the clipboard. Sets CLIP_ERROR and returns 1 if that failed.
copy_to_clipboard() {
  local tool rc cmd limit=()
  CLIP_ERROR=""
  # wl-copy can wait forever for a compositor that does not answer.
  if command -v timeout >/dev/null 2>&1; then limit=(timeout 10); fi
  for tool in wl-copy xclip pbcopy; do
    case "$tool" in
      # Without a type wl-copy guesses one, and markdown can be taken for a diff or HTML.
      wl-copy) [ -n "${WAYLAND_DISPLAY:-}" ] || continue; cmd=(wl-copy --type text/plain) ;;
      xclip)   [ -n "${DISPLAY:-}" ] || continue; cmd=(xclip -selection clipboard -in) ;;
      pbcopy)  cmd=(env LC_CTYPE=UTF-8 pbcopy) ;;
    esac
    command -v "$tool" >/dev/null 2>&1 || continue
    # wl-copy and xclip leave a process behind that serves the clipboard. It must
    # not hold our stdout or stderr, or `pr-review.sh ... | tee log` never ends.
    rc=0
    ${limit[@]+"${limit[@]}"} "${cmd[@]}" < "$1" > /dev/null 2> "$TMP_DIR/clip-error" || rc=$?
    [ "$rc" -ne 0 ] || return 0
    if [ "$rc" -eq 124 ]; then
      CLIP_ERROR="$tool did not answer within 10 seconds"
    else
      CLIP_ERROR="$tool failed: $(sed -n 1p "$TMP_DIR/clip-error")"
    fi
  done
  if [ -n "$CLIP_ERROR" ]; then
    :
  elif [ -n "${WAYLAND_DISPLAY:-}" ]; then
    CLIP_ERROR="wl-copy not found; on Fedora: sudo dnf install wl-clipboard"
  elif [ -n "${DISPLAY:-}" ]; then
    CLIP_ERROR="xclip not found; on Fedora: sudo dnf install xclip"
  else
    CLIP_ERROR="no graphical session"
  fi
  return 1
}

echo "==> Writing $BUNDLE"
GENERATED="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
: > "$TMP_DIR/visibility"
pr_discussion "$TMP_DIR/visibility" > "$TMP_DIR/discussion"
VISIBILITY="$(cat "$TMP_DIR/visibility")"
CLIP_DIFF=yes
if [ "$VISIBILITY" = public ]; then CLIP_DIFF=no; fi

{
  write_header bundle
  write_body yes
  echo "## Full contents of modified files ($([ -z "$CONFLICTS" ] && echo post-merge || echo "at the PR head"))"
  echo
  echo "_Added files are omitted here since the diff already contains them in full. Deleted and binary files are omitted. All other files are included in full._"
  echo
  pr_diff --name-status | while IFS=$'\t' read -r st p1 p2; do
    code="${st:0:1}"
    path="${p2:-$p1}"
    case "$code" in M|R|C) ;; *) continue ;; esac
    src="$path"
    if [ -n "$CONFLICTS" ]; then
      # The working tree does not have the PR.
      git cat-file blob "$PR_SHA:$path" > "$FILE_TMP" 2>/dev/null || continue
      src="$FILE_TMP"
    fi
    [ -f "$src" ] || continue
    grep -qI '' "$src" || continue   # skip binary
    total="$(wc -l < "$src" | tr -d ' ')"
    echo "### $path ($total lines)"
    echo
    echo "\`\`\`\`$(lang_of "$path")"
    cat "$src"
    # Close the fence on its own line even if the file has no trailing newline.
    [ -z "$(tail -c 1 "$src")" ] || echo
    echo '````'
    echo
  done
} > "$BUNDLE_TMP"
mv "$BUNDLE_TMP" "$BUNDLE"

CLIP_TMP="$TMP_DIR/clipboard.md"
{ write_header clipboard; write_body "$CLIP_DIFF"; } > "$CLIP_TMP"
if copy_to_clipboard "$CLIP_TMP"; then
  CLIP_RESULT="copied, $(( ($(wc -c < "$CLIP_TMP") + 1023) / 1024 ))K, $([ "$CLIP_DIFF" = yes ] && echo "with the diff" || echo "without the diff (public repo)")"
else
  CLIP_RESULT="NOT copied ($CLIP_ERROR)"
fi

# ---- Leave the repo in the same state as the manual workflow ---------------
git reset -q >/dev/null 2>&1 || true
git branch -D "$PR_NUMBER" >/dev/null

echo
echo "==> Done"
echo "    bundle : $BUNDLE ($(du -h "$BUNDLE" | cut -f1))"
if [ -n "$CONFLICTS" ]; then
  echo "    working tree: plain $MAIN, WITHOUT the PR (it conflicts; ask the author to rebase)"
  echo "    clipboard: $CLIP_RESULT"
  exit 1
fi
echo "    working tree: PR changes left unstaged on $MAIN"
echo "    clipboard: $CLIP_RESULT"
