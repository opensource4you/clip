# github/

## kudos.json

open、merged、reviews 三頁右下角的「你知道嗎？」小字卡，句子來自這個檔：

```json
{"<login>": [{"text": "在 Kafka 修好了 …", "ref": "apache/kafka#12345"}, ...]}
```

`text` 接在 login 後面顯示，`ref` 是那個 PR（或 review 的那個 PR），卡片會連過去。每次載入隨機挑一個人、一句話。

### 原則

- 只看最近 60 天的 PR 和 review。
- 每人 2 到 3 句，講具體的貢獻：修好的 bug、做出的功能、review 時抓到的真問題。
- 不寫數量或排名，修錯字這類太小的不寫。
- 舊 PR 上的留言不寫：`kudos_candidates.py` 預設不收窗開始前一年以上就開的 PR 上的 review（`--old-pr-days`）。素材裡 review 行會標出 PR 開的日期，沒有標題的 PR 寫句子前要先打開看。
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
