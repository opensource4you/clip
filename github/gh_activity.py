#!/usr/bin/env python3
"""
下載指定 GitHub 帳號在指定 repo 的活動紀錄，並替他開的 PR 算一個「重要性」分數。

預設只在終端機印出統計摘要（--dump 會另外替每個人寫一個 markdown 檔）。API 回應會連同 ETag 存在 ~/.cache/gh_activity/，重跑時沒變的回 304，不扣額度。
另外每個 PR 抓到的原始資料也會存一份（~/.cache/gh_activity/pr/），搜尋結果裡的 updated_at 沒變的 PR
整包重用、一個請求都不發，所以重跑只會重抓這段時間有動過的 PR。
commit 清單按月存，結束超過 90 天的月份直接用快取，之後重跑只問最近幾個月。
stderr 會印每個階段的秒數、請求數、304 命中數和等待額度的時間，方便看時間花在哪。

用法：
  gh auth login                                                            # 做過一次就好，之後都用 gh 的登入身分，不用自己管 token
                                                                           # （有設環境變數 GITHUB_TOKEN 的話優先用它）
  python gh_activity.py --repo apache/kafka --user chia7712              # 單人單 repo，預設看過去 60 天
  python gh_activity.py --config people.json [--detail]                  # 多人多 repo，預設只印總表
  python gh_activity.py --config https://gist.githubusercontent.com/.../raw/people.json
  python gh_activity.py --config people.json --since 2026-01-01 --until 2026-09-17
  python gh_activity.py --config people.json --dump out/                  # 另外替每個人寫一個 out/<帳號>.md：
                                                                           # 評分明細 + 區間內所有留言全文（含行內留言的 diff 片段）
                                                                           # + 本人開的 PR 的描述全文
  python gh_activity.py --config people.json --cache-pull --cache-push    # 跑之前先從 GitHub 拉快取、跑完再推回去（見下方「快取的遠端備份」）
  python gh_activity.py --cache-pull                                       # 只拉快取，不跑評比（--cache-push 同理）
  python gh_activity.py --backfill                                         # 替快取裡舊的 PR 補作者、標題、大小（跑一次就好）
  python gh_activity.py --config people.json --sources-only               # 只抓提案、mailing list 這些，不重跑評比

--config 模式還會收 PR 以外的公開貢獻存進快取：提案、mailing list、出題、發版。
抓不到就跳過，抓到哪裡記在 coverage.json。只給人看，不影響分數。細節見 community_sources.py。

快取的遠端備份：整個快取目錄打包成一個 tar.zst，放在 opensource4you/clip 的 Release（tag 是 cache）底下當附件，
不進 git 歷史。要換 repo 用 --cache-repo 或環境變數 GH_ACTIVITY_CACHE_REPO。
需要裝 GitHub CLI（gh）和 zstd；拉不需要權限，推的話 gh 用的身分對那個 repo 要有寫入權限。
  - --cache-pull：開跑前下載並解開。本機已有而且比較新的檔案不會被蓋掉，所以和本機快取是合併，不是取代。
    Release 上只有舊格式（tar.gz）時會改抓舊的，所以換格式之前推上去的備份還能用。
  - --cache-push：全部 repo 抓完之後打包上傳，覆蓋舊的附件。Release 不存在會自動建立（repo 至少要有一個 commit）。
  - 兩個一起給就是「拉 → 跑 → 推」，換機器或多人輪流跑都接得上。
  - 附件是公開的，所以只打包「確定公開」的檔案：每個檔案都要認得出來自哪個 repo，而且當下跟 GitHub 問過那個 repo 是 public。
    非公開 repo 的留在本機不上傳，真的分不出來源的舊檔案也是；還沒送出的 review（PENDING，只有自己看得到）也會拿掉。
    打包完會把整個壓縮檔重讀一遍再檢查一次，有一個不對就整個不上傳。非公開的 repo 照樣可以在本機評分。

people.json 格式（每個人都查全部 repo）：
  {
    "since": "2026-08-03",            # 可省略
    "until": "2026-09-17",            # 可省略
    "users": ["jason810496", "chia7712", {"user": "mjsax", "jira": "mjsax"}],   # JIRA 帳號和 GitHub 不同時才要填 jira
    "repos": ["apache/airflow", "apache/kafka"],
    "jira": {"apache/kafka": "KAFKA"},  # 可省略：哪些 repo 的題目在 JIRA、project key 是什麼。沒填就從 commit 訊息自動判斷
    "jira_url": "https://issues.apache.org/jira",  # 可省略，預設 ASF JIRA
    "lists": ["users@kafka.apache.org"]            # 可省略：dev@ 以外還要看的 mailing list，只收公開的 user@、users@
  }
  舊格式（每個人各自列 repo）也接受：{"people": [{"user": "...", "repos": [...]}]}

出題分：本人開的 issue（GitHub issue 或 JIRA 單子）在區間內被「別人」的 PR 關掉且 merge，算一個「出題被接走」。
只算這種，不算開了幾個 issue：開 issue 零成本，但被別人接走做完是真的出題給社群。
  - GitHub issue：用 PR 的 closingIssuesReferences（PR 描述裡的 Closes #N 或手動 link），開題人是 issue 的 author。
  - JIRA：從 PR 標題的 KAFKA-12345 這類 key 反查 JIRA 的 reporter。reporter 的 JIRA 帳號和 GitHub login
    完全相同（不分大小寫）才對得上，對不上的 reporter 會在 stderr 列出來，需要的話在 users 裡填 jira 欄位對應。
  - 接走的人是非 committer 再加分；描述字數預設不設門檻（ISSUE_WEIGHTS["min_desc"] = 0，要擋空殼題目再調）；
    同一個 PR 本人已經拿到 mentored（帶非 committer）就不重複給出題分。

搜尋是一個 repo 一次搜一批人（重複的 author: 是「或」），每個 PR 的留言只抓一次再拆給有參與的人，
所以人數多的時候比一個人一個 repo 分開跑省很多搜尋額度。
搜尋走 GraphQL：REST 的搜尋每分鐘只有 30 次，GraphQL 走每小時 5000 點的額度（一頁約 1 點），
而且一個請求可以用 alias 塞 SEARCHES_PER_REQUEST 個搜尋。其他資料（留言、reviews、files）仍走 REST，有 ETag 快取。

總分 = review 分 + 出題分 + 重要 PR 分 + 一般 PR 分，目標排序是
  review ≈ 重要貢獻 > 一般貢獻；出題被接走一個約等於半個實質 review
一個 PR 先算「重要性」分數（有沒有 production code、討論多深、改動多大），達 IMPORTANT_PR_MIN 的全額計入，
未達的打折；沒 merge 的 PR 先算 1/4，被關掉的不計。
本人開的 PR 算在哪個區間：已 merge 的看 merge 日期，還沒 merge 的看開 PR 的日期（見 own_pr_date）。
Review 分只把「實質意見」當成有在認真 review 的證據：非 nit 的行內留言，或 40 字以上的結論。短留言和只挑格式的
nit（nit: 開頭、行尾空白、換行、typo、縮排，見 is_nit）深度分打折，而且不觸發 request changes、首評、帶非 committer 的加分。
整個 PR 都沒有實質意見的 approve（純蓋章）只拿 approve_only 的一點分，不拿 approved_merged。
事後審查：本人在這個 PR 上的第一則留言晚於 merge 時間（merge 之後才回頭看）。分數照算（只有 mentored 不給，
因為 PR 不是本人帶到 merge 的），但標成 post_merge、
在明細裡另外列一段、總表另外一欄，不和 merge 前就參與的 review 混在一起看深度比例：事後留言天生不會是首評、
不會讓 PR 再更新、也不是本人 approve，混在一起會讓常回頭看已 merge PR 的人看起來 review 很淺。

多 repo 的合併規則：總分各 repo 相加；品質分把該人所有 repo 的 PR 放在一起取前 N。
"""
import argparse, glob, hashlib, http.client, io, json, math, os, re, shutil, subprocess, sys, tarfile, tempfile, threading, time, unicodedata, urllib.parse, urllib.request, urllib.error
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone

import community_sources as sources

API = "https://api.github.com"
GRAPHQL = "https://api.github.com/graphql"
TOKEN = os.environ.get("GITHUB_TOKEN")      # 沒設就在開跑時跟 gh 要，見 gh_token
SEARCHES_PER_REQUEST = 5    # 一個 GraphQL 請求裡用 alias 塞幾個搜尋（每個搜尋一頁 100 筆約 1 點）。
                            # GitHub 是逐個處理，塞越多單一請求越慢，所以塞少一點、多個請求同時送
SEARCH_WORKERS = 10         # 同時送幾個 GraphQL 搜尋請求。一百多人 × 3 種關係約幾十個搜尋、十個左右的請求，10 個 worker 大致一輪跑完

# ---- 權重，自行調整 ----------------------------------------------------------
WEIGHTS = {
    "has_prod_code": 1,        # 有動到 production code
    "no_prod_code": 0.5,       # 只動 test / docs / ci / config，給少少的分
    # 討論深度用連續值，讓大 PR 有機會拿高分（reviewer 人數不算分，那只反映 repo 的 review 慣例）：
    "discussion_log": True,    # + log2(1 + 別人在這個 PR 上的留言數)：5 則 ≈ 2.6、20 則 ≈ 4.4、80 則 ≈ 6.3
    # 改動規模（只算有 production code 的 PR）：+ 0.5 × log2(1 + 增刪行數 / 50)，最多 +3
    # 50 行 ≈ 0.5、300 行 ≈ 1.4、1000 行 ≈ 2.2
    "size_log_scale": 0.5,
    "size_unit": 50,
    "size_cap": 3.0,
    "trivial_title": -2,       # 標題以 MINOR / HOTFIX / typo 開頭
    "merged_under_2h": -1,
}
# ---- 總分怎麼組成 -----------------------------------------------------------
# 總分 = review 分 + 出題分 + 重要 PR 分 + 一般 PR 分
# 目標排序：review ≈ 重要貢獻 > 一般貢獻。大致的單位分數：
#   實質 review（幾則行內意見、approve 且 merge）≈ 4～6，深度 review（行內 ≥ DEEP_REVIEW_INLINE）≈ 8～10，
#   帶非 committer 再 +8；只按 approve 的 review（沒留實質意見，含只寫 LGTM）= REVIEW_WEIGHTS["approve_only"] ≈ 0.3
#   重要 PR（prod code、有討論、有規模）≈ 4～8；一般 PR 乘 0.5 ≈ 0.5～1.5
#   也就是：帶一個非 committer 的 PR 到 merge ≈ 兩個重要 PR；深度 review ≈ 重要 PR；純 approve 有分但很少，
#   蓋 10 個章 ≈ 一個有實質意見的 review
IMPORTANT_PR_MIN = 4.0     # PR 重要性分數達此值算「重要貢獻」。約等於 prod code 且（3 則討論 + 300 行，或 5 則討論 + 50 行）
PR_BUCKET_FACTOR = {"important": 1.0, "general": 0.5}
PR_STATE_FACTOR = {
    "merged": 1.0,
    "open": 0.25,     # 還沒 merge 的先算 1/4，merge 後補齊（不鼓勵灌 PR）
    "closed": 0.0,    # 關掉沒 merge 的不計分
}
WORKERS = 8         # 同時下載的 thread 數。每個 thread 一條持久連線；超過 10 可能觸發 secondary rate limit
DEFAULT_DAYS = 60   # 未指定 --since/--until 時，看過去幾天
QUALITY_TOP_N_PR = 5       # 自己開的 PR 品質分：取分數最高的幾個平均
QUALITY_TOP_N_REVIEW = 5   # Review 品質分：同上。取 5 個而不是 10 個，讓最好的幾個 review 能拉開差距
DEEP_REVIEW_INLINE = 10    # 行內留言達這個數量算「深度 review」，總表單獨列出個數，並額外加 REVIEW_WEIGHTS["deep_review"]
# Review 品質 = 深度（前 N 名平均）＋ 廣度。廣度用對數，只區分量級，不線性放大（量已在數量分算過）
REVIEW_BREADTH = {
    "substantive_log": 1.0,   # + log2(1 + 實質 review 數)：有非 nit 的行內意見或 40 字以上結論的 review（見 is_nit）
    "mentored_log": 1.5,      # + 1.5 × log2(1 + 帶非 committer 數)
}
# 樣本不足 N 個時，缺的名額用基準值補（拉向一般水準，不當 0 也不當高估）。
# 多人模式的基準值是全體受評者的中位數；單人模式用這裡的固定值。
BASELINE_PR_DEFAULT = 1.0      # 一個普通的 production code PR
BASELINE_REVIEW_DEFAULT = 1.0  # 約一個有實質意見且 approve、merge 的最低分 review（= REVIEW_WEIGHTS["approved_merged"]）

# ---- Review 活動的權重（只算別人開的 PR）------------------------------------
REVIEW_WEIGHTS = {
    "review_comment": 1.0,      # 程式碼行內留言，每則
    "issue_comment": 0.5,       # PR 下方一般留言，每則
    "review_body": 1.0,         # 有文字內容的 review 結論，每則
    "approved_merged": 1.0,     # 給了 approve 且 PR 後來有 merge，而且在這個 PR 上有留實質意見（每個 PR 一次）。原 2.0
    "approve_only": 0.3,        # 純蓋章：approve 且 merge，但整個 PR 沒有任何實質意見（沒文字、只寫 LGTM、或只有 nit）。
                                # 取代 approved_merged，不疊加。給一點分是因為 approve 也要讀 code、也要擔責任，
                                # 但壓到 approved_merged 的 1/3 以下，讓蓋章衝不出量
    "changes_requested": 2.0,   # 給過 request changes，且在這個 PR 上至少有一則實質意見（每個 PR 一次）。只為 nit 按 request changes 不加分
    "short_factor": 0.25,       # 短留言（少於 SHORT_LEN 字，LGTM、+1 之類）和只挑格式的 nit（見 is_nit）打折
    # 留言累加後取對數再乘 comment_log_scale：1.5 × log2(1 + 累加值)。
    # 1 則 = 1.5、5 則 ≈ 3.9、10 則 ≈ 5.2、30 則 ≈ 7.4。避免無上限膨脹，但深的 review 仍要拉得開
    "comment_log": True,
    "comment_log_scale": 1.5,
    "first_reviewer": 1.0,      # 這個 PR 上第一個留下實質意見的人（非 nit 的行內意見或 40 字以上結論；純 approve、只有 nit、沒文字的 request changes 都不算）
    "acted_on": 1.0,            # 留下實質意見後 PR 有再 push 新 commit（可能是 review 起了作用，訊號不確定所以分數低，每個 PR 一次）
    "mentored": 8.0,            # 帶非 committer：作者不是 committer、本人留 MENTOR_MIN_INLINE 則以上非 nit 的行內意見、PR 最後 merge，
                                # 而且不是事後審查（merge 之後才第一次留言的不算帶到 merge）。原 4.0
                                # 原本 request changes 也能單獨觸發，但一句「fix lint」的 request changes 就拿 +8 太鬆，已拿掉
    "deep_review": 3.0,         # 深度 review：行內留言達 DEEP_REVIEW_INLINE 則（每個 PR 一次）。留言的對數分壓得很扁，這裡把深度拉開
    "newcomer_factor": 1.5,     # 作者是第一次貢獻者或沒有關聯的人，留言深度的部分乘上這個倍數（固定加分不乘）
    "contributor_factor": 1.2,  # 作者是非 committer 的貢獻者
}
# ---- 出題的權重（本人開的 issue / JIRA 被別人的 PR 關掉且 merge）----------------
# 每個 issue 線性累加，不取對數：出 10 個題目都被人做完是真的工作量，而且每一個都要有人願意做、有 committer 願意 merge，
# 灌不出來。單位分數：committer 接走 2、非 committer 接走 3；帶一個非 committer 到 merge（mentored 8）≈ 出 3 個題目
ISSUE_WEIGHTS = {
    "handed_off": 2.0,      # 本人開的題目被別人的 PR 關掉且 merge（每個 issue 一次，同一個 issue 被多個 PR 關只算第一個）
    "noncommitter": 1.0,    # 接走的人是非 committer，再加
    "min_desc": 0,          # issue 描述至少這麼多字才計分；0 表示不設門檻。把關的是「有人願意做、committer 願意 merge」，
                            # 描述長短不是重點，一句話講清楚的也是好題目
}
ISSUE_KEY = re.compile(r"\b([A-Z][A-Z0-9]{1,9})-(\d+)\b")   # KAFKA-12345、YUNIKORN-3000
DEFAULT_JIRA_URL = "https://issues.apache.org/jira"
JIRA_DETECT_RATIO = 0.2     # 區間內 commit 訊息有這個比例以上帶同一個 project key，就當這個 repo 的題目在 JIRA
NEWCOMER = {"FIRST_TIME_CONTRIBUTOR", "FIRST_TIMER", "NONE"}
NON_COMMITTER = NEWCOMER | {"CONTRIBUTOR"}
MENTOR_MIN_INLINE = 3
# 不算成「別人」的機器人帳號（k8s 這類專案 bot 留言非常多，會灌高討論數）
BOT_LOGINS = {"k8s-ci-robot", "k8s-triage-robot", "k8s-bot", "kubernetes-bot", "github-actions", "dependabot",
              "codecov", "codecov-commenter", "netlify", "sonarcloud", "boring-cyborg", "asf-ci", "asfgit"}


def is_bot(login):
    return not login or login.endswith("[bot]") or login.lower() in BOT_LOGINS

