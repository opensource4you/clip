# GCP 帳單 CSV

[費用頁](https://opensource4you.github.io/clip/cost.html)的數字從這裡的 CSV 算出來。CSV 進到 main 後，community-prs workflow 會自動更新頁面。

## 更新

在 GCP 帳單的「報表」，專案只選 `opensourceforyou`，分組依據選「日期」和「標籤」。換三次標籤鍵，各按一次「下載 CSV」，三份一起放進這裡：

| 標籤鍵 | 用來看什麼 |
|---|---|
| `team` | 各組花多少。一定要有，總額只看這份 |
| `pr` | 各組底下每個 PR 花多少，連到 PR |
| `clip-runner` | clip 跑的測試花多少，連到 workflow |

- 什麼時候放都可以，不用等月底，檔名也不用改。程式看的是檔案裡的日期和標籤。
- 日期重疊不會重複算，同一天只用最新的那份。
- 時間範圍要包含還沒放過的日子。帳單會晚一兩天到齊，下個月 5 日之後記得再放一次上個月的，數字才完整。
- 下載後不要用 Excel 打開再存檔，日期和數字的格式會變。
- 這個 repo 是公開的，只放上面三種。`owner` 標籤的值有人名，不要放。

## 標籤怎麼貼

VM 和磁碟都要貼：

- `team`：組名，例如 `sglang`。沒貼的會算在「其他」。貼錯的值寫進 `gcp_cost_import.py` 的 `NOT_TEAMS`，也會算在「其他」。
- `pr`：為了某個 PR 開的機器才貼，寫成 `org_repo_編號`，例如 `sgl-project_sglang_57179`。中間用 `_`，因為 org 和 repo 的名稱裡常有 `-`。沒貼的會算在那一組的「其他」。

`clip-runner` 是 GARM 自動貼的。別組要把測試放進 clip 時，開自己的 scale set，貼自己的 `team`，名稱用 `組名-測試` 開頭，跟 workflow 的檔名一樣。例如 `sglang-e2e-gcp` 對應 `sglang-e2e.yml`，費用就會算到 sglang。

## 2026-12-relabeled-*.csv

12 月的機器大多還沒貼標籤，所以這兩份的標籤是事後補的，不是 GCP 下載的原樣。每天的總額跟帳單一樣：

- clip 的 runner、審查 PR 的機器，還有 12/10 到 12/16 沒標籤的，補成 `team:kafka`。
- 12/26 沒標籤的補成 `team:sglang`。
- `pr` 和上面的日期是照當時的實驗紀錄推算的。

這兩份不要刪。之後下載的檔案就算包含 12 月，12/29 以前還是會用這兩份。
