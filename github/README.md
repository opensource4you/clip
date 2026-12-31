# github/

## 源來適你 Dashboard

網址 https://opensource4you.github.io/clip/ ，由 `community-prs` workflow 每 30 分鐘產生一次。推到 main 也會立刻重做。
GitHub 的排程常被跳過，所以每次更新完會自己等 30 分鐘再觸發下一次。

| 檔案 | 做什麼 |
| --- | --- |
| `community_prs.py` | 跟 GitHub 要資料，產生 PR 那幾頁和同名的 JSON |
| `community_feeds.py` | 從 JSON 做出給 AI 讀的 `llms.txt` 和 `md/<專案>.md` |
| `projects.json` | 哪些 repo 算同一個專案，還有專案的 Slack 頻道。沒列的 repo 自己算一個專案 |
| `people_all.json` | 名單和要看的 repo |
| `web/pages/*.css`、`*.js` | PR 那幾頁的樣式和行為，照檔名順序放進網頁。一個檔案一個功能，拿掉檔案就是拿掉功能 |
| `fellowship.py`、`web/fellowship.css` | Fellowship 那頁，讀 [readme 的提名紀錄](https://github.com/opensource4you/readme/tree/main/fellowship) |
| `web/me.html` | 舊的個人頁網址，轉到 Open PR 只看那個人 |
| `web/shell.js` | 每一頁都有的「說明」和顏色按鈕 |
| `gh_activity.py`、`community_sources.py` | 評比每個人的貢獻，順便把抓到的資料存成快取。後者負責 PR 以外的來源 |
| `contributions.json` | 演講、辦活動這類抓不到的貢獻，手動記 |
| `test_gh_activity.py` | 上面這些的測試，用假資料 |
| `gcp_cost.html`、`gcp_cost_import.py`、`gcp_costs/` | GCP 花費那頁 |

在自己電腦上看：`python3 community_prs.py --people brandboat,m1a2st --repo apache/kafka --out prs.html`，需要先 `gh auth login`。

網址上可以帶的條件，用 `&` 接起來：

| 條件 | 例子 |
| --- | --- |
| 專案或 repo | `?repo=yunikorn`、`?repo=apache/kafka` |
| 該看的裡面，只看看過後有更新的 | `requests.html?only=again` |
| 輪到誰 | `?turn=reviewer`、`merge`、`author`、`draft` |
| 排成一列 | `?view=queue`，再加 `&sort=size`（改動最小）、`new`、`at` |
| 搜尋 | `?q=streams -draft` |
| 只看一個人 | `?view=queue&who=m1a2st`，會寫每個 PR 的下一步 |

某一頁這次做不出來時，會先沿用線上的舊版，其他頁照常更新，run 最後會變紅。網頁超過 3 小時沒更新時，頁面上會自己說。

## kudos.json

PR 那幾頁左下角的「你知道嗎？」小字卡，句子來自這個檔：

```json
{"<login>": [{"text": "在 Kafka 修好了 …", "ref": "apache/kafka#12345"}, ...]}
```

`text` 接在 login 後面顯示，`ref` 是那個 PR（或 review 的那個 PR），卡片會連過去。每次載入隨機挑一個人、一句話。

### 原則

- 只看最近 60 天的 PR 和 review。
- 每人 2 到 3 句，講具體的貢獻：修好的 bug、做出的功能、review 時抓到的真問題。
- 不寫數量或排名，修錯字這類太小的不寫。
- 舊 PR 上的留言不寫：`kudos_candidates.py` 預設不收窗開始前一年以上就開的 PR 上的 review（`--old-pr-days`）。素材裡 review 行會標出 PR 開的日期，沒有標題的 PR（還沒跑過 `--backfill` 的舊資料）寫句子前要先打開看。
- review 句子照留言的語氣寫：只是提問、作者還沒回的，寫「追問」或「點出」，不要寫成「發現」。
- 句子是人（或 Claude）讀過 PR 後寫的，不是程式產生的。

### 每週更新

每週由 Claude 跑一次，直接推到 main：

1. 拉快取：`python gh_activity.py --cache-pull`（clip Release 上的 `gh_activity_cache.tar.zst`）。
2. 整理素材：`python kudos_candidates.py --out /tmp/kudos-candidates.md`。會列出窗外該刪的句子，以及每個人窗內的 PR 和 review（已有句子的標 ✓）。
3. 改 `kudos.json`：`--prune` 先刪掉窗外的句子，再替新的貢獻補句子。
   - 還開著的 PR 用「正在 …」，merge 之後改成完成式。
   - 標成 closed 的 PR 要先確認有沒有進 default branch（YuniKorn 這類由 committer 直接 commit 的 repo 常是這樣），沒進就不寫。
4. 推上 main 後 community-prs workflow 會重新部署。

素材只會到快取裡最新的資料，所以 `gh_activity.py --cache-push` 多久推一次，決定了字卡能多新。

## gh_activity.py 的快取

在 `~/.cache/gh_activity/`，備份在 clip Release 的附件。要看一個人在開源上做了什麼，讀這些就夠：

| 檔案 | 內容 |
| --- | --- |
| `pr/*.json` | 一個 PR 一個檔。`pr` 是作者、標題、狀態、日期、增刪行數，`data` 是留言、review 全文 |
| `issues/<repo>.json` | 被 merge 的 PR 做完的題目：誰開的、誰做完的。GitHub issue 和 JIRA 都有 |
| `jira/*.json` | JIRA 單子的回報者、標題、描述 |
| `lists/dev@<專案>.apache.org/<月>.json` | dev mailing list 上每封信的主題、日期、寫的人，投票的信有 `vote`。名單上的人另外存他自己寫的內文 |
| `wiki/<space>.json` | Kafka 的 KIP、Airflow 的 AIP：誰提的、哪天提的 |
| `releases/<repo>.json` | GitHub release 是誰發的。Kafka 這類不用 GitHub release 的，看 mailing list 上 `[VOTE]`、`[ANNOUNCE]` 是誰發的 |
| `slack/<頻道>.json` | 公開頻道裡誰開了哪串討論、誰回了幾則，附連結。不存訊息內容 |
| `coverage.json` | 上面這些來源抓齊了哪段日期、缺什麼 |

判斷之前先看兩件事：

- **先看 `coverage.json`**：`failed`、`partial` 是沒抓到，不是那個人沒做。mailing list 和 wiki 抓不到時會直接跳過，下次再補。
- **mailing list、wiki、Slack 是用名字認人**：名字來自 GitHub 個人頁和 commit，對不上或同名的 `login` 會是 null。`coverage.json` 的 `people` 列了每個人用哪些名字去對，沒有名字的人一定對不到。

演講、辦活動、線下帶人這些沒有地方可以抓，寫在 `contributions.json`，只寫公開的，一筆一行：

```json
{"user": "<login>", "date": "2026-12-29", "kind": "talk", "what": "在哪裡講了什麼", "url": "https://..."}
```

`kind` 用 `talk`、`organize`、`mentor`、`release`、`other`。這些資料和 `contributions.json` 都不影響分數。

### 常用指令

```bash
python3 gh_activity.py --config people_all.json --cache-pull --cache-push   # 拉、跑、推
python3 gh_activity.py --backfill                                           # 舊 PR 補作者、標題、大小，跑一次就好
python3 gh_activity.py --config people_all.json --sources-only              # 只補抓 mailing list、wiki
SLACK_TOKEN=xoxp-... python3 gh_activity.py --config people_all.json --sources-only --slack
```

Slack 的 token 要有 `channels:read`、`channels:history`、`users:read`，不要給 `groups:*`、`im:*`、`mpim:*`，這樣私人頻道和私訊連讀都讀不到。

### 上傳的只有公開內容

附件任何人都能下載，所以 `--cache-push` 只傳確定公開的：

- 每個檔案都要認得出來源，來自 repo 的還要在上傳當下跟 GitHub 問過是 public。認不出來或不是 public 的留在本機，螢幕上會列出各留下幾個。
- 還沒送出的 review、還沒發布的 release 草稿、別的 repo 帶進來的事件會先拿掉。
- 不收 `private@` 這類 list，不存 email 位址，Slack 只收公開頻道。
- 打包完會整個重讀檢查一遍。有一個檔案不對，或問不到 repo 是不是公開，就整個不上傳，原本的附件不動。

新增一種快取檔案或欄位時，要在 `_public_view`（`gh_activity.py`）或 `public_view`（`community_sources.py`）裡寫明，沒寫的預設不會上傳。改完跑 `python3 -m unittest test_gh_activity`。