SHORT_LEN = 40
# 只挑格式的 nit：以 nit 開頭，或整則很短且只提行尾空白、換行、typo、縮排這類東西。
# 視同短留言：深度分打 short_factor，而且不算實質意見（不觸發 first_reviewer / changes_requested / mentored / acted_on）。
# 長留言即使提到 indent、newline 也不算 nit，避免誤殺真正的意見；開頭標 nit: 的一律算 nit，尊重作者自己的分類。
NIT_MAX_LEN = 120
NIT_PREFIX = re.compile(r"^\s*(nit|nits|nitpick|minor|style)\b", re.I)
NIT_KEYWORDS = re.compile(
    r"trailing\s*(white)?space|white\s*space|new\s*line|end of file|\bEOF\b|\btypos?\b|\bspelling\b"
    r"|\bindent(ation|ed)?\b|unused import|import order|blank line|extra space|missing space|\bperiod\b|\bcomma\b", re.I)


def is_nit(body):
    """短留言（LGTM、+1、Done）或只挑格式的 nit。"""
    b = (body or "").strip()
    if len(b) < SHORT_LEN or NIT_PREFIX.match(b):
        return True
    return len(b) <= NIT_MAX_LEN and bool(NIT_KEYWORDS.search(b))


def is_substantive(kind, body, state=None):
    """一則留言算不算實質意見：非 nit 的行內留言，或非 nit 且 40 字以上的 review 結論。
    一般留言（issue comment）不算：多半是 CI、rebase、進度之類的對話。沒文字的 request changes 也不算。"""
    if kind == "review_comment":
        return not is_nit(body)
    if kind == "review":
        return len((body or "").strip()) >= SHORT_LEN and not is_nit(body)
    return False


CONFIG_FILES = {"pom.xml", "build.gradle", "settings.gradle", "gradlew", "gradlew.bat", "package.json",
                "package-lock.json", "requirements.txt", "pyproject.toml", "setup.py", "makefile",
                "dockerfile", "codeowners", "license", "notice"}
MIN_PR_SCORE = 0     # 單一 PR 分數下限，瑣碎 PR 不扣分只是不加分
TRIVIAL_TITLE = re.compile(r"^\s*(minor|hotfix|typo|nit)\b", re.I)
# backport / cherry-pick 的 PR 不計分（自己開的和 review 的都不算），只在摘要列出數量
BACKPORT_TITLE = re.compile(
    r"^\s*\[[^\]]*(v?\d+[.-]\d+|branch|test|release)[^\]]*\]"   # [v3-3-test]、[branch-4.1]
    r"|\(#\d+\)\s*$"                                             # 結尾 (#12345) 引用原 PR
    r"|\(\d+\.\d+(\.\d+)?\)\s*$"                                # 結尾 (4.1)
    r"|\b(backport|cherry[- ]?pick)", re.I)


def is_backport(title):
    return bool(BACKPORT_TITLE.search(title))


# ETag 快取目錄：預設 ~/.cache/gh_activity，可用環境變數 GH_ACTIVITY_CACHE 或 --cache-dir 改；--no-cache 關閉。
# 304 回應不扣 API 額度，重跑幾乎免費
CACHE_DIR = os.environ.get("GH_ACTIVITY_CACHE") or os.path.join(os.path.expanduser("~"), ".cache", "gh_activity")
_cache_enabled = True


def _cache_path(url):
    return os.path.join(CACHE_DIR, hashlib.sha1(url.encode()).hexdigest() + ".json")


# ---- 快取的遠端備份：打包成一個 tar.zst，放在某個 GitHub repo 的 Release 附件 -----------------
# 用 gh CLI 而不是自己打 API：下載附件要跟著轉址到儲存服務、上傳走另一個 host，gh 都處理好了，
# 而且 gh 有自己的登入身分，另外設唯讀的 GITHUB_TOKEN 抓資料時，也不必替它多開寫入權限。
CACHE_REPO = "opensource4you/clip"          # 預設放快取備份的 repo，可用 --cache-repo 或 GH_ACTIVITY_CACHE_REPO 改
CACHE_TAG = "cache"                         # Release 的 tag，只是放附件的容器，和程式版本無關
CACHE_ASSET = "gh_activity_cache.tar.zst"
CACHE_ASSET_OLD = "gh_activity_cache.tar.gz"   # 換成 zstd 之前的格式，只有 --cache-pull 還認得
CACHE_ASSET_MAX = 2 * 1024 ** 3             # Release 單一附件的大小上限
# 快取是十幾萬個小 JSON，重複的內容（URL 樣板、user / repo 物件）散在不同檔案、彼此隔很遠。gzip 只回頭看
# 32 KB 所以吃不到；zstd 把視窗開到 2 GB（--long=31）才壓得下去：8.4 GiB 的快取 gzip 是 1356 MB、
# zstd -10 --long=27 是 801 MiB、zstd -15 --long=31 是 446 MiB，而且比 gzip 快。
# 代價是壓和解都要多 2 GB 左右的記憶體，解的時候也要帶同樣的 --long。
CACHE_ZSTD_LEVEL = 15
CACHE_ZSTD_LONG = 31


def _gh(*args):
    if not shutil.which("gh"):
        sys.exit("--cache-pull / --cache-push 需要 GitHub CLI（gh）：https://cli.github.com/")
    return subprocess.run(["gh", *args], capture_output=True, text=True)


def gh_token():
    """gh 目前登入身分的 token，沒裝 gh 或沒登入回傳 None。只放在記憶體裡，不寫進快取也不印出來。"""
    if not shutil.which("gh"):
        return None
    r = _gh("auth", "token", "--hostname", "github.com")
    return r.stdout.strip() or None if not r.returncode else None


def _gh_error(r):
    return (r.stderr or r.stdout).strip().splitlines()[-1:] or ["（沒有錯誤訊息）"]


def _need_zstd():
    if not shutil.which("zstd"):
        sys.exit("--cache-pull / --cache-push 需要 zstd（dnf install zstd / apt install zstd / brew install zstd）")


def _unpack_cache(path):
    """把壓縮檔（tar.zst，或舊的 tar.gz）解到 CACHE_DIR，回傳（寫入幾個, 本機較新而保留幾個）。
    本機已有且不比壓縮檔裡舊的檔案保留不動。"""
    new, kept, proc = 0, 0, None
    root = os.path.realpath(CACHE_DIR)
    if path.endswith(".zst"):
        _need_zstd()
        proc = subprocess.Popen(["zstd", "-d", "-q", "-c", f"--long={CACHE_ZSTD_LONG}", path], stdout=subprocess.PIPE)
        tar = tarfile.open(fileobj=proc.stdout, mode="r|")
    else:
        tar = tarfile.open(path)
    try:
        with tar:
            for m in tar:
                # 只收一般檔案、只收 .json、不准跑出快取目錄：壓縮檔是從網路來的，不照單全收
                dest = os.path.realpath(os.path.join(root, m.name))
                if not m.isfile() or not m.name.endswith(".json") or not dest.startswith(root + os.sep):
                    continue
                if os.path.exists(dest) and os.path.getmtime(dest) >= m.mtime:
                    kept += 1
                    continue
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with tar.extractfile(m) as src, open(dest + ".tmp", "wb") as f:
                    shutil.copyfileobj(src, f)
                os.utime(dest + ".tmp", (m.mtime, m.mtime))
                os.replace(dest + ".tmp", dest)
                new += 1
    finally:
        if proc:
            proc.stdout.close()
            if proc.wait():
                raise OSError(f"zstd 解壓失敗（exit {proc.returncode}）")
    return new, kept


# ---- 哪些快取可以公開 -----------------------------------------------------------
# 附件誰都能下載，所以用「確定公開才放行」：認不出來源、或不能確認來源是公開的，一律不打包。
# 本機快取可以有非公開 repo 的資料（用自己的 token 評分時會抓到），它們只留在本機。
class CacheNotPublic(Exception):
    """不能確認要上傳的內容全部是公開的。整個上傳要停下來。"""


_REPO_URL = re.compile(r"https://(?:api\.github\.com/repos|github\.com)/([\w.-]+/[\w.-]+?)(?:\.git)?(?=[/?#{]|$)")
_ETAG_FILE = re.compile(r"[0-9a-f]{40}\.json")
_JIRA_FILE = re.compile(r"[A-Z][A-Z0-9]{1,9}-\d+\.json")
PR_LISTS = ("issue_comments", "reviews", "review_comments", "commits", "files", "events")   # PRCache 存的清單欄位


UNTRACED = "舊檔案，分不出來自哪個 repo"


def _url_repo(url):
    m = _REPO_URL.match(url) if isinstance(url, str) else None
    return m.group(1).lower() if m else None


def _item_repos(item):
    """一筆 API 資料（一則留言、一個 commit、一個檔案 …）屬於哪些 repo：看它自己的 url、html_url 這類欄位。
    只看最外層，內文和巢狀物件（例如 PR 的來源 fork）不算。"""
    return {r for k, v in item.items() if k.endswith("url") for r in [_url_repo(v)] if r}


PR_META = {"number", "title", "url", "author", "author_association", "state", "draft", "created_at", "updated_at", "merged_at",
           "closed_at", "additions", "deletions", "changed_files"}      # 每個 PR 都有的基本資料，見 pr_meta


def _own_event(e):
    """issue 事件會混進別的 repo 提到這個 PR 的紀錄，那個 repo 不一定公開。只有整筆都是同一個 repo 的才留。"""
    return len(_item_repos(e)) == 1 and _url_repo(e.get("url")) is not None


def _public_view(rel, doc, public=None):
    """一個快取檔案裡可以公開的部分，回傳 (要打包的內容, 來源 repo 的集合)。不能打包就回傳 (None, 原因)。
    回傳的 repo 還要全部確認過是公開的才能真的打包。public（確認過公開的 repo）只有一個檔案混有多個 repo 時會用到。"""
    folder, name = os.path.split(rel)
    if rel == "coverage.json" or rel.split("/", 1)[0] in sources.FOLDERS:
        return sources.public_view(rel, doc, _url_repo, public)
    if folder == "jira":
        # JIRA 一律是匿名抓的，抓得到就是公開的；但只認 ASF 的 JIRA。查不到的單（null）沒有內容，不必上傳
        ok = _JIRA_FILE.fullmatch(name) and isinstance(doc, dict) \
            and doc.get("url") == f"{DEFAULT_JIRA_URL}/browse/{name[:-5]}"
        return (doc, set()) if ok else (None, "查無此單的 JIRA，沒有內容" if doc is None else "不是 ASF 公開 JIRA 的單")
    if folder not in ("", "pr") or not _ETAG_FILE.fullmatch(name) or not isinstance(doc, dict) or "data" not in doc:
        return None, "不認得的檔案"
    label, data = doc.get("repo"), doc["data"]
    if folder == "pr":
        meta = doc.get("pr") or {}
        if not isinstance(data, dict) or set(data) - set(PR_LISTS) - {"detail"} or set(meta) - PR_META \
                or set(doc) - {"updated_at", "repo", "number", "data", "pr"}:
            return None, "不認得的檔案"
        data = dict(data)
        # 送出前的 review 只有本人看得到
        if "reviews" in data:
            data["reviews"] = [r for r in data["reviews"] if r.get("state") != "PENDING"]
        if "events" in data:
            data["events"] = [e for e in data["events"] if _own_event(e)]
        items = [i for k in PR_LISTS for i in data.get(k) or []] + ([data["detail"]] if data.get("detail") else []) \
            + ([meta] if meta else [])
        key = f"{label}#{doc.get('number')}"
    else:
        items = data if isinstance(data, list) else [data]
        if not all(isinstance(i, dict) for i in items):
            return None, UNTRACED
        # 送出前的 review、還沒發布的 release 草稿，只有本人或維護者看得到
        hidden = lambda i: i.get("state") == "PENDING" or ("tag_name" in i and i.get("draft") is not False) \
            or ("event" in i and not _own_event(i))
        if any(map(hidden, items)):
            data = items = [i for i in items if not hidden(i)]
        key = doc.get("url")
    found = [_item_repos(i) for i in items]
    repos = set().union(*found)
    if label:
        # 新的檔案有記來源。檔名是來源的雜湊，對不上表示內容和標示不一致，不能信
        if hashlib.sha1(str(key).encode()).hexdigest() + ".json" != name:
            return None, "標示的來源和檔名對不上"
        repos |= {label.lower()} | ({_url_repo(key)} - {None} if folder == "" else set())
    elif not found or not all(found):
        return None, UNTRACED     # 舊的檔案沒記來源，要每一筆資料都看得出 repo 才算數
    return (doc if data == doc["data"] else dict(doc, data=data)), repos


def _is_public_repo(repo):
    """跟 GitHub 問這個 repo 現在是不是公開的。不存在或看不到算非公開；問不到（網路、額度）就丟例外，不猜。"""
    r = _gh("api", f"repos/{repo}", "--jq", r'"\(.private) \(.visibility)"')
    if not r.returncode:
        return r.stdout.strip() == "false public"
    if "HTTP 404" in r.stderr or "HTTP 451" in r.stderr:
        return False
    raise CacheNotPublic(f"問不到 {repo} 是不是公開的（{_gh_error(r)[0]}）")


def _cache_files():
    """CACHE_DIR 底下的 .json，相對路徑。跳過寫到一半的 .tmp。"""
    return sorted(os.path.relpath(os.path.join(d, name), CACHE_DIR) for d, _, files in os.walk(CACHE_DIR)
                  for name in files if name.endswith(".json"))


def _trace_by_name(rels, top):
    """舊的檔案沒記來源，空的清單（沒有人留言的 PR）更是什麼都看不出來。但檔名是網址的雜湊，所以把每個 repo、
    每個 PR 會用到的網址都算一遍，對得上就確定是哪來的。top 是 {repo: 最大的 PR 編號}。
    回傳 {相對路徑: 要補上的來源欄位}。"""
    wanted, found = {os.path.basename(r): r for r in rels}, {}
    tails = ("/pulls/{}/reviews?per_page=100", "/pulls/{}/comments?per_page=100", "/issues/{}/comments?per_page=100",
             "/pulls/{}/commits?per_page=100", "/pulls/{}/files?per_page=100", "/issues/{}/events?per_page=100", "/pulls/{}")
    for repo, last in top.items() if wanted else ():
        for n in range(1, last + 1000):
            for source, label in [(f"{repo}#{n}", None)] + [(u, u) for u in (f"{API}/repos/{repo}{t.format(n)}" for t in tails)]:
                rel = wanted.get(hashlib.sha1(source.encode()).hexdigest() + ".json")
                if rel and rel.startswith("pr" + os.sep) == (label is None):
                    found[rel] = {"repo": repo, "url": label} if label else {"repo": repo, "number": n}
    return found


def _select_public():
    """挑出可以上傳的快取檔案。回傳 (相對路徑清單, 公開的 repo, 非公開的 repo, 舊檔案要補上的來源)。"""
    source, ask, left_out, untraced, top = {}, set(), Counter(), [], {}
    for rel in _cache_files():
        try:
            with open(os.path.join(CACHE_DIR, rel), "rb") as f:
                raw = json.loads(f.read())
            doc, got = _public_view(rel.replace(os.sep, "/"), raw)
            at = (raw["repo"], raw["number"]) if raw and raw.get("repo") and "number" in raw \
                else _old_pr_ref(raw["data"], os.path.basename(rel)) if rel.startswith("pr" + os.sep) else None
            if at:
                top[at[0]] = max(top.get(at[0], 0), at[1])
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            doc, got = None, "讀不懂"
        if got == UNTRACED:
            untraced.append(rel)
            continue
        if doc is None:
            left_out[got] += 1
            continue
        ask |= got
        if "sources" in doc or ("repo" in doc and "data" not in doc):
            got = {doc["repo"].lower()} if "repo" in doc else set()   # 牽涉到的其他 repo，打包時一筆一筆拿掉
        source[rel] = frozenset(got)
    labels = _trace_by_name(untraced, top)
    for rel in untraced:
        if rel in labels:
            source[rel] = frozenset({labels[rel]["repo"].lower()})
            ask |= source[rel]
        else:
            left_out[UNTRACED] += 1
    public, hidden = set(), set()
    for repo in sorted(ask):
        (public if _is_public_repo(repo) else hidden).add(repo)
    todo = [rel for rel, repos in source.items() if repos <= public]
    if len(todo) < len(source):
        left_out["來源 repo 不是公開的"] = len(source) - len(todo)
    for why, n in left_out.most_common():
        print(f"  不上傳 {n} 個檔案：{why}", file=sys.stderr)
    return todo, public, hidden, labels


def _verify_pack(path, public, hidden):
    """上傳前的最後一道：把打包好的檔案從頭讀一遍，每個都要是公開的。有一個不對就丟 CacheNotPublic。"""
    # 除了和打包時同一套判斷，再直接在原始內容裡找非公開 repo 的網址欄位（不分深度）。
    # 內文裡的引號在 JSON 裡會變成 \"，所以不會把公開留言裡提到的連結當成資料欄位
    bad = re.compile((r'"\w*url": ?"https://(?:api\.github\.com/repos|github\.com)/(?:'
                      + "|".join(map(re.escape, sorted(hidden))) + r')["/?#{.]').encode(), re.I) if hidden else None
    proc = subprocess.Popen(["zstd", "-d", "-q", "-c", f"--long={CACHE_ZSTD_LONG}", path], stdout=subprocess.PIPE)
    n = 0
    try:
        with tarfile.open(fileobj=proc.stdout, mode="r|") as tar:
            for m in tar:
                raw = tar.extractfile(m).read()
                doc = json.loads(raw)
                view, repos = _public_view(m.name, doc)
                if view is None or view != doc or not repos <= public or (bad and bad.search(raw)):
                    raise CacheNotPublic(f"打包好的檔案裡有不能確認是公開的內容（{m.name}）")
                n += 1
    except (OSError, ValueError, tarfile.TarError) as e:
        raise CacheNotPublic(f"打包好的檔案讀不回來（{e}）")
    finally:
        proc.stdout.close()
        proc.wait()
    return n


def _pack_cache(path):
    """把 CACHE_DIR 底下確定公開的 .json 打包成 path（tar.zst），回傳打包了幾個檔案。"""
    _need_zstd()
    print("  檢查哪些檔案是公開的 ...", file=sys.stderr)
    todo, public, hidden, labels = _select_public()
    total = sum(os.path.getsize(os.path.join(CACHE_DIR, f)) for f in todo if os.path.exists(os.path.join(CACHE_DIR, f)))
    done, n, tty = 0, 0, sys.stderr.isatty()
    print(f"  打包 {len(todo)} 個檔案（{total / 1e6:.0f} MB），來自 {len(public)} 個公開 repo ...", file=sys.stderr)
    # tar 直接串給 zstd，不落地成未壓縮的 tar（那會多佔好幾 GB 的暫存空間）
    proc = subprocess.Popen(["zstd", "-q", "-f", "-T0", f"-{CACHE_ZSTD_LEVEL}", f"--long={CACHE_ZSTD_LONG}", "-o", path],
                            stdin=subprocess.PIPE)
    try:
        with tarfile.open(fileobj=proc.stdin, mode="w|") as tar:
            for rel in todo:
                full = os.path.join(CACHE_DIR, rel)
                try:
                    with open(full, "rb") as f:
                        raw, info = f.read(), tar.gettarinfo(fileobj=f, arcname=rel)
                    doc = json.loads(raw)
                    view, _ = _public_view(rel.replace(os.sep, "/"), {**doc, **labels[rel]} if rel in labels else doc, public)
                except (OSError, ValueError):
                    continue                   # 檔案剛好被刪掉、改到一半之類的，跳過
                done += len(raw)
                if view is None:
                    continue
                if view != doc:
                    raw = json.dumps(view).encode()
                info.size, info.uid, info.gid, info.uname, info.gname = len(raw), 0, 0, "", ""
                tar.addfile(info, io.BytesIO(raw)); n += 1
                if tty and (n % 200 == 0 or n == len(todo)):
                    print(f"\r  打包中 {n}/{len(todo)}（{100 * done // max(total, 1)}%）", end="", file=sys.stderr, flush=True)
    except BrokenPipeError:
        pass                                   # zstd 自己死了，原因看下面的 exit code
    finally:
        try:
            proc.stdin.close()
        except OSError:
            pass
        rc = proc.wait()
        if tty:
            print(file=sys.stderr)
    if rc:
        raise OSError(f"zstd 壓縮失敗（exit {rc}）")
    print("  上傳前重讀一遍，確認全部是公開的 ...", file=sys.stderr)
    if _verify_pack(path, public, hidden) != n:
        raise CacheNotPublic("打包好的檔案數量不對")
    return n


def cache_pull(repo):
    """從 repo 的 Release 下載快取並解到 CACHE_DIR。本機已有且不比遠端舊的檔案保留不動（合併，不是取代）。
    下載不到（第一次用、還沒推過）只警告，照常往下跑。"""
    t0 = time.time()
    print(f"下載快取：{repo} 的 release {CACHE_TAG} ...", file=sys.stderr)
    with tempfile.TemporaryDirectory() as tmp:
        # 先找新格式；Release 上只有換格式之前推的 tar.gz 就抓那個
        for asset in (CACHE_ASSET, CACHE_ASSET_OLD):
            r = _gh("release", "download", CACHE_TAG, "-R", repo, "-p", asset, "-D", tmp)
            path = os.path.join(tmp, asset)
            if not r.returncode and os.path.exists(path):
                break
        else:
            print(f"  沒有拉到快取（{_gh_error(r)[0]}），用本機現有的快取繼續", file=sys.stderr)
            return False
        size = os.path.getsize(path)
        try:
            new, kept = _unpack_cache(path)
        except (OSError, tarfile.TarError) as e:
            print(f"  快取解不開（{e}），用本機現有的快取繼續", file=sys.stderr)
            return False
    print(f"  {asset} {size / 1e6:.1f} MB，寫入 {new} 個檔案、本機較新而保留 {kept} 個，{time.time() - t0:.1f}s", file=sys.stderr)
    return True


def cache_push(repo):
    """把 CACHE_DIR 裡確定公開的部分打包上傳到 repo 的 Release，覆蓋舊的附件。失敗只警告，不影響評比結果的輸出。"""
    t0 = time.time()
    print(f"上傳快取：{repo} 的 release {CACHE_TAG} ...", file=sys.stderr)
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, CACHE_ASSET)
        try:
            n = _pack_cache(path)
        except CacheNotPublic as e:
            print(f"  沒有上傳：{e}。Release 上的附件沒有動", file=sys.stderr)
            return False
        except OSError as e:
            print(f"  打包失敗：{e}", file=sys.stderr)
            return False
        size = os.path.getsize(path)
        if not n:
            print("  快取是空的，沒有東西可以上傳", file=sys.stderr)
            return False
        if size >= CACHE_ASSET_MAX:
            print(f"  壓縮後 {size / 1e9:.2f} GB，超過 Release 單一附件的上限，沒有上傳", file=sys.stderr)
            return False
        if _gh("release", "view", CACHE_TAG, "-R", repo).returncode:
            # 標成 prerelease，才不會變成那個 repo 的「Latest release」
            r = _gh("release", "create", CACHE_TAG, "-R", repo, "--prerelease", "--title", "gh_activity cache",
                    "--notes", "gh_activity.py 的快取備份（--cache-push 自動上傳，每次覆蓋）。")
            if r.returncode:
                print(f"  建立 release 失敗：{_gh_error(r)[0]}", file=sys.stderr)
                return False
        print(f"  打包完成：{n} 個檔案、{size / 1e6:.1f} MB，{time.time() - t0:.1f}s。上傳中（gh 不回報進度，請稍候）...", file=sys.stderr)
        t1 = time.time()
        r = _gh("release", "upload", CACHE_TAG, path, "-R", repo, "--clobber")
        if r.returncode:
            print(f"  上傳失敗：{_gh_error(r)[0]}", file=sys.stderr)
            return False
    print(f"  上傳完成，{time.time() - t1:.1f}s", file=sys.stderr)
    return True


# ---- 計時與請求計數，只用來印在 stderr -----------------------------------------
_stats, _stats_lock = Counter(), threading.Lock()


def _count(**kw):
    with _stats_lock:
        for k, v in kw.items():
            _stats[k] += v


def _snapshot():
    with _stats_lock:
        return dict(_stats)


def _elapsed(t0, s0):
    """從 t0 / s0 到現在：秒數、請求數、304 命中、等待額度、PR 快取命中。"""
    s1 = _snapshot()
    d = {k: s1.get(k, 0) - s0.get(k, 0) for k in ("requests", "not_modified", "settled", "wait", "pr_cached", "pr_fetched")}
    parts = [f"{d['requests']} 次請求"]
    if d["not_modified"]:
        parts.append(f"304 命中 {d['not_modified']}")
    if d["settled"]:
        parts.append(f"舊月份直接用快取 {d['settled']} 頁")
    if d["wait"]:
        parts.append(f"等待額度 {d['wait']:.0f}s")
    if d["pr_cached"] or d["pr_fetched"]:
        parts.append(f"PR 沒變直接用快取 {d['pr_cached']}、重抓 {d['pr_fetched']}")
    return f"{time.time() - t0:.1f}s（{'、'.join(parts)}）"


PROGRESS_EVERY = 10     # 一個階段跑很久時，每隔幾秒印一次進度


def _parallel(fn, items, workers, label=None):
    """同時跑 fn(item)，照順序回傳結果。有一個失敗或按了 Ctrl-C，還沒開始的就全部取消，不會卡著等它們跑完。"""
    items = list(items)
    pool, last = ThreadPoolExecutor(max_workers=workers), time.time()
    try:
        futures = [pool.submit(fn, i) for i in items]
        for n, f in enumerate(as_completed(futures), 1):
            f.result()
            if label and time.time() - last >= PROGRESS_EVERY and n < len(items):
                last = time.time()
                print(f"  {label} {n}/{len(items)}", file=sys.stderr)
        return [f.result() for f in futures]
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def _wait(seconds):
    _count(wait=seconds)
    time.sleep(seconds)


_local = threading.local()
NET_RETRIES = 6   # 連線中斷、或回應讀到一半斷掉（IncompleteRead）時最多試幾次；網路不穩時靠這個撐過去


def _request(url, headers, method="GET", body=None):
    """用每個 thread 各自的持久連線送請求（keep-alive，省掉每次 TLS 握手）。
    回傳 (status, headers, body_bytes)。"""
    u = urllib.parse.urlsplit(url)
    conn = getattr(_local, "conn", None)
    if conn is None or getattr(_local, "host", None) != u.netloc:
        if conn is not None:
            conn.close()
        conn = http.client.HTTPSConnection(u.netloc, timeout=60)
        _local.conn, _local.host = conn, u.netloc
    path = u.path + ("?" + u.query if u.query else "")
    for attempt in range(1, NET_RETRIES + 1):
        try:
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            return resp.status, resp.headers, resp.read()
        except (http.client.HTTPException, OSError) as e:
            # 連線被對方關掉、壞了，或回應讀到一半斷掉：重建連線再試。
            # 第一次失敗多半只是 keep-alive 連線過期，馬上重試；之後才是網路真的不穩，等久一點再試
            conn.close()
            conn = http.client.HTTPSConnection(u.netloc, timeout=60)
            _local.conn = conn
            if attempt == NET_RETRIES:
                raise
            if attempt > 1:
                wait = min(5 * (attempt - 1), 30)
                print(f"  連線中斷（{type(e).__name__}），{wait} 秒後重試（{attempt}/{NET_RETRIES}）：{url}", file=sys.stderr)
                time.sleep(wait)


SLOW_RETRIES = 2   # GitHub 回 422「處理逾時」時原地重試幾次


class SlowRequest(RuntimeError):
    """GitHub 回 422 "The request is taking too long to process"，重試後仍然逾時。"""


def _save_etag(url, repo, etag, nxt, data):
    """url 和 repo 是給 --cache-push 認來源用的：檔名只是雜湊，不記的話之後認不出這份資料是不是公開的。"""
    os.makedirs(CACHE_DIR, exist_ok=True)
    tmp = _cache_path(url) + ".tmp"
    with open(tmp, "w") as f:
        json.dump({"etag": etag, "next": nxt, "url": url, "repo": repo, "at": int(time.time()), "data": data}, f)
    os.replace(tmp, _cache_path(url))


def get(url, params=None, accept="application/vnd.github+json", repo=None, settled=None):
    """呼叫 API，處理 rate limit 與 ETag 快取，回傳 (json, next_url)。
    repo：這份資料屬於哪個 repo。網址裡看得出來就不用給；翻頁和轉址的網址只有 repo 的數字 id，要由呼叫端帶下來。
    settled：這份資料過了哪個時間（epoch 秒）就不會再變。快取是在那之後抓的就直接用，連 304 都不問。"""
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    repo = repo or _url_repo(url)
    headers = {"Accept": accept, "User-Agent": "gh-activity"}
    if TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN}"
    cached, slow = None, 0
    if _cache_enabled and os.path.exists(_cache_path(url)):
        try:
            cached = json.load(open(_cache_path(url)))
            headers["If-None-Match"] = cached["etag"]
            if settled and cached.get("at", 0) > settled:
                _count(settled=1)
                return cached["data"], cached.get("next")
        except (ValueError, KeyError):
            cached = None
    while True:
        status, h, body = _request(url, headers)
        _count(requests=1)
        if status == 200:
            nxt = None
            for part in h.get("Link", "").split(","):
                if 'rel="next"' in part:
                    nxt = part[part.find("<") + 1:part.find(">")]
            data = json.loads(body.decode())
            etag = h.get("ETag")
            if _cache_enabled and etag:
                _save_etag(url, repo, etag, nxt, data)
            return data, nxt
        if status == 304 and cached:
            _count(not_modified=1)
            if "url" not in cached or settled:
                _save_etag(url, repo, cached["etag"], cached.get("next"), cached["data"])   # 舊格式補上來源，或記下確認過的時間
            return cached["data"], cached.get("next")
        if status in (301, 302, 307, 308) and h.get("Location"):
            url = h["Location"]
            continue
        w = _retry_wait(status, h, body, url)
        if w is not None:
            _wait(w)
            continue
        if status == 422 and b"too long" in body:
            # GitHub 後端逾時（"The request is taking too long to process"），多半是暫時的：重試幾次，
            # 還是不行就丟 SlowRequest，讓呼叫端有機會把查詢切小再試
            slow += 1
            if slow <= SLOW_RETRIES:
                print(f"  HTTP 422（GitHub 處理逾時），{5 * slow} 秒後重試（{slow}/{SLOW_RETRIES}）：{url}", file=sys.stderr)
                _wait(5 * slow)
                continue
            raise SlowRequest(f"HTTP {status}: {url} {body[:200]!r}")
        print(f"  HTTP {status}: {url}", file=sys.stderr)
        raise RuntimeError(f"HTTP {status}: {url} {body[:200]!r}")


def _retry_wait(status, h, body, url):
    """403 / 429 / 5xx：印出原因，回傳該等幾秒後重試；其他狀態回傳 None。REST 和 GraphQL 共用。"""
    if status in (403, 429):
        try:
            msg = json.loads(body.decode()).get("message", "")
        except Exception:
            msg = ""
        if h.get("Retry-After"):
            wait = int(h["Retry-After"]) + 1
            why = "secondary rate limit（Retry-After）"
        elif "secondary" in msg.lower() or "abuse" in msg.lower():
            wait = 60
            why = "secondary rate limit（請求太密集）"
        elif h.get("X-RateLimit-Remaining") == "0":
            if h.get("X-RateLimit-Limit") == "60":
                sys.exit(f"這個請求被當成未登入（額度上限 60）：{url}\n"
                         "token 對這個 repo 無效。fine-grained token 請把 Repository access 設為 "
                         "Public repositories (read-only)，或改用 classic token。")
            wait = int(h.get("X-RateLimit-Reset", time.time() + 60)) - int(time.time()) + 5
            why = f"主要額度用完（{h.get('X-RateLimit-Resource', 'core')}）"
        else:
            wait = 60
            why = f"HTTP {status}"
        print(f"  {why}，等待 {wait}s ... {msg[:80]}", file=sys.stderr)
        return max(wait, 5)
    if status >= 500:
        print(f"  HTTP {status}，10 秒後重試：{url}", file=sys.stderr)
        return 10
    return None


def graphql(query, variables, partial=False, give_up=None):
    """POST 一個 GraphQL 查詢，處理額度（header 的 403 和 body 裡的 RATE_LIMITED 都有可能），回傳 data。
    partial：查一批東西時，其中幾個不存在或看不到就當作沒有，不算整個失敗。
    give_up：GitHub 回 5xx 幾次之後放棄、丟 RuntimeError；沒給就一直重試。"""
    failed = 0
    payload = json.dumps({"query": query, "variables": variables}).encode()
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "gh-activity",
               "Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"}
    while True:
        status, h, body = _request(GRAPHQL, headers, "POST", payload)
        _count(requests=1)
        if status == 200:
            resp = json.loads(body.decode())
            errors = resp.get("errors") or []
            if any(e.get("type") == "RATE_LIMITED" for e in errors):
                wait = max(int(h.get("X-RateLimit-Reset", time.time() + 60)) - int(time.time()) + 5, 5)
                print(f"  GraphQL 額度用完，等待 {wait}s ...", file=sys.stderr)
                _wait(wait)
                continue
            if partial and resp.get("data") and all(e.get("type") in ("NOT_FOUND", "FORBIDDEN") for e in errors):
                return resp["data"]
            if errors:
                raise RuntimeError("GraphQL 錯誤：" + "；".join(e.get("message", "?") for e in errors))
            return resp["data"]
        if status >= 500 and give_up:
            failed += 1
            if failed >= give_up:
                raise RuntimeError(f"GraphQL HTTP {status}")
        w = _retry_wait(status, h, body, GRAPHQL)
        if w is not None:
            _wait(w)
            continue
        raise RuntimeError(f"GraphQL HTTP {status}: {body[:200]!r}")


# 搜尋結果只取後面會用到的欄位。不抓 labels：它會讓每頁成本從 1 點變 11 點，而且目前沒有用到。
# body（PR 描述）給 --dump 用，不會增加點數（點數只看節點數）
PR_FIELDS = "number title url state isDraft createdAt updatedAt mergedAt closedAt authorAssociation author { login }"
# 改動大小要另外批次查（fill_pr_meta）：GitHub 算這幾欄比較慢，放進一次 500 筆的搜尋容易逾時
PR_SIZE_FIELDS = "additions deletions changedFiles"
SEARCH_FIELDS = """issueCount pageInfo { hasNextPage endCursor }
    nodes { ... on PullRequest { %s body comments { totalCount } } }""" % PR_FIELDS


# 出題用的搜尋：區間內所有 merged PR，帶 GitHub 自己認得的「這個 PR 關掉哪些 issue」（Closes #N 或手動 link）。
# closingIssuesReferences 是巢狀連線，每頁點數會多幾點，但省掉每個 PR 查 timeline 的 REST 請求
SEARCH_FIELDS_MERGED = """issueCount pageInfo { hasNextPage endCursor }
    nodes { ... on PullRequest { number title url mergedAt closedAt authorAssociation author { login }
                                 closingIssuesReferences(first: 10) {
                                     nodes { number title url createdAt body author { login }
                                             repository { nameWithOwner isPrivate } } } } }"""


def _search_batch(batch, fields=SEARCH_FIELDS):
    """batch 是 [(搜尋字串, cursor)]，一個 GraphQL 請求送完，回傳 [(搜尋字串, 該頁結果)]。"""
    decl = ", ".join(f"$q{i}: String!, $c{i}: String" for i in range(len(batch)))
    parts = " ".join(f"s{i}: search(query: $q{i}, type: ISSUE, first: 100, after: $c{i}) {{ {fields} }}"
                     for i in range(len(batch)))
    variables = {}
    for i, (q, cursor) in enumerate(batch):
        variables[f"q{i}"], variables[f"c{i}"] = q, cursor
    data = graphql(f"query({decl}) {{ {parts} }}", variables)
    return [(q, data[f"s{i}"]) for i, (q, _) in enumerate(batch)]


def search_many(queries, fields=SEARCH_FIELDS, stop=None):
    """一次送多個搜尋字串：每 SEARCHES_PER_REQUEST 個塞成一個 GraphQL 請求（alias），
    最多 SEARCH_WORKERS 組同時跑，每組各自翻頁到完，不用等別組。
    回傳 {搜尋字串: (items, issueCount)}。issueCount 是真正的總數，超過 1000 表示結果被截斷。
    stop(搜尋字串, issueCount) 為真就只抓第一頁：呼叫端看到筆數就會切小重搜，後面九頁抓了也是丟掉。"""
    def run(batch):
        out, pending = {q: ([], 0) for q in batch}, {q: None for q in batch}   # 搜尋字串 → 下一頁的 cursor
        while pending:
            for q, r in _search_batch(list(pending.items()), fields):
                out[q][0].extend(n for n in r["nodes"] if n)   # is:pr 之外的 node 會是空物件
                out[q] = (out[q][0], r["issueCount"])
                if r["pageInfo"]["hasNextPage"] and not (stop and stop(q, r["issueCount"])):
                    pending[q] = r["pageInfo"]["endCursor"]
                else:
                    del pending[q]
        return out
    batches = [queries[i:i + SEARCHES_PER_REQUEST] for i in range(0, len(queries), SEARCHES_PER_REQUEST)]
    results = {}
    for out in _parallel(run, batches, SEARCH_WORKERS, "搜尋"):
        results.update(out)
    return results


SEARCH_MAX = 1000       # GitHub 一個搜尋最多給幾筆，超過的拿不到
SEARCH_SPLIT = 500      # 超過上限時切成每段大約這麼多筆，各段可以同時抓


def split_days(since, until, total):
    """把 since ~ until（含）切成幾段，讓 total 筆分到每段大約 SEARCH_SPLIT 筆。只有一天的切不動，呼叫前要先檢查。"""
    d0, d1 = (datetime.strptime(d, "%Y-%m-%d") for d in (since, until))
    days = (d1 - d0).days + 1
    n = min(days, max(2, math.ceil(total / SEARCH_SPLIT)))
    cuts = [d0 + timedelta(days=days * i // n) for i in range(n + 1)]
    return [(a.strftime("%Y-%m-%d"), (b - timedelta(days=1)).strftime("%Y-%m-%d")) for a, b in zip(cuts, cuts[1:])]


def get_all(url, params=None, key=None, accept="application/vnd.github+json", settled=None):
    params = dict(params or {}, per_page=100)
    data, nxt = get(url, params, accept, settled=settled)
    out = list(data[key] if key else data)
    while nxt:
        data, nxt = get(nxt, accept=accept, repo=_url_repo(url), settled=settled)
        out.extend(data[key] if key else data)
    return out


COMMITS_SETTLE_DAYS = 90    # 一個月結束這麼多天之後，那個月的 commit 清單就當成不會再變。
                            # 留這麼久是因為用 merge commit 的 repo（kubernetes），PR 裡幾週前的 commit 會到 merge 那天才出現


def list_commits(repo, since, until):
    """列出 repo 在 since ~ until（YYYY-MM-DD）之間 default branch 上的 commit，新的在前。
    以整個月為單位分開抓：各月可以同時抓，而且網址不會因為今天是哪天、又多了幾個 commit 就變，下次能用快取。
    commit 多的 repo 翻到後面幾頁時，GitHub 可能回 422 處理逾時（翻頁越深越慢）。遇到就把時間區間對半拆開重抓，
    每段都從第 1 頁翻起，深度變淺就過得了。拆到一小時以內還逾時才放棄那一段（只警告，不中斷）。"""
    f = "%Y-%m-%dT%H:%M:%SZ"
    months, m = [], datetime.strptime(since[:7], "%Y-%m")
    while m.strftime("%Y-%m-%d") <= until:
        nxt = (m + timedelta(days=32)).replace(day=1)
        months.append((m, nxt - timedelta(seconds=1)))
        m = nxt

    def run(month):
        settled = month[1].replace(tzinfo=timezone.utc).timestamp() + COMMITS_SETTLE_DAYS * 86400
        todo, rows = [month], []
        while todo:
            d0, d1 = todo.pop()
            s, u = d0.strftime(f), d1.strftime(f)
            try:
                rows += get_all(f"{API}/repos/{repo}/commits", {"since": s, "until": u}, settled=settled)
            except SlowRequest:
                if d1 - d0 <= timedelta(hours=1):
                    print(f"  警告：{repo} 在 {s} ~ {u} 的 commit 一直逾時，略過這一段", file=sys.stderr)
                    continue
                mid = d0 + timedelta(seconds=int((d1 - d0).total_seconds()) // 2)
                print(f"  commits 逾時，把 {s} ~ {u} 對半拆開重抓", file=sys.stderr)
                todo += [(d0, mid), (mid + timedelta(seconds=1), d1)]
        return rows

    date = lambda c: ((c.get("commit") or {}).get("committer") or {}).get("date") or ""
    found = {}
    for rows in _parallel(run, months, WORKERS, "commits：月份"):
        for c in rows:
            if in_range(date(c), since, until):
                found.setdefault(c["sha"], c)
    return sorted(found.values(), key=date, reverse=True)


def in_range(ts, since, until):
    d = (ts or "")[:10]
    return bool(d) and (not since or d >= since) and (not until or d <= until)


def own_pr_date(pr):
    """本人開的 PR 用哪個日期決定算不算這個區間的分：已 merge 的看 merge 日期，其他（還開著、已關閉）看開 PR 的日期。
    只看開 PR 的日期的話，做比較久、跨區間才 merge 的 PR 會整個漏掉。"""
    return pr["merged_at"] or pr["created_at"]


def classify(path):
    p = path.lower()
    if p.startswith((".github/", ".ci/", "ci/")) or "jenkinsfile" in p or ".gitlab-ci" in p:
        return "ci"
    name = p.rsplit("/", 1)[-1]
    if name.startswith(".") or name in CONFIG_FILES or p.startswith(("gradle/", "config/", "checkstyle/")) \
            or name.endswith((".gradle", ".gradle.kts", ".toml", ".yaml", ".yml", ".properties", ".cfg", ".ini")):
        return "config"
    if p.startswith(("docs/", "doc/")) or p.endswith((".md", ".rst", ".adoc", ".txt")):
        return "docs"
    if re.search(r"(^|/)(tests?|__tests__|spec|testing)/", p) or re.search(r"(test|spec)s?\.\w+$", p) \
            or re.search(r"(^|/)test_[^/]+$", p):
        return "test"
    return "prod"


def hours_between(a, b):
    f = "%Y-%m-%dT%H:%M:%SZ"
    return (datetime.strptime(b, f) - datetime.strptime(a, f)).total_seconds() / 3600


def score(pr):
    s, reasons = 0, []
    if pr["files_prod"] > 0:
        s += WEIGHTS["has_prod_code"]; reasons.append("prod_code")
    else:
        s += WEIGHTS["no_prod_code"]; reasons.append("no_prod_code")
    discussion = pr["review_comments"] + pr["issue_comments"]
    if WEIGHTS["discussion_log"] and discussion > 0:
        d = math.log2(1 + discussion)
        s += d; reasons.append(f"discussion({discussion})+{d:.1f}")
    lines = (pr.get("additions") or 0) + (pr.get("deletions") or 0)
    if pr["files_prod"] > 0 and lines > 0:
        z = min(WEIGHTS["size_cap"], WEIGHTS["size_log_scale"] * math.log2(1 + lines / WEIGHTS["size_unit"]))
        s += z; reasons.append(f"size({lines})+{z:.1f}")
    if TRIVIAL_TITLE.match(pr["title"]):
        s += WEIGHTS["trivial_title"]; reasons.append("trivial_title")
    if pr["hours_to_merge"] is not None and pr["hours_to_merge"] < 2:
        s += WEIGHTS["merged_under_2h"]; reasons.append("merged<2h")
    if s < MIN_PR_SCORE:
        reasons.append(f"floor({s:+g})")
        s = MIN_PR_SCORE
    pr["score"], pr["score_reasons"] = round(s, 2), reasons
    # 計入總分的分數：重要 PR 全額、一般 PR 打折；沒 merge 的再依狀態打折
    pr["important"] = s >= IMPORTANT_PR_MIN
    pr["bucket"] = "important" if pr["important"] else "general"
    state = "merged" if pr["merged_at"] else ("open" if pr.get("state") == "open" else "closed")
    pr["pr_state"] = state
    pr["counted"] = round(s * PR_BUCKET_FACTOR[pr["bucket"]] * PR_STATE_FACTOR[state], 2)


def review_score(pr, mine, acted_on=False, first_reviewer=False, post_merge=False):
    """mine 是本人在這個（別人開的）PR 上的留言，回傳該 PR 的 review 分數。
    分數 = 留言深度（對數、非 committer 倍率）＋ 固定加分（approve 且 merge、request changes、首評、深度 review、帶非 committer、起作用）。
    沒有實質意見的 approve 只拿 approve_only（純蓋章分），不拿 approved_merged。"""
    W = REVIEW_WEIGHTS
    depth, cnt = 0.0, Counter()
    for c in mine:
        factor = W["short_factor"] if is_nit(c["body"]) else 1.0
        if c["type"] == "review_comment":
            depth += W["review_comment"] * factor; cnt["review_comment"] += 1
            if is_substantive("review_comment", c["body"]):
                cnt["inline_sub"] += 1
        elif c["type"] == "issue_comment":
            depth += W["issue_comment"] * factor; cnt["issue_comment"] += 1
        elif c["type"] == "review":
            cnt["review"] += 1
            # 短結論（LGTM、+1、Thanks）不算深度：approve 本身的分已由 approve_only / approved_merged 給，
            # 否則「LGTM + approve」會比「沒文字的 approve」多半分，兩者實際上是同一件事
            if c["body"].strip() and not is_nit(c["body"]):
                depth += W["review_body"]
            if is_substantive("review", c["body"]):
                cnt["review_sub"] += 1
    if W["comment_log"] and depth > 0:
        depth = W["comment_log_scale"] * math.log2(1 + depth)
    states = {c["review_state"] for c in mine if c["type"] == "review"}
    # 這個 PR 上有沒有實質意見（非 nit 的行內留言，或 40 字以上的結論）。沒有的話，
    # request changes、首評、帶非 committer 這些「有在認真 review」的加分都不給
    has_sub = cnt["inline_sub"] + cnt["review_sub"] > 0
    reasons = []
    assoc = pr.get("author_association") or "NONE"
    if assoc in NEWCOMER:
        depth *= W["newcomer_factor"]; reasons.append(f"newcomer×{W['newcomer_factor']}")
    elif assoc == "CONTRIBUTOR":
        depth *= W["contributor_factor"]; reasons.append(f"contributor×{W['contributor_factor']}")
    s = depth
    if "APPROVED" in states and pr["merged_at"]:
        if has_sub:
            s += W["approved_merged"]; reasons.append("approved_merged")
        else:
            s += W["approve_only"]; reasons.append("approve_only")
    changes_requested = "CHANGES_REQUESTED" in states and has_sub
    if changes_requested:
        s += W["changes_requested"]; reasons.append("changes_requested")
    elif "CHANGES_REQUESTED" in states:
        reasons.append("changes_requested_nit_only")
    if first_reviewer:
        s += W["first_reviewer"]; reasons.append("first_reviewer")
    deep = cnt["review_comment"] >= DEEP_REVIEW_INLINE
    if deep:
        s += W["deep_review"]; reasons.append("deep_review")
    # 帶非 committer：要有 MENTOR_MIN_INLINE 則以上實質行內意見才算。原本「或 request changes」會讓
    # 一句「please fix lint」的 request changes 也拿到 +8，所以改成 request changes 只是附帶條件，不能單獨觸發
    # 事後審查不算：merge 之後才第一次留言，PR 不是本人帶到 merge 的
    mentored = (assoc in NON_COMMITTER and pr["merged_at"] and not post_merge
                and cnt["inline_sub"] >= MENTOR_MIN_INLINE)
    if mentored:
        s += W["mentored"]; reasons.append("mentored")
    if acted_on:
        s += W["acted_on"]; reasons.append("acted_on")
    # 事後審查只是標記，本身不加分也不扣分（見檔頭說明）；唯一的影響是上面的 mentored 不給
    if post_merge:
        reasons.append("post_merge")
    short_n = sum(1 for c in mine if c["type"] != "review" and is_nit(c["body"]))
    return {
        "number": pr["number"], "title": pr["title"], "author": pr["author"], "url": pr["url"],
        "merged_at": pr["merged_at"], "author_association": assoc, "acted_on": acted_on,
        "first_reviewer": first_reviewer, "mentored": bool(mentored), "post_merge": bool(post_merge),
        "substantive": has_sub, "inline_substantive": cnt["inline_sub"],
        "review_comments": cnt["review_comment"], "issue_comments": cnt["issue_comment"],
        "reviews": cnt["review"], "review_states": sorted(st for st in states if st),
        "short_comments": short_n,
        "score": round(s, 2), "score_reasons": reasons,
    }


def _width(text):
    """終端機顯示寬度：全形字算 2。"""
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text)


def _pad(text, width, right=False):
    gap = width - _width(text)
    return (" " * gap + text) if right else (text + " " * gap)


def render_table(rows):
    """rows 是每列的 cell 清單，第一列是表頭。數字欄靠右。"""
    ncol = max(len(r) for r in rows)
    rows = [r + [""] * (ncol - len(r)) for r in rows]
    widths = [max(_width(r[i]) for r in rows) for i in range(ncol)]
    numeric = [all(re.fullmatch(r"[+-]?\d[\d.,]*", r[i]) for r in rows[1:] if r[i]) for i in range(ncol)]
    out = ["  ".join(_pad(c, widths[i], numeric[i]) for i, c in enumerate(rows[0])).rstrip(),
           "  ".join("-" * w for w in widths)]
    for r in rows[1:]:
        out.append("  ".join(_pad(c, widths[i], numeric[i]) for i, c in enumerate(r)).rstrip())
    return out


def render(lines, fmt="text"):
    """把摘要的 markdown 子集轉成純文字（表格對齊、標題加底線），fmt=markdown 則原樣輸出。"""
    lines = [l for line in lines for l in line.split("\n")]
    if fmt == "markdown":
        return "\n".join(lines)
    out, table = [], []
    def flush():
        if table:
            out.extend(render_table(table)); table.clear()
    for line in lines:
        st = line.strip()
        if st.startswith("|"):
            cells = [c.strip() for c in st.strip("|").split("|")]
            if not all(set(c) <= set("-: ") for c in cells):
                table.append(cells)
            continue
        flush()
        if st.startswith("### "):
            out.append(f"[{st[4:]}]")
        elif st.startswith("## "):
            out.append(st[3:]); out.append("=" * _width(st[3:]))
        elif st.startswith("# "):
            out.append(st[2:].upper() if st[2:].isascii() else st[2:]); out.append("#" * max(_width(st[2:]), 20))
        elif st == "---":
            out.append("")
        else:
            out.append(line)
    flush()
    return "\n".join(out)


def load_config(path_or_url):
    """--config 可以是本機路徑或 http(s) 網址（例如 gist 的 raw 連結）。"""
    if re.match(r"^https?://", path_or_url):
        print(f"下載設定檔：{path_or_url}", file=sys.stderr)
        req = urllib.request.Request(path_or_url, headers={"User-Agent": "gh-activity"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            sys.exit(f"無法下載設定檔（HTTP {e.code}）：{path_or_url}")
        except ValueError:
            sys.exit(f"設定檔不是合法的 JSON：{path_or_url}（gist 要用 raw 連結）")
    try:
        return json.load(open(path_or_url))
    except FileNotFoundError:
        sys.exit(f"找不到設定檔：{path_or_url}")
    except ValueError:
        sys.exit(f"設定檔不是合法的 JSON：{path_or_url}")


def normalize_repo(repo):
    """接受 owner/repo 或完整網址。"""
    repo = re.sub(r"^(https?://)?(www\.)?github\.com/", "", repo.strip()).rstrip("/")
    repo = re.sub(r"\.git$", "", repo)
    if repo.count("/") != 1:
        sys.exit(f"repo 格式錯誤：{repo}，請用 owner/repo")
    return repo


class RepoInaccessible(Exception):
    pass


def ensure_quota(repo, min_needed=300):
    """額度不夠就等到重置再繼續，不中斷。
    不用 /rate_limit 端點，它有時會回到沒同步的快取，顯示滿額但其實已用完；
    改對目標 repo 打一個 HEAD 請求，讀真正的 X-RateLimit-* header。"""
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "gh-activity",
               "Authorization": f"Bearer {TOKEN}"}
    while True:
        req = urllib.request.Request(f"{API}/repos/{repo}", headers=headers, method="HEAD")
        try:
            with urllib.request.urlopen(req) as r:
                h = r.headers
        except urllib.error.HTTPError as e:
            if e.code not in (403, 429):
                raise RepoInaccessible(f"無法存取 {repo}（HTTP {e.code}）。私有 repo 需要 classic token 勾 repo scope。")
            h = e.headers
        remaining, limit = int(h.get("X-RateLimit-Remaining", 0)), h.get("X-RateLimit-Limit", "?")
        reset = int(h.get("X-RateLimit-Reset", time.time() + 60))
        if remaining >= min_needed:
            print(f"API 額度：剩餘 {remaining}/{limit}", file=sys.stderr)
            return
        wait = reset - int(time.time()) + 5
        print(f"額度剩 {remaining}/{limit}，等到 {datetime.fromtimestamp(reset).strftime('%H:%M')} "
              f"重置後繼續（約 {wait // 60} 分鐘）...", file=sys.stderr)
        _wait(max(wait, 5))


SEARCH_QUERY_MAX = 256   # GitHub 搜尋字串上限


def user_batches(users, base_query, rel):
    """把帳號分批，讓 base_query + 'rel:user ...' 不超過 256 字元。"""
    batches, cur, length = [], [], len(base_query)
    for u in users:
        term = len(f" {rel}:{u}")
        if cur and length + term > SEARCH_QUERY_MAX:
            batches.append(cur); cur, length = [], len(base_query)
        cur.append(u); length += term
    if cur:
        batches.append(cur)
    return batches


def pr_meta(i):
    """GraphQL 的 PR（PR_FIELDS）轉成快取裡用的欄位。每個 PR 都會存這一份，只幫忙 review 的 PR 也看得出作者、標題和大小。"""
    return {"number": i["number"], "title": i["title"], "url": i["url"], "author": (i.get("author") or {}).get("login") or "ghost",
            "author_association": i.get("authorAssociation"), "state": i["state"].lower(), "draft": i.get("isDraft"),
            "created_at": i["createdAt"], "updated_at": i["updatedAt"], "merged_at": i.get("mergedAt"), "closed_at": i.get("closedAt"),
            "additions": i.get("additions"), "deletions": i.get("deletions"), "changed_files": i.get("changedFiles")}


def search_prs(repo, since, users):
    """搜出這群人在 repo 裡開過、留言過、review 過的 PR（去重）。回傳 (pr 清單, 搜尋次數)。
    三種關係各分批，所有批次一起丟給 search_many；撞到 1000 筆上限的批次，照筆數把 updated 的日期區間
    切成幾段重搜，一直切到每段都在 1000 筆以內；切到一天還超過就拆帳號。最後一段維持 updated:>=日期 不設上界，執行期間才更新的 PR 也撈得到。"""
    head = f"is:pr repo:{repo}"
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    def query(rel, batch, s, u):
        when = f"updated:>={s}" if u is None else f"updated:{s}..{u}"
        return f"{head} {when}" + "".join(f" {rel}:{x}" for x in batch)

    # 分批時用最長的日期寫法估長度，之後拆日期區間也不會超過 256 字元
    base = f"{head} updated:{since}..{since}"
    todo = [(rel, batch, since, None) for rel in ("author", "commenter", "reviewed-by")
            for batch in user_batches(users, base, rel)]
    found, n_queries = {}, 0
    while todo:
        qs = {query(*t): t for t in todo}
        n_queries += len(qs)
        todo = []
        can_split = lambda q: qs[q][2] < (qs[q][3] or today)
        redo = lambda q, n: n > SEARCH_MAX and (can_split(q) or len(qs[q][1]) > 1)
        for q, (items, total) in search_many(list(qs), stop=redo).items():
            rel, batch, s, u = qs[q]
            if total > SEARCH_MAX and can_split(q):
                parts = split_days(s, u or today, total)
                parts[-1] = (parts[-1][0], u)
                todo += [(rel, batch, *p) for p in parts]
                continue
            if total > SEARCH_MAX and len(batch) > 1:     # 同一天就超過（例如整個 repo 的 PR 一起被貼標籤），改拆帳號
                mid = len(batch) // 2
                todo += [(rel, batch[:mid], s, u), (rel, batch[mid:], s, u)]
                continue
            if total > SEARCH_MAX:
                print(f"  警告：{rel}:{batch[0]} 在 {s} 單日的搜尋結果超過 1000 筆上限，結果被截斷", file=sys.stderr)
            for i in items:
                found.setdefault(i["number"], i)
    prs = [dict(pr_meta(i), body=i.get("body") or "", n_issue_comments=i["comments"]["totalCount"]) for i in found.values()]
    return prs, n_queries


def verify_or_semantics(repo, since, users):
    """確認重複的 author: 是「或」：兩個帳號合搜的筆數不能少於單一帳號的筆數。只在第一個 repo 檢查一次。"""
    if len(users) < 2:
        return
    base = f"is:pr repo:{repo} updated:>={since}"
    single, both = f"{base} author:{users[0]}", f"{base} author:{users[0]} author:{users[1]}"
    res = search_many([single, both], stop=lambda q, n: True)      # 只比筆數，一頁就夠
    if res[both][1] < res[single][1]:
        sys.exit("GitHub 搜尋對重複的 author: 不是「或」的語意，無法批次搜尋。請回報這個問題。")


def search_date_range(make_query, since, until, fields):
    """make_query(since, until) 回傳一個帶日期區間的搜尋字串。撞到 1000 筆上限的區間照筆數切成幾段重搜，
    合併所有結果（依 number 去重）。給「區間內所有 merged PR」這種人數無關、只能用日期切的搜尋用。"""
    found, todo, n_queries = {}, [(since, until)], 0
    while todo:
        qs = {make_query(s, u): (s, u) for s, u in todo}
        n_queries += len(qs)
        todo = []
        can_split = lambda q: qs[q][0] < qs[q][1]
        for q, (items, total) in search_many(list(qs), fields, lambda q, n: n > SEARCH_MAX and can_split(q)).items():
            s, u = qs[q]
            if total > SEARCH_MAX and can_split(q):
                todo += split_days(s, u, total)
                continue
            if total > SEARCH_MAX:
                print(f"  警告：{q} 單日超過 1000 筆，結果被截斷", file=sys.stderr)
            for i in items:
                found.setdefault(i["number"], i)
    return list(found.values()), n_queries


def detect_jira_project(commits):
    """從區間內的 commit 訊息判斷這個 repo 的題目是不是在 JIRA：第一行帶 KAFKA-12345 這類 key 的比例
    達 JIRA_DETECT_RATIO 就回傳那個 project key，否則 None。"""
    cnt = Counter()
    for c in commits:
        m = ISSUE_KEY.search(((c.get("commit") or {}).get("message") or "").split("\n", 1)[0])
        if m:
            cnt[m.group(1)] += 1
    if not cnt:
        return None
    key, n = cnt.most_common(1)[0]
    return key if n >= max(5, JIRA_DETECT_RATIO * len(commits)) else None


def _jira_cache_path(key):
    return os.path.join(CACHE_DIR, "jira", key + ".json")


def jira_issues(jira_url, keys):
    """批次抓 JIRA 單子的 reporter、標題、描述長度，回傳 {key: 資料或 None（不存在）}。
    結果永久快取：reporter 和描述在單子做完之後幾乎不會再動，不值得每次重抓。
    匿名存取 ASF JIRA 即可，不需要 token。"""
    out, todo = {}, []
    for k in dict.fromkeys(keys):
        p = _jira_cache_path(k)
        if _cache_enabled and os.path.exists(p):
            try:
                c = json.load(open(p))
                if c is None or "description" in c:
                    out[k] = c; continue
            except ValueError:
                pass
        todo.append(k)
    headers = {"Accept": "application/json", "User-Agent": "gh-activity"}

    def parse(it):
        f = it.get("fields") or {}
        rep = f.get("reporter") or {}
        return {"key": it["key"], "reporter": rep.get("name") or rep.get("key") or "",
                "reporter_name": rep.get("displayName") or "", "title": f.get("summary") or "",
                "created": f.get("created"), "desc_len": len((f.get("description") or "").strip()),
                "description": (f.get("description") or "").strip(),   # 給 --dump 用
                "url": f"{jira_url}/browse/{it['key']}"}

    def fetch(url):
        while True:
            status, h, body = _request(url, headers)
            _count(requests=1)
            if status == 200:
                return json.loads(body.decode())
            if status in (400, 404):
                return None
            w = _retry_wait(status, h, body, url)
            if w is None:
                raise RuntimeError(f"JIRA HTTP {status}: {url} {body[:200]!r}")
            _wait(w)

    for i in range(0, len(todo), 100):
        batch = todo[i:i + 100]
        params = urllib.parse.urlencode({"jql": f"key in ({','.join(batch)})", "validateQuery": "false",
                                         "fields": "reporter,summary,created,description", "maxResults": len(batch)})
        data = fetch(f"{jira_url}/rest/api/2/search?{params}")
        got = {}
        if data is not None:
            got = {it["key"]: parse(it) for it in data.get("issues", [])}
        else:
            # 批次查詢被拒（通常是某個 key 不存在而且 validateQuery 沒生效），退回一個一個查
            for k in batch:
                d = fetch(f"{jira_url}/rest/api/2/issue/{k}?fields=reporter,summary,created,description")
                if d:
                    got[k] = parse(d)
        for k in batch:
            out[k] = got.get(k)   # 查不到的存 None，下次不再查
            if _cache_enabled:
                try:
                    os.makedirs(os.path.dirname(_jira_cache_path(k)), exist_ok=True)
                    json.dump(out[k], open(_jira_cache_path(k), "w"))
                except OSError:
                    pass
    return out


def issue_score(row):
    W = ISSUE_WEIGHTS
    if W["min_desc"] and row["desc_len"] < W["min_desc"]:
        row["score"], row["counted"], row["score_reasons"] = 0.0, 0.0, [f"desc<{W['min_desc']}"]
        return
    s, reasons = W["handed_off"], ["handed_off"]
    if row["pr_assoc"] in NON_COMMITTER:
        s += W["noncommitter"]; reasons.append("noncommitter")
    row["score"] = row["counted"] = round(s, 2)
    row["score_reasons"] = reasons


def collect_handed_off(repo, since, until, users, jira_names, jira_project, jira_url, closed_by_commit, store=None):
    """找出區間內「本人開的題目被別人的 PR 關掉且 merge」。回傳 {user: [issue row]}。
    對象是區間內所有 merged PR（不限受評者有沒有參與），加上關掉但有 commit 進 default branch 的 PR。
    GitHub issue 走 PR 的 closingIssuesReferences；JIRA 走 PR 標題的 key 反查 reporter。
    jira_names 是 {JIRA 帳號（小寫）: GitHub login}。
    store 有給的話，順便把「哪個題目是誰開的、被哪個 PR 做完」存進快取（所有人的，包含自己開自己做的，不影響計分）。"""
    qs = [lambda s, u: f"is:pr repo:{repo} is:merged merged:{s}..{u}"]
    if closed_by_commit:
        qs.append(lambda s, u: f"is:pr repo:{repo} is:unmerged is:closed closed:{s}..{u}")
    prs, n_queries = [], 0
    commit_date = {n: ((c.get("commit") or {}).get("committer") or {}).get("date") for n, c in closed_by_commit.items()}
    for mk in qs:
        items, n = search_date_range(mk, since, until, SEARCH_FIELDS_MERGED)
        n_queries += n
        for i in items:
            if i.get("mergedAt"):
                i["_merged_at"] = i["mergedAt"]
            elif i["number"] in commit_date:
                i["_merged_at"] = commit_date[i["number"]]   # YuniKorn 式：commit 訊息 Closes #N 關掉的
            else:
                continue
            prs.append(i)
    prs = {p["number"]: p for p in prs}.values()

    # 每個 PR 關掉的題目：[(issue id, 開題人 GitHub login 或 None, 原始開題帳號, 標題, 網址, 描述長度, 來源)]
    jira_keys = []
    if jira_project:
        for p in prs:
            jira_keys += [f"{m.group(1)}-{m.group(2)}" for m in ISSUE_KEY.finditer(p["title"]) if m.group(1) == jira_project]
    jira = jira_issues(jira_url, jira_keys) if jira_keys else {}

    by_user = {u: [] for u in users}
    seen = {}                 # issue id → 第一個關掉它的 PR（同一個 issue 被多個 PR 關只算第一個）
    unmatched = Counter()     # 對不上 GitHub login 的 JIRA reporter（有題目被別人接走的才列）
    user_lower = {u.lower(): u for u in users}
    to_store = []
    for p in sorted(prs, key=lambda x: x["_merged_at"]):
        author = (p.get("author") or {}).get("login")
        if is_bot(author) or is_backport(p["title"]):
            continue
        linked, seen_here = [], []
        for iss in ((p.get("closingIssuesReferences") or {}).get("nodes") or []):
            if not iss:
                continue
            opener = (iss.get("author") or {}).get("login")
            linked.append((f"#{iss['number']}", user_lower.get((opener or "").lower()), opener, iss["title"],
                           iss["url"], (iss.get("body") or "").strip(), "github"))
            # PR 可以連到別的 repo 的 issue；用自己的 token 查得到的不一定公開，確定公開的才存
            if (iss.get("repository") or {}).get("isPrivate") is False:
                seen_here.append(iss.get("createdAt"))
            else:
                seen_here.append(False)
        if jira_project:
            for m in ISSUE_KEY.finditer(p["title"]):
                j = jira.get(f"{m.group(1)}-{m.group(2)}") if m.group(1) == jira_project else None
                if j:
                    linked.append((j["key"], jira_names.get(j["reporter"].lower()), j["reporter"], j["title"],
                                   j["url"], j["description"], "jira"))
                    seen_here.append(j.get("created"))
        for (iid, opener, raw, title, url, body, source), created in zip(linked, seen_here):
            if iid not in seen and created is not False and raw:
                to_store.append(handed_off_row(source, iid, raw, opener, title, url, (created or "")[:10], body, p))
            if iid in seen:
                continue
            seen[iid] = p["number"]
            if raw and raw.lower() == (author or "").lower():
                continue   # 自己開單自己做，不算出題
            if opener is None:
                if source == "jira" and raw:
                    unmatched[raw] += 1
                continue
            row = {"id": iid, "title": title, "url": url, "source": source, "desc_len": len(body), "body": body,
                   "pr_number": p["number"], "pr_title": p["title"], "pr_url": p["url"],
                   "pr_author": author, "pr_assoc": p.get("authorAssociation") or "NONE",
                   "taker_member": (author or "").lower() in user_lower,   # 接走的人是不是受評者（社群成員）
                   "merged_at": p["_merged_at"]}
            issue_score(row)
            by_user[opener].append(row)
    if store:
        sources.save_handed_off(store, repo, since, until, to_store)
    print(f"  出題：{n_queries} 次搜尋，{len(prs)} 個 merged PR，"
          f"{'JIRA ' + jira_project + '（' + str(len(set(jira_keys))) + ' 張單）' if jira_project else 'GitHub issues'}，"
          f"被接走的題目 {sum(len(v) for v in by_user.values())} 個", file=sys.stderr)
    if unmatched:
        # displayName 不拿來自動配對（會誤判），但印出來方便人眼認出是誰
        display = {j["reporter"]: j["reporter_name"] for j in jira.values() if j}
        print("  以下 JIRA reporter 有題目被別人接走，但對不上任何受評者的 GitHub login（需要的話在 users 裡填 jira 欄位）：",
              file=sys.stderr)
        for name, n in unmatched.most_common():
            shown = f"{name}（{display[name]}）" if display.get(name) and display[name] != name else name
            print(f"    {shown}：{n} 個", file=sys.stderr)
    return by_user


class PRCache:
    """一個 PR 的原始 API 回應（留言、reviews、commits、detail、files）。
    以搜尋結果的 updated_at 當版本：GitHub 在有新留言、review、commit、merge、關閉時都會更新它，
    沒變就整包重用、一個請求都不發。每個欄位是需要時才抓（lazy），所以受評者名單變了也只會補抓缺的部分。"""

    def __init__(self, repo, pr):
        self.repo, self.number = repo, pr["number"]
        self.path = os.path.join(CACHE_DIR, "pr", hashlib.sha1(f"{repo}#{pr['number']}".encode()).hexdigest() + ".json")
        self.updated_at = pr.get("updated_at")
        self.data, self.dirty = {}, False
        self.meta, self.stale = {k: pr.get(k) for k in PR_META}, True     # stale：檔案裡沒有這份基本資料，或已經變了
        if _cache_enabled and self.updated_at and os.path.exists(self.path):
            try:
                c = json.load(open(self.path))
                if c.get("updated_at") == self.updated_at:
                    self.data = c["data"]
                    old = c.get("pr") or {}
                    self.meta.update({k: old.get(k) for k in PR_SIZE})     # 搜尋結果沒有大小，沿用之前查到的
                    self.stale = old != self.meta or "repo" not in c
            except (ValueError, KeyError, OSError):
                pass

    def get(self, key, fetch):
        if key not in self.data:
            self.data[key] = fetch(); self.dirty = True
        return self.data[key]

    def save(self):
        _count(pr_fetched=1) if self.dirty else _count(pr_cached=1)
        detail = self.data.get("detail") or {}
        if self.meta["additions"] is None and detail.get("additions") is not None:
            self.meta.update({k: detail.get(k) for k in PR_SIZE}); self.stale = True
        if not (_cache_enabled and (self.dirty or self.stale) and self.updated_at):
            return
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w") as f:
                json.dump({"updated_at": self.updated_at, "repo": self.repo, "number": self.number, "pr": self.meta,
                           "data": self.data}, f)
            os.replace(tmp, self.path)
        except OSError:
            pass


PR_META_BATCH = 100     # 一個 GraphQL 請求查幾個 PR 的基本資料（只查欄位，一個請求約 1 點）
PR_SIZE = ("additions", "deletions", "changed_files")


def query_pr_meta(repo, numbers):
    """一次查一批 PR 的基本資料，回傳 {編號: pr_meta}。查太多逾時就對半拆，單一個還是不行就跳過。"""
    owner, name = repo.split("/")
    fields = " ".join(f"p{n}: pullRequest(number: {n}) {{ {PR_FIELDS} {PR_SIZE_FIELDS} }}" for n in numbers)
    try:
        got = graphql(f"query($o: String!, $n: String!) {{ repository(owner: $o, name: $n) {{ {fields} }} }}",
                      {"o": owner, "n": name}, partial=True, give_up=2).get("repository") or {}
    except RuntimeError as e:
        if len(numbers) == 1:
            print(f"  {repo}#{numbers[0]} 的基本資料查不到，略過（{e}）", file=sys.stderr)
            return {}
        mid = len(numbers) // 2
        return {**query_pr_meta(repo, numbers[:mid]), **query_pr_meta(repo, numbers[mid:])}
    return {n: pr_meta(got[f"p{n}"]) for n in numbers if got.get(f"p{n}")}


def fill_pr_meta(repo, files):
    """替快取檔案補上基本資料。files 是 {PR 編號: 檔案路徑}，回傳補了幾個。"""
    numbers = sorted(files)

    def run(batch):
        done = 0
        for n, meta in query_pr_meta(repo, batch).items():
            try:
                with open(files[n]) as f:
                    c = json.load(f)
                c.update(repo=repo, number=n, pr=meta)
                with open(files[n] + ".tmp", "w") as f:
                    json.dump(c, f)
                os.replace(files[n] + ".tmp", files[n])
                done += 1
            except (OSError, ValueError):
                pass
        return done

    with ThreadPoolExecutor(max_workers=4) as pool:
        return sum(pool.map(run, [numbers[i:i + PR_META_BATCH] for i in range(0, len(numbers), PR_META_BATCH)]))


def backfill_pr_meta():
    """替快取裡還沒有基本資料的 PR 補上作者、標題、大小。只查缺的，不重抓留言；中斷了再跑會接著補。"""
    todo, unknown, top = {}, [], {}
    print("找出快取裡缺基本資料的 PR ...", file=sys.stderr)
    for rel in _cache_files():
        if not rel.startswith("pr" + os.sep):
            continue
        try:
            with open(os.path.join(CACHE_DIR, rel)) as f:
                c = json.load(f)
            if (c.get("pr") or {}).get("additions") is not None and c.get("repo"):
                top[c["repo"]] = max(top.get(c["repo"], 0), c["number"])
                continue
            ref = (c["repo"], c["number"]) if c.get("repo") else _old_pr_ref(c["data"], os.path.basename(rel))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
        if ref:
            top[ref[0]] = max(top.get(ref[0], 0), ref[1])
            todo.setdefault(ref[0], {})[ref[1]] = os.path.join(CACHE_DIR, rel)
        else:
            unknown.append(rel)
    for rel, at in _trace_by_name(unknown, top).items():
        todo.setdefault(at["repo"], {})[at["number"]] = os.path.join(CACHE_DIR, rel)
        unknown.remove(rel)
    total = sum(map(len, todo.values()))
    print(f"  {total} 個 PR，約 {sum(-(-len(f) // PR_META_BATCH) for f in todo.values())} 個請求"
          + (f"；另外 {len(unknown)} 個舊檔案是空的，認不出是哪個 PR，略過" if unknown else ""), file=sys.stderr)
    for repo, files in sorted(todo.items()):
        print(f"  {repo}：補了 {fill_pr_meta(repo, files)}/{len(files)}", file=sys.stderr)


def _old_pr_ref(data, filename):
    """舊的 PR 檔案沒記是哪個 PR：從裡面的網址認，再用檔名（來源的雜湊）確認。認不出來回傳 None。"""
    for item in [data.get("detail") or {}] + [i for k in PR_LISTS for i in data.get(k) or []]:
        for v in item.values():
            m = re.match(r"https://(?:api\.github\.com/repos|github\.com)/([\w.-]+/[\w.-]+)/(?:pulls?|issues)/(\d+)\b", v) \
                if isinstance(v, str) else None
            if m and hashlib.sha1(f"{m.group(1)}#{m.group(2)}".encode()).hexdigest() + ".json" == filename:
                return m.group(1), int(m.group(2))
    return None


def repo_is_public(repos):
    """哪些 repo 是公開的。PR 以外的資料只替公開的 repo 收。查不到的當作非公開。"""
    parts = " ".join(f'r{i}: repository(owner: "{r.split("/")[0]}", name: "{r.split("/")[1]}") {{ isPrivate }}'
                     for i, r in enumerate(repos))
    got = graphql(f"query {{ {parts} }}", {}, partial=True, give_up=3)
    return {r for i, r in enumerate(repos) if (got.get(f"r{i}") or {}).get("isPrivate") is False}


def profile_names(users):
    """每個人 GitHub 個人頁上公開的名字，用來在 mailing list 和 wiki 上認人。"""
    names = {}
    for i in range(0, len(users), 100):
        batch = users[i:i + 100]
        got = graphql("query { " + " ".join(f'u{k}: user(login: "{u}") {{ name }}' for k, u in enumerate(batch)) + " }", {}, partial=True, give_up=3)
        names.update({u: [(got.get(f"u{k}") or {}).get("name")] for k, u in enumerate(batch)})
    return names


def jira_reporters(jira_names):
    """快取裡的 JIRA 單子上，名單上的人用的顯示名稱：[(login, 名字)]。帳號對得上才算，和出題的規則一樣。"""
    out = set()
    for path in glob.glob(os.path.join(CACHE_DIR, "jira", "*.json")):
        try:
            with open(path) as f:
                j = json.load(f)
        except (OSError, ValueError):
            continue
        if j and j["reporter"].lower() in jira_names and j.get("reporter_name"):
            out.add((jira_names[j["reporter"].lower()], j["reporter_name"]))
    return sorted(out)


# --- 出題的一筆資料：誰開的題目、被誰的 PR 做完 ---
def handed_off_row(source, iid, opener, opener_login, title, url, created, body, pr):
    return {"id": iid, "source": source, "title": title, "url": url, "opener": opener, "opener_login": opener_login,
            "created_at": created, "desc_len": len(body), "body": body if opener_login else None,   # 內文只存名單上的人開的
            "closed_by": {"number": pr["number"], "title": pr["title"], "url": pr["url"], "merged_at": pr["_merged_at"],
                          "author": (pr.get("author") or {}).get("login"), "author_association": pr.get("authorAssociation")}}


def analyze_repo(repo, users, since, until, jira_names=None, jira_project=None, jira_url=DEFAULT_JIRA_URL, store=None, names=None):
    """抓一群人在一個 repo 的活動，回傳 {user: 統計結果}。
    搜尋是分批合併查的，每個 PR 的留言只抓一次，再拆給有參與的人。
    commits 一律會抓（判斷關掉但有進 default branch 的 PR 要用）。
    jira_project：這個 repo 的題目在 JIRA 時的 project key；None 表示從 commit 訊息自動判斷，"" 表示強制不用 JIRA。
    store、names：只有確定公開的 repo 才給，把出題、發版和大家 commit 時用的名字留下來（見 community_sources.py）。"""
    users = list(users)
    user_set = set(users)
    print(f"\n== {repo}（{len(users)} 人）==", file=sys.stderr)
    t_repo, s_repo = time.time(), _snapshot()
    ensure_quota(repo)

    # 1. commits：整個 repo 區間內的 commit 列一次，再依作者分。
    #    同時記下訊息裡提到的 PR 編號（#123），給「關掉但其實有進 default branch」的 PR 判斷用。
    commits_by_user = Counter()
    closed_by_commit = {}   # PR 編號 → 提到它的 commit（區間內、default branch）
    print("下載 commits ...", file=sys.stderr)
    t0, s0 = time.time(), _snapshot()
    commits = list_commits(repo, since, until)
    for c in commits:
        login = (c.get("author") or {}).get("login")
        if login in user_set:
            commits_by_user[login] += 1
            if names is not None:
                names.setdefault(login, []).append(((c.get("commit") or {}).get("author") or {}).get("name"))
        for n in re.findall(r"(?<![\w/])#(\d+)(?!\d)", (c.get("commit") or {}).get("message") or ""):
            closed_by_commit.setdefault(int(n), c)
    print(f"  {_elapsed(t0, s0)}", file=sys.stderr)

    # 2. 參與的 PR：三種關係（開的、留言的、review 過的）各分批搜，合併去重。
    #    不用 involves:，那會把只是被 @ 提到或被指派的 PR 也撈進來。
    print("搜尋參與的 PR ...", file=sys.stderr)
    t0, s0 = time.time(), _snapshot()
    prs, n_queries = search_prs(repo, since, users)
    print(f"  {n_queries} 次搜尋，{len(prs)} 個 PR，{_elapsed(t0, s0)}", file=sys.stderr)

    # 2b. 出題：區間內所有 merged PR 關掉了誰開的題目。JIRA 專案從 commit 訊息自動判斷，設定檔可覆蓋
    if jira_project is None:
        jira_project = detect_jira_project(commits)
    print("搜尋出題被接走的 issue" + (f"（JIRA {jira_project}）" if jira_project else "") + " ...", file=sys.stderr)
    t0, s0 = time.time(), _snapshot()
    issues_by_user = collect_handed_off(repo, since, until, users, jira_names or {u.lower(): u for u in users},
                                        jira_project or None, jira_url, closed_by_commit, store)
    if store:
        try:
            sources.save_releases(store, repo, get(f"{API}/repos/{repo}/releases", {"per_page": 100})[0])
        except RuntimeError as e:
            store.note(f"releases:{repo}", "failed", why="這次沒抓到")
    print(f"  {_elapsed(t0, s0)}", file=sys.stderr)

    login = lambda r: (r.get("user") or {}).get("login")

    def is_sub(c, kind):
        """別人的留言算不算實質意見（判斷受評者是不是第一個留實質意見的人）。和受評者用同一套標準。"""
        return is_substantive(kind, c.get("body"))

    no_size = {}    # 快取裡還沒有改動大小的 PR → 檔案，最後一起批次查
    # 3. 每個 PR 抓一次留言，拆給每個有參與的人。回傳 {user: (mine, own_row, review_row, backport_kind)}
    def process_pr(pr):
        num, author = pr["number"], pr["author"]
        cache = PRCache(repo, pr)
        issue_c = cache.get("issue_comments", lambda: get_all(f"{API}/repos/{repo}/issues/{num}/comments")) \
            if pr["n_issue_comments"] else []
        reviews = cache.get("reviews", lambda: get_all(f"{API}/repos/{repo}/pulls/{num}/reviews"))
        # 行內留言一定隸屬於某個 review：有受評者 review 了別人的 PR，或受評者的 PR 被別人 review，才需要抓
        need_inline = any(login(r) in user_set and login(r) != author for r in reviews) or \
            (author in user_set and any(login(r) != author and not is_bot(login(r)) for r in reviews))
        review_c = cache.get("review_comments", lambda: get_all(f"{API}/repos/{repo}/pulls/{num}/comments")) \
            if need_inline else []

        # 誰在這個 PR 上有留言
        by_user = {}
        first_any = {}   # 每個人在這個 PR 上最早的一則留言，不受區間限制（判斷是不是 merge 之後才第一次出現）
        for kind, rows, tkey in (("issue_comment", issue_c, "created_at"),
                                 ("review_comment", review_c, "created_at"),
                                 ("review", reviews, "submitted_at")):
            for c in rows:
                u = login(c)
                if u in user_set and c.get(tkey) and (u not in first_any or c[tkey] < first_any[u]):
                    first_any[u] = c[tkey]
                if u not in user_set or not in_range(c.get(tkey), since, until):
                    continue
                by_user.setdefault(u, []).append({
                    "pr": num, "pr_title": pr["title"], "type": kind,
                    "review_state": c.get("state") if kind == "review" else None,
                    "date": c.get(tkey), "body": c.get("body") or "", "url": c.get("html_url"),
                    # 給 --dump 用：行內留言的檔案、行號、diff 片段
                    "path": c.get("path"), "line": c.get("line") or c.get("original_line"),
                    "hunk": c.get("diff_hunk") if kind == "review_comment" else None})

        out = {}
        backport = is_backport(pr["title"])

        # 有些專案（例如 YuniKorn）不是按 merge 按鈕，而是用工具把 commit 推上 default branch，
        # PR 被 commit 訊息裡的 "Closes #N" 自動關掉，GitHub 上狀態是 closed 而不是 merged。
        # 這種 PR 的 closed 事件會帶 commit_id，視同 merged。只對有人參與的 closed 未 merge PR 查一次。
        pr = dict(pr)
        if pr["state"] == "closed" and not pr["merged_at"] and \
                (author in user_set or any(u != author for u in by_user)):
            c = closed_by_commit.get(num)
            if c:
                # 區間內 default branch 上有 commit 提到這個 PR 編號
                pr["merged_at"] = ((c.get("commit") or {}).get("committer") or {}).get("date")
                pr["merged_by"] = (c.get("committer") or {}).get("login")
                pr["merged_via_commit"] = True
            else:
                # 沒有的話看 PR 的 closed 事件是否帶 commit_id（被 commit 訊息裡的 Closes #N 自動關掉）
                events = cache.get("events", lambda: get_all(f"{API}/repos/{repo}/issues/{num}/events"))
                closed = [e for e in events if e.get("event") == "closed" and e.get("commit_id")]
                if closed:
                    pr["merged_at"] = closed[-1].get("created_at")
                    pr["merged_by"] = (closed[-1].get("actor") or {}).get("login")
                    pr["merged_via_commit"] = True

        # 給 --dump 用：每則留言帶上所屬 PR 的作者、身分、狀態
        meta = {"pr_author": author, "pr_assoc": pr.get("author_association"), "pr_merged": pr["merged_at"],
                "pr_state": pr["state"], "pr_url": pr["url"]}
        for cs in by_user.values():
            for c in cs:
                c.update(meta)

        # 3a. review 別人的 PR
        for u, mine in by_user.items():
            if u == author:
                continue
            if backport:
                out[u] = (mine, None, None, "review", None); continue
            # 實質意見：非 nit 的行內留言，或 40 字以上的結論。只有 nit 或沒文字的 request changes 不算，
            # 所以也不會觸發 first_reviewer / acted_on
            substantive = [c for c in mine if is_substantive(c["type"], c["body"])]
            acted = first_rv = False
            if substantive:
                first = min(c["date"] for c in substantive)
                pr_commits = cache.get("commits", lambda: get_all(f"{API}/repos/{repo}/pulls/{num}/commits"))
                acted =any((c["commit"]["committer"]["date"] or "") > first for c in pr_commits)
                others_first = [c.get("created_at") or c.get("submitted_at")
                                for kind, rows in (("review_comment", review_c), ("review", reviews))
                                for c in rows
                                if login(c) not in (u, author) and not is_bot(login(c)) and is_sub(c, kind)]
                first_rv = not others_first or first < min(others_first)
            # 事後審查：本人在這個 PR 上最早的留言就已經晚於 merge 時間。merge 前留過言、merge 後又補幾句的不算
            post = bool(pr["merged_at"]) and first_any.get(u, "") > pr["merged_at"]
            out[u] = (mine, None, review_score(pr, mine, acted, first_rv, post), None, None)

        # 3b. 受評者自己開的 PR
        if author in user_set:
            mine = by_user.get(author, [])
            # 給 --dump 用：本人開的 PR 一律帶出描述，即使自己沒在上面留言、或不計分
            own_meta = {"pr": num, "pr_title": pr["title"], "pr_url": pr["url"], "pr_body": pr.get("body") or "",
                        "created_at": pr["created_at"], "pr_author": author, "pr_assoc": pr.get("author_association"),
                        "pr_merged": pr["merged_at"], "pr_state": pr["state"]}
            if backport:
                out[author] = (mine, None, None, "own", own_meta)
            elif not in_range(own_pr_date(pr), since, until):
                out[author] = (mine, None, None, None, own_meta)
            else:
                detail = cache.get("detail", lambda: get(f"{API}/repos/{repo}/pulls/{num}")[0])
                files = cache.get("files", lambda: get_all(f"{API}/repos/{repo}/pulls/{num}/files"))
                kinds = Counter(classify(f["filename"]) for f in files)
                others = lambda rows: [r for r in rows if login(r) != author and not is_bot(login(r))]
                reviewers = Counter(r["user"]["login"] for r in others(reviews))
                merged_at = detail.get("merged_at") or pr["merged_at"]
                row = {
                    "number": num, "title": pr["title"], "url": pr["url"],
                    "state": detail.get("state") or pr["state"],
                    "created_at": pr["created_at"], "merged_at": merged_at,
                    "merged_by": (detail.get("merged_by") or {}).get("login") or pr.get("merged_by"),
                    "merged_via_commit": pr.get("merged_via_commit", False),
                    "hours_to_merge": round(hours_between(pr["created_at"], merged_at), 1) if merged_at else None,
                    "additions": detail.get("additions"), "deletions": detail.get("deletions"),
                    "changed_files": detail.get("changed_files"),
                    "files_prod": kinds["prod"], "files_test": kinds["test"],
                    "files_docs": kinds["docs"], "files_ci": kinds["ci"], "files_config": kinds["config"],
                    "issue_comments": len(others(issue_c)), "review_comments": len(others(review_c)),
                    "reviews": len(others(reviews)), "reviewers": sorted(reviewers),
                    "max_review_rounds": max(reviewers.values(), default=0),
                }
                score(row)
                out[author] = (mine, row, None, None, own_meta)
        cache.save()
        if cache.meta["additions"] is None:
            no_size[num] = cache.path
        return out

    per_user = {u: {"comments": [], "scored": [], "reviewed": [], "own_prs": [], "backports": Counter()} for u in users}
    print(f"下載 {len(prs)} 個 PR 的留言（{WORKERS} 個 thread）...", file=sys.stderr)
    t0, s0 = time.time(), _snapshot()
    pool = ThreadPoolExecutor(max_workers=WORKERS)
    try:
        futures = [pool.submit(process_pr, pr) for pr in prs]
        for n, fut in enumerate(as_completed(futures), 1):
            for u, (mine, row, rv, bp, own_meta) in fut.result().items():
                d = per_user[u]
                d["comments"].extend(mine)
                if own_meta: d["own_prs"].append(own_meta)
                if bp: d["backports"][bp] += 1
                if row: d["scored"].append(row)
                if rv: d["reviewed"].append(rv)
            if n % 100 == 0 or n == len(prs):
                print(f"  {n}/{len(prs)}", file=sys.stderr)
    except KeyboardInterrupt:
        pool.shutdown(wait=False, cancel_futures=True)
        sys.exit("\n已中斷。")
    pool.shutdown()
    print(f"  {_elapsed(t0, s0)}", file=sys.stderr)
    if no_size and _cache_enabled:
        print(f"  補 {len(no_size)} 個 PR 的改動大小：補了 {fill_pr_meta(repo, no_size)} 個", file=sys.stderr)
    print(f"{repo} 合計 {_elapsed(t_repo, s_repo)}", file=sys.stderr)

    results = {}
    for u in users:
        d = per_user[u]
        scored, reviewed, comments = d["scored"], d["reviewed"], d["comments"]
        for r in scored: r["repo"] = repo
        for r in reviewed: r["repo"] = repo
        for c in comments: c["repo"] = repo
        for o in d["own_prs"]: o["repo"] = repo
        scored.sort(key=lambda x: -x["score"])
        reviewed.sort(key=lambda x: -x["score"])
        # 出題：同一個 PR 本人已拿到 mentored（出題又帶人到 merge）就不重複給，否則一個 PR 會變 10 分以上
        issues = issues_by_user.get(u, [])
        mentored_prs = {r["number"] for r in reviewed if r["mentored"]}
        for r in issues:
            r["repo"] = repo
            if r["pr_number"] in mentored_prs and r["counted"]:
                r["counted"] = 0.0; r["score_reasons"].append("mentored_same_pr")
        issues.sort(key=lambda x: (-x["counted"], -x["score"]))
        by_type = Counter(c["type"] for c in comments)
        results[u] = {
            "user": u, "repo": repo, "since": since, "until": until,
            "commits": commits_by_user[u], "scored": scored, "reviewed": reviewed, "comments": comments,
            "issues": issues,
            "comment_prs": len({c["pr"] for c in comments}),
            "issue_comments": by_type["issue_comment"], "review_comments": by_type["review_comment"],
            "reviews": by_type["review"], "comments_total": len(comments),
            "backport_own": d["backports"]["own"], "backport_review": d["backports"]["review"],
            "reviewed_newcomer": sum(1 for r in reviewed if r["author_association"] in NEWCOMER),
            "reviewed_acted": sum(1 for r in reviewed if r["acted_on"]),
            "reviewed_first": sum(1 for r in reviewed if r["first_reviewer"]),
            "reviewed_noncommitter": sum(1 for r in reviewed if r["author_association"] in NON_COMMITTER),
            "mentored": sum(1 for r in reviewed if r["mentored"]),
            "reviewed_post_merge": sum(1 for r in reviewed if r["post_merge"]),
            "own_prs": d["own_prs"],
        }
    return results


def quality(rows, what, n, baseline):
    """回傳 (數值, 說明文字)。rows 已依分數由高到低排序。
    不足 n 個時缺的名額用 baseline 補；完全沒有樣本就是 0，不能比有做事的人高。"""
    if not rows:
        return 0.0, f"+0.00（沒有{what.strip()}）"
    top = [r["score"] for r in rows[:n]]
    if len(top) >= n:
        v = sum(top) / n
        return v, f"{v:+.2f}（{what}分數最高的 {n} 個平均）"
    v = (sum(top) + baseline * (n - len(top))) / n
    return v, f"{v:+.2f}（樣本 {len(top)}/{n}，其餘以基準 {baseline:.1f} 補）"


def median(xs, default):
    xs = sorted(xs)
    if not xs:
        return default
    m = len(xs) // 2
    return xs[m] if len(xs) % 2 else (xs[m - 1] + xs[m]) / 2


def metrics(scored, reviewed, stats, baselines=(BASELINE_PR_DEFAULT, BASELINE_REVIEW_DEFAULT), issues=None):
    """從 PR 清單和統計數字算出各分數，單 repo 和跨 repo 合併都用這個。"""
    issues = issues if issues is not None else stats.get("issues", [])
    pr_q, pr_q_text = quality(scored, "PR ", QUALITY_TOP_N_PR, baselines[0])
    rv_depth, rv_depth_text = quality(reviewed, "review ", QUALITY_TOP_N_REVIEW, baselines[1])
    n_sub = sum(1 for r in reviewed if r["substantive"])
    n_ment = sum(1 for r in reviewed if r["mentored"])
    breadth = (REVIEW_BREADTH["substantive_log"] * math.log2(1 + n_sub)
               + REVIEW_BREADTH["mentored_log"] * math.log2(1 + n_ment))
    rv_q = rv_depth + breadth
    rv_q_text = (f"{rv_q:+.2f}　深度 {rv_depth_text}；"
                 f"廣度 {breadth:+.2f}（實質 review {n_sub} 個、帶非 committer {n_ment} 個）")
    q_total, q_text = pr_q + rv_q, f"{pr_q + rv_q:+.2f}"
    imp_total = round(sum(r["counted"] for r in scored if r["important"]), 2)
    gen_total = round(sum(r["counted"] for r in scored if not r["important"]), 2)
    pr_total = round(imp_total + gen_total, 2)
    rv_total = round(sum(r["score"] for r in reviewed), 2)
    iss_total = round(sum(r["counted"] for r in issues), 2)
    merged = sum(1 for r in scored if r["merged_at"])
    return {
        "pr_total": pr_total, "imp_total": imp_total, "gen_total": gen_total,
        "rv_total": rv_total, "iss_total": iss_total,
        "n_issues": sum(1 for r in issues if r["counted"]),
        "n_issues_all": len(issues),
        "n_issues_nc": sum(1 for r in issues if r["counted"] and r["pr_assoc"] in NON_COMMITTER),
        "n_issues_member": sum(1 for r in issues if r["counted"] and r.get("taker_member")),
        "total": round(rv_total + iss_total + imp_total + gen_total, 2),
        "pr_q": pr_q, "pr_q_text": pr_q_text, "rv_q": rv_q, "rv_q_text": rv_q_text,
        "rv_depth": rv_depth, "rv_breadth": breadth,
        "q_total": q_total, "q_text": q_text,
        "n_pr": len(scored), "n_merged": merged, "n_reviewed": len(reviewed),
        "n_important": sum(1 for r in scored if r["important"] and r["merged_at"]),
        "n_open": sum(1 for r in scored if r["pr_state"] == "open"),
        "best_pr": scored[0] if scored else None,
        "best_review": reviewed[0] if reviewed else None,
        "deep_reviews": sum(1 for r in reviewed if r["review_comments"] >= DEEP_REVIEW_INLINE),
        # 事後審查另外算：深度比例要看 merge 前就參與的 review，不要被事後留言灌大分母
        "n_post_merge": sum(1 for r in reviewed if r["post_merge"]),
        "n_pre_merge": sum(1 for r in reviewed if not r["post_merge"]),
        "deep_pre_merge": sum(1 for r in reviewed
                              if not r["post_merge"] and r["review_comments"] >= DEEP_REVIEW_INLINE),
        "inline_per_pr": (stats["review_comments"] / len(reviewed)) if reviewed else 0.0,
    }


def summary_lines(scored, reviewed, stats, m, title, show_repo=False, issues=None):
    issues = issues if issues is not None else stats.get("issues", [])
    lines = [
        f"{title}", "",
        f"總分：{m['total']:+.2f}",
        f"- Review 別人的 PR：{m['rv_total']:+.2f}（{m['n_reviewed']} 個加總）",
        f"- 出題被接走：{m['iss_total']:+.2f}（本人開的 issue 被別人的 PR 關掉且 merge，計分 {m['n_issues']} 個，"
        f"其中非 committer 接走 {m['n_issues_nc']} 個、受評者（社群成員）接走 {m['n_issues_member']} 個；"
        f"每個 +{ISSUE_WEIGHTS['handed_off']:g}，非 committer 再 +{ISSUE_WEIGHTS['noncommitter']:g}）",
        f"- 重要 PR：{m['imp_total']:+.2f}（重要性 ≥ {IMPORTANT_PR_MIN:g} 的 PR，已 merge {m['n_important']} 個）",
        f"- 一般 PR：{m['gen_total']:+.2f}（乘 {PR_BUCKET_FACTOR['general']:g}；未 merge 再乘 {PR_STATE_FACTOR['open']:g}，關掉不計）", "",
        f"品質分：{m['q_text']}",
        f"- 自己開的 PR：{m['pr_q_text']}",
        f"- Review 別人的 PR：{m['rv_q_text']}", "",
        f"- Commits：{stats['commits']}",
        f"- 自己開的 PR：{m['n_pr']}（已 merge：{m['n_merged']}，其中重要 {m['n_important']}；還開著：{m['n_open']}）"
        + (f"，最佳 PR：{m['best_pr']['score']:+g}（#{m['best_pr']['number']} {m['best_pr']['title']}）" if m["best_pr"] else ""),
        f"- 有留言的 PR 數：{stats['comment_prs']}",
        f"- 一般留言（issue comment）：{stats['issue_comments']}",
        f"- Review 行內留言：{stats['review_comments']}",
        f"- Review 結論（approve / request changes / comment）：{stats['reviews']}",
        f"- 留言總數：{stats['comments_total']}",
        f"- Backport PR（不計分）：自己開的 {stats['backport_own']} 個、review 過的 {stats['backport_review']} 個",
        f"- Review 過的非 committer PR：{stats['reviewed_noncommitter']} 個（其中第一次貢獻者 {stats['reviewed_newcomer']} 個）",
        f"- 帶非 committer（留 {MENTOR_MIN_INLINE} 則以上非 nit 行內意見、最後 merge）：{stats['mentored']} 個",
        f"- Review 後 PR 有更新（review 起作用）：{stats['reviewed_acted']} 個",
        f"- 第一個留實質意見的 PR：{stats['reviewed_first']} 個",
        f"- 深度 review（行內 {DEEP_REVIEW_INLINE} 則以上，每個 +{REVIEW_WEIGHTS['deep_review']:g}）：{m['deep_reviews']} 個"
        + (f"，最佳 review：{m['best_review']['score']:+.1f}（#{m['best_review']['number']} {m['best_review']['title']}）" if m["best_review"] else ""),
        f"- 事後審查（merge 之後才第一次留言，分數照算但不算帶非 committer、另外列）：{m['n_post_merge']} 個；"
        f"merge 前就參與的 review：{m['n_pre_merge']} 個，其中深度 review {m['deep_pre_merge']} 個",
    ]
    tag = (lambda r: f"{r['repo']} " if show_repo else "")
    if scored:
        lines += ["", "自己開的 PR 評分（由高到低；[重要性 → 計入總分]）", ""]
        for r in scored:
            kind = "重要" if r["important"] else "一般"
            st = {"merged": "、commit 進 default branch" if r.get("merged_via_commit") else "",
                  "open": "、未 merge", "closed": "、已關閉"}[r["pr_state"]]
            lines.append(f"- [{r['score']:+g} → {r['counted']:+g} {kind}{st}] {tag(r)}#{r['number']} {r['title']}"
                         f"　（{', '.join(r['score_reasons']) or '無加減分'}）")
    # merge 前就參與的 review 和事後審查分兩段列，各自由高到低
    for head, part in (("Review 過的 PR 評分（由高到低）", [r for r in reviewed if not r["post_merge"]]),
                       ("事後審查的 PR 評分（merge 之後才第一次留言；由高到低）", [r for r in reviewed if r["post_merge"]])):
        if not part:
            continue
        lines += ["", head, ""]
        for r in part:
            detail = (f"行內 {r['review_comments']}（實質 {r.get('inline_substantive', 0)}）、一般 {r['issue_comments']}、結論 {r['reviews']}"
                      + (f"、{', '.join(r['score_reasons'])}" if r["score_reasons"] else ""))
            lines.append(f"- [{r['score']:+.2f}] {tag(r)}#{r['number']} {r['title']}　（{detail}）")
    if issues:
        lines += ["", "出題被接走的 issue（由高到低；[分數 → 計入總分]）", ""]
        for r in issues:
            who = f"{r['pr_author']}（{r['pr_assoc']}{'、社群成員' if r.get('taker_member') else ''}）"
            lines.append(f"- [{r['score']:+g} → {r['counted']:+g}] {tag(r)}{r['id']} {r['title']}　"
                         f"（{who}的 #{r['pr_number']} 接走；{', '.join(r['score_reasons'])}）")
    return lines


STAT_KEYS = ("commits", "comment_prs", "issue_comments", "review_comments", "reviews",
             "comments_total", "backport_own", "backport_review", "reviewed_newcomer", "reviewed_acted",
             "reviewed_first", "reviewed_noncommitter", "mentored", "reviewed_post_merge")


def combine(results):
    """把同一個人在多個 repo 的結果合併：數量分相加，品質分把所有 PR 放在一起取前 N。"""
    scored = sorted((r for res in results for r in res["scored"]), key=lambda x: -x["score"])
    reviewed = sorted((r for res in results for r in res["reviewed"]), key=lambda x: -x["score"])
    stats = {k: sum(res[k] for res in results) for k in STAT_KEYS}
    stats["issues"] = sorted((r for res in results for r in res.get("issues", [])),
                             key=lambda x: (-x["counted"], -x["score"]))
    return scored, reviewed, stats


DUMP_HUNK_LINES = 8   # --dump 時每則行內留言附上 diff 片段的最後幾行（看留言針對的程式碼）


def dump_user(path, user, repos, results, scored, reviewed, stats, m, since, until):
    """把一個人的評分明細和區間內所有留言全文寫成一個 markdown 檔，給人或 LLM 看他在 PR 上的討論內容。
    留言依 PR 分段（PR 依第一則留言的時間排序）、段內依時間排序；每段標明 PR 作者與身分、merge 狀態、該 PR 的計分。
    本人開的 PR 一律列出（即使自己沒留言），並附上 PR 描述全文。"""
    comments = [c for res in results for c in res["comments"]]
    own = {(r["repo"], r["number"]): r for r in scored}
    rv = {(r["repo"], r["number"]): r for r in reviewed}
    lines = [f"# {user}", f"區間：{since} ~ {until}；repo：{', '.join(repos)}", ""]
    lines += summary_lines(scored, reviewed, stats, m, "## 評分", show_repo=len(results) > 1)

    own_prs = {(o["repo"], o["pr"]): o for res in results for o in res.get("own_prs", [])}
    by_pr = {key: [] for key in own_prs}
    for c in comments:
        by_pr.setdefault((c["repo"], c["pr"]), []).append(c)
    n_short = sum(1 for c in comments if c["type"] != "review" and is_nit(c["body"]))
    lines += ["", "## 留言全文", "",
              f"{len(by_pr)} 個 PR（其中本人開的 {len(own_prs)} 個，附 PR 描述）、{len(comments)} 則留言"
              f"（行內 {stats['review_comments']}、一般 {stats['issue_comments']}、"
              f"review 結論 {stats['reviews']}；短留言或只挑格式的 nit {n_short} 則，標 [nit]）。"
              f"行內留言附上 diff 片段的最後 {DUMP_HUNK_LINES} 行。", ""]

    def first_seen(key):
        cs = by_pr[key]
        if cs:
            return min(c["date"] or "" for c in cs)
        return own_prs[key]["created_at"] or ""

    for (repo, num) in sorted(by_pr, key=first_seen):
        cs = by_pr[(repo, num)]
        cs.sort(key=lambda c: c["date"] or "")
        c0 = cs[0] if cs else own_prs[(repo, num)]
        who = "本人開的 PR" if c0["pr_author"] == user else f"作者 {c0['pr_author']}（{c0['pr_assoc'] or 'NONE'}）"
        state = "已 merge" if c0["pr_merged"] else ("還開著" if c0["pr_state"] == "open" else "已關閉")
        if (repo, num) in rv:
            r = rv[(repo, num)]
            sc = f"review 分 {r['score']:+.2f}" + (f"（{', '.join(r['score_reasons'])}）" if r["score_reasons"] else "")
        elif (repo, num) in own:
            r = own[(repo, num)]
            sc = f"重要性 {r['score']:+g} → 計入 {r['counted']:+g}（{', '.join(r['score_reasons']) or '無加減分'}）"
        elif is_backport(c0["pr_title"]):
            sc = "backport，不計分"
        else:
            sc = "不計分"
        lines += [f"### {repo}#{num} {c0['pr_title']}", c0["pr_url"], f"{who}；{state}；{sc}", ""]
        if (repo, num) in own_prs:
            o = own_prs[(repo, num)]
            desc = o["pr_body"].replace("\r\n", "\n").strip()
            when = (o["created_at"] or "")[:16].replace("T", " ")
            if desc:
                lines.append(f"- {when} [PR 描述]（{len(desc)} 字）")
                lines += ["  " + l for l in desc.splitlines()]
            else:
                lines.append(f"- {when} [PR 描述]（無文字）")
            lines.append("")
        for c in cs:
            when = (c["date"] or "")[:16].replace("T", " ")
            body = c["body"].replace("\r\n", "\n").strip()
            if c["type"] == "review":
                label = f"review {c['review_state'] or ''}".strip()
                if not body:
                    after = "] [merge 後" if c["pr_author"] != user and c["pr_merged"] and (c["date"] or "") > c["pr_merged"] else ""
                    lines.append(f"- {when} [{label}{after}]（無文字）")
                    continue
            elif c["type"] == "review_comment":
                label = f"行內 {c['path']}" + (f":{c['line']}" if c["line"] else "")
            else:
                label = "一般留言"
            if c["type"] != "review" and is_nit(body):
                label += "] [nit"
            if c["pr_author"] != user and c["pr_merged"] and (c["date"] or "") > c["pr_merged"]:
                label += "] [merge 後"
            lines.append(f"- {when} [{label}]")
            if c.get("hunk"):
                lines.append("  ```diff")
                lines += ["  " + l for l in c["hunk"].splitlines()[-DUMP_HUNK_LINES:]]
                lines.append("  ```")
            lines += ["  " + l for l in body.splitlines()]
            lines.append("")
        lines.append("")
    issues = stats.get("issues", [])
    if issues:
        lines += ["", "## 出題被接走的 issue 全文", "",
                  f"{len(issues)} 個本人開的 issue / JIRA，區間內被別人的 PR 關掉且 merge。附上題目描述全文，可以看出題的難度和寫得多清楚。", ""]
        for r in issues:
            who = f"{r['pr_author']}（{r['pr_assoc']}{'、社群成員' if r.get('taker_member') else ''}）"
            lines += [f"### {r['repo']} {r['id']} {r['title']}", r["url"],
                      f"{who}的 {r['pr_url']} 接走，{(r['merged_at'] or '')[:10]} merge；"
                      f"分數 {r['score']:+g} → 計入 {r['counted']:+g}（{', '.join(r['score_reasons'])}）", ""]
            body = (r.get("body") or "").replace("\r\n", "\n").strip()
            if body:
                lines.append(f"- [題目描述]（{len(body)} 字）")
                lines += ["  " + l for l in body.splitlines()]
            else:
                lines.append("- [題目描述]（無文字）")
            lines += ["", ""]
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def fmt(v, digits=2):
    return f"{v:+.{digits}f}"


def best_pr(m):
    b = m["best_pr"]
    return f"{b['score']:+g}（#{b['number']}）" if b else "無"


def best_review(m):
    b = m["best_review"]
    return f"{b['score']:+.1f}（#{b['number']}，行內 {b['review_comments']}）" if b else "無"


def main():
    global _cache_enabled, CACHE_DIR, TOKEN
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", help="JSON 設定檔的路徑或 http(s) 網址，多個人 × 多個 repo")
    ap.add_argument("--repo", help="單人模式：owner/repo 或 https://github.com/owner/repo")
    ap.add_argument("--user", help="單人模式：GitHub 帳號")
    ap.add_argument("--since", help="YYYY-MM-DD，預設為 60 天前（--config 內的設定優先）")
    ap.add_argument("--until", help="YYYY-MM-DD，預設為今天")
    ap.add_argument("--detail", action="store_true", help="總表之後再印每個人的明細（預設只印總表）")
    ap.add_argument("--format", choices=["text", "markdown"], default="text",
                    help="輸出格式：text（預設，terminal 好讀）或 markdown")
    ap.add_argument("--dump", metavar="DIR",
                    help="另外替每個人寫一個 DIR/<帳號>.md：評分明細、區間內所有留言全文（含行內留言的 diff 片段）、本人開的 PR 的描述")
    ap.add_argument("--no-cache", action="store_true", help="不使用快取（ETag 和每個 PR 的原始資料都不用）")
    ap.add_argument("--cache-dir", help="快取目錄，預設 ~/.cache/gh_activity")
    ap.add_argument("--cache-repo", metavar="OWNER/REPO",
                    help=f"快取備份放在哪個 GitHub repo 的 Release（tag: cache），預設 {CACHE_REPO}。也可用環境變數 GH_ACTIVITY_CACHE_REPO")
    ap.add_argument("--cache-pull", action="store_true", help="開跑前先從 --cache-repo 下載快取，和本機的合併")
    ap.add_argument("--cache-push", action="store_true", help="抓完資料後把快取上傳到 --cache-repo（只上傳確定公開的部分）")
    ap.add_argument("--backfill", action="store_true", help="替快取裡舊的 PR 補上作者、標題、大小，跑一次就好")
    ap.add_argument("--sources-only", action="store_true",
                    help="搭配 --config：只抓提案、mailing list 這些 PR 以外的來源，不重跑評比（上次沒抓到時補抓用）")
    a = ap.parse_args()
    _cache_enabled = not a.no_cache
    if a.cache_dir:
        CACHE_DIR = a.cache_dir
    if _cache_enabled:
        try:
            os.makedirs(CACHE_DIR, exist_ok=True)
            probe = os.path.join(CACHE_DIR, ".write_test")
            open(probe, "w").close(); os.remove(probe)
        except OSError as e:
            print(f"警告：快取目錄 {CACHE_DIR} 無法寫入（{e.strerror}），這次不使用快取", file=sys.stderr)
            _cache_enabled = False

    cache_repo = None
    if a.cache_pull or a.cache_push:
        if not _cache_enabled:
            sys.exit("--cache-pull / --cache-push 不能和 --no-cache 一起用（或快取目錄無法寫入）")
        cache_repo = normalize_repo(a.cache_repo or os.environ.get("GH_ACTIVITY_CACHE_REPO") or CACHE_REPO)
        if a.cache_pull:
            cache_pull(cache_repo)
        if not (a.config or a.repo or a.user or a.backfill):
            # 沒給評比對象：只做快取的拉 / 推就結束
            if a.cache_push:
                cache_push(cache_repo)
            return

    TOKEN = TOKEN or gh_token()
    if not TOKEN:
        sys.exit("還沒登入 GitHub，每小時只有 60 次額度，跑不完。請先執行一次 gh auth login（或 export GITHUB_TOKEN=...）。")
    if a.backfill:
        if not _cache_enabled:
            sys.exit("--backfill 不能和 --no-cache 一起用")
        backfill_pr_meta()
        if not (a.config or a.repo or a.user):
            if a.cache_push:
                cache_push(cache_repo)
            return

    jira_cfg, jira_url, extra_lists = {}, DEFAULT_JIRA_URL, []
    if a.config:
        cfg = load_config(a.config)
        since, until = cfg.get("since") or a.since, cfg.get("until") or a.until
        # 每個人可以是 "login" 或 {"user": "login", "jira": "JIRA 帳號"}（JIRA 帳號和 GitHub 不同時才要填）
        person = lambda u: {"user": u, "jira": None} if isinstance(u, str) else {"user": u["user"], "jira": u.get("jira")}
        if "users" in cfg:
            # 新格式：每個人都查全部 repo
            repos = [normalize_repo(r) for r in cfg["repos"]]
            people = [dict(person(u), repos=repos) for u in cfg["users"]]
        else:
            # 舊格式：每個人各自列 repo
            people = [dict(person(p), repos=[normalize_repo(r) for r in p["repos"]]) for p in cfg["people"]]
        # 哪些 repo 的題目在 JIRA：{"apache/kafka": "KAFKA"}；值給 null 或 "" 表示強制不用 JIRA。沒列的自動判斷
        jira_cfg = {normalize_repo(r): (k or "") for r, k in (cfg.get("jira") or {}).items()}
        extra_lists = cfg.get("lists") or []
        jira_url = (cfg.get("jira_url") or DEFAULT_JIRA_URL).rstrip("/")
    elif a.repo and a.user:
        people = [{"user": a.user, "jira": None, "repos": [normalize_repo(a.repo)]}]
        since, until = a.since, a.until
    else:
        ap.error("請給 --config，或同時給 --repo 與 --user")
    # JIRA 帳號 → GitHub login：預設兩者相同（不分大小寫），設定檔有填 jira 的用填的
    jira_names = {}
    for p in people:
        jira_names[p["user"].lower()] = p["user"]
        if p["jira"]:
            jira_names[p["jira"].lower()] = p["user"]
    today = datetime.now(timezone.utc).date()
    until = until or today.isoformat()
    since = since or (today - timedelta(days=DEFAULT_DAYS)).isoformat()

    # 反轉成 repo → 要查的人，一個 repo 只跑一次
    repo_users = {}
    for p in people:
        for repo in p["repos"]:
            repo_users.setdefault(repo, []).append(p["user"])

    # PR 以外的來源只在 --config 模式收，存進快取給人看，不影響分數。只收確定公開的 repo
    store, names, public = None, {}, set()
    if a.config and _cache_enabled:
        try:
            public = repo_is_public(list(repo_users))
            names = profile_names([p["user"] for p in people])
            store = sources.Store(CACHE_DIR)
        except RuntimeError as e:
            print(f"問不到哪些 repo 是公開的，這次不收 PR 以外的資料（{e}）", file=sys.stderr)

    def collect_sources():
        if store:
            print("\n抓 PR 以外的公開貢獻（抓不到的會跳過）...", file=sys.stderr)
            t0 = time.time()
            old = store.coverage.get("people") or {}
            who = sources.People({u: ns + old.get(u, []) for u, ns in names.items()})
            who.learn(jira_reporters(jira_names))
            try:
                sources.collect(store, who, sorted(public), since, until, extra_lists,
                                sys.maxsize if a.sources_only else sources.MAIL_TEXT_MAX)
            except Exception as e:      # 這一段只是附加資料，壞了也不能賠掉前面跑好的評比
                print(f"  PR 以外的資料沒收完（{type(e).__name__}: {e}）", file=sys.stderr)
            print(f"  {time.time() - t0:.1f}s", file=sys.stderr)

    if a.sources_only:
        if not store:
            sys.exit("--sources-only 要搭配 --config，而且不能和 --no-cache 一起用")
        collect_sources()
        if a.cache_push:
            cache_push(cache_repo)
        return

    first = next((r for r, us in repo_users.items() if len(us) >= 2), None)
    if first:
        verify_or_semantics(first, since, repo_users[first])

    # 逐 repo 抓。commit 清單一律要抓（判斷「關掉但有進 default branch」的 PR 要用）
    t_all, s_all = time.time(), _snapshot()
    results_by_user = {p["user"]: [] for p in people}
    skipped = {}
    for repo, users in repo_users.items():
        try:
            for u, res in analyze_repo(repo, users, since, until,
                                       jira_names=jira_names, jira_project=jira_cfg.get(repo), jira_url=jira_url,
                                       store=store if repo in public else None, names=names if repo in public else None).items():
                results_by_user[u].append(res)
        except RepoInaccessible as e:
            print(f"  跳過：{e}", file=sys.stderr)
            skipped[repo] = users
    for repo in skipped:
        repo_users.pop(repo)
    print(f"\n全部 {len(repo_users)} 個 repo 合計 {_elapsed(t_all, s_all)}\n", file=sys.stderr)
    collect_sources()
    if a.cache_push:
        cache_push(cache_repo)

    fetched = []
    for p in people:
        results = results_by_user[p["user"]]
        p["skipped"] = [r for r, us in skipped.items() if p["user"] in us]
        if results:
            fetched.append((p, results))
        else:
            print(f"  {p['user']} 沒有任何可存取的 repo，略過", file=sys.stderr)

    # 品質分的基準值：多人模式用全體受評者的中位數，單人模式用固定值
    if len(fetched) > 1:
        all_pr = [r["score"] for _, results in fetched for res in results for r in res["scored"]]
        all_rv = [r["score"] for _, results in fetched for res in results for r in res["reviewed"]]
        baselines = (median(all_pr, BASELINE_PR_DEFAULT), median(all_rv, BASELINE_REVIEW_DEFAULT))
    else:
        baselines = (BASELINE_PR_DEFAULT, BASELINE_REVIEW_DEFAULT)

    rows = []   # (person, combined metrics, per-repo results, ...)
    for p, results in fetched:
        scored, reviewed, stats = combine(results)
        m = metrics(scored, reviewed, stats, baselines)
        per_repo = {r["repo"]: metrics(r["scored"], r["reviewed"], r, baselines)["total"] for r in results}
        m["main_repo"] = max(per_repo, key=per_repo.get)
        m["main_repo_total"] = per_repo[m["main_repo"]]
        if m["main_repo_total"] <= 0:
            m["main_repo"] = None   # 完全沒活動，不要顯示成第一個 repo
        rows.append((p, m, results, scored, reviewed, stats))

    if a.dump:
        os.makedirs(a.dump, exist_ok=True)
        for p, m, results, scored, reviewed, stats in rows:
            dump_user(os.path.join(a.dump, f"{p['user']}.md"), p["user"], p["repos"],
                      results, scored, reviewed, stats, m, since, until)
        print(f"已替 {len(rows)} 個人各寫一個留言全文檔到 {a.dump}/<帳號>.md", file=sys.stderr)

    # 單人單 repo：維持原本的輸出格式
    if len(rows) == 1 and len(rows[0][2]) == 1:
        p, m, results, scored, reviewed, stats = rows[0]
        lines = summary_lines(scored, reviewed, stats, m,
                              f"# {p['user']} @ {results[0]['repo']}\n區間：{since} ~ {until}")
        print(render(lines, a.format))
        return

    # 多人：總表 + 每人明細
    rows.sort(key=lambda x: -x[1]["total"])
    out = [f"# 評比結果", f"區間：{since} ~ {until}",
           f"總分 = review + 出題 + 重要 PR + 一般 PR。重要 PR：重要性 ≥ {IMPORTANT_PR_MIN:g}；"
           f"一般 PR 乘 {PR_BUCKET_FACTOR['general']:g}；未 merge 的 PR 乘 {PR_STATE_FACTOR['open']:g}，關掉不計"
           f"（關掉但有 commit 進 default branch 的，例如 YuniKorn 的合併方式，視同 merge）。"
           f"出題：本人開的 issue / JIRA 被別人的 PR 關掉且 merge，每個 +{ISSUE_WEIGHTS['handed_off']:g}，"
           f"非 committer 接走再 +{ISSUE_WEIGHTS['noncommitter']:g}"
           + (f"，描述少於 {ISSUE_WEIGHTS['min_desc']} 字不算" if ISSUE_WEIGHTS['min_desc'] else ""),
           f"品質分基準值（樣本不足時補入）：PR {baselines[0]:.2f}、review {baselines[1]:.2f}（全體中位數）；沒有活動就是 0", "",
           "## 總表（依總分排序）", "",
           "| 人 | 總分 | review | 出題 | 重要 PR | 一般 PR | 品質分 | PR merge/開 | 重要 | Review PR | 事後審查 | 深度 | 帶非 committer | 出題被接走（接走的人） | 主要 repo |",
           "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    if skipped:
        out.insert(3, "無法存取而跳過的 repo：" + "、".join(skipped))
    for p, m, results, scored, reviewed, stats in rows:
        main = f"{m['main_repo']}（{m['main_repo_total']:+.1f}）" if m["main_repo"] else "無"
        out.append(f"| {p['user']} | {m['total']:+.1f} | {m['rv_total']:+.1f} | {m['iss_total']:+.1f} | {m['imp_total']:+.1f} "
                   f"| {m['gen_total']:+.1f} | {fmt(m['q_total'])} "
                   f"| {m['n_merged']}/{m['n_pr']} | {m['n_important']} "
                   f"| {m['n_reviewed']} | {m['n_post_merge']} | {m['deep_reviews']} | {stats['mentored']} "
                   f"| {m['n_issues']}（非 committer {m['n_issues_nc']}、社群 {m['n_issues_member']}） "
                   f"| {main} |")
    out += ["", f"## 全體活動量（{len(rows)} 人加總，原始數字不計分）", "",
            "| repo | 開的 PR | 已 merge | 還開著 | Review 過的 PR | 留言總數 | Review 非 committer（新人） | 帶非 committer | 出題被接走 |",
            "|---|---|---|---|---|---|---|---|---|"]
    by_repo = {}
    for p, m, results, scored, reviewed, stats in rows:
        for res in results:
            g = by_repo.setdefault(res["repo"], {"n_pr": 0, "n_merged": 0, "n_open": 0, "n_reviewed": 0, "n_issues": 0,
                                                 **{k: 0 for k in STAT_KEYS}})
            g["n_pr"] += len(res["scored"])
            g["n_merged"] += sum(1 for r in res["scored"] if r["merged_at"])
            g["n_open"] += sum(1 for r in res["scored"] if r["pr_state"] == "open")
            g["n_reviewed"] += len(res["reviewed"])
            g["n_issues"] += sum(1 for r in res.get("issues", []) if r["counted"])
            for k in STAT_KEYS:
                g[k] += res[k]
    groups = list(by_repo.items())
    if len(groups) > 1:
        total = {k: sum(g[k] for g in by_repo.values()) for k in groups[0][1]}
        groups.append(("合計", total))
    for name, g in groups:
        out.append(f"| {name} | {g['n_pr']} | {g['n_merged']} | {g['n_open']} | {g['n_reviewed']} | {g['comments_total']} "
                   f"| {g['reviewed_noncommitter']}（{g['reviewed_newcomer']}） | {g['mentored']} | {g['n_issues']} |")
    if a.detail:
        for p, m, results, scored, reviewed, stats in rows:
            out += ["", "---", "", f"## {p['user']}", ""]
            if len(results) > 1:
                out += summary_lines(scored, reviewed, stats, m, f"### 合計（{', '.join(p['repos'])}）", show_repo=True)
                for res in results:
                    rm = metrics(res["scored"], res["reviewed"], res, baselines)
                    out += [""] + summary_lines(res["scored"], res["reviewed"], res, rm, f"### {res['repo']}")
            else:
                out += summary_lines(scored, reviewed, stats, m, f"### {results[0]['repo']}")
    print(render(out, a.format))


if __name__ == "__main__":
    main()