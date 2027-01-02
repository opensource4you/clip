# Self-hosted runner（社群 VM）

`kafka-junit` 和 `kafka-e2e` 都跑在社群的 OpenStack 上（`comet-ci` 在 GCP 上），機器是動態的：
有 job 排隊時 GARM 開一台全新的 VM，跑完就刪掉，所以每個 job 的環境都是乾淨的，VM 上也不會留下任何東西。
GARM 的安裝和設定見 [`garm/README.md`](../garm/README.md)。

同一組測試反覆跑很多次、看穩不穩定，有兩種做法：

- [kafka-junit](https://github.com/opensource4you/clip/actions/workflows/kafka-junit.yml) 填 `tests`（例如 `KafkaConsumerTest`，多個用逗號分開）和 `rounds`（幾輪）。
  每輪用新的 JVM，同時最多跑 4 輪，失敗不重試也不會停，結果頁列出每個測試在幾輪裡失敗幾次。最多 1 小時，時間到就停，跑完的照樣算。
  測 PR 時 `account` 用 `apache`，`revision` 填 `refs/pull/編號/merge`，測的是 GitHub 合好的版本。
- 本機的 `kafka/test-kafka.sh`（`-p`、`-r`、`-t`），任何一輪失敗就停。

| workflow    | `runs-on`（scale set 的名字） | VM 規格 | 同時最多 | 說明 |
|-------------|------------------------------|---------|----------|------|
| kafka-junit | `kafka-junit` | `d1.4xlarge`，32 核 / 64 GB | 2 | 完整跑一次 JUnit，Gradle 自己平行，吃滿整台機器 |
| kafka-e2e   | `kafka-e2e`   | `d1.4xlarge`，32 核 / 64 GB | 2 | ducktape 系統測試，用 rootless podman 起一堆容器 |
| kafka-e2e   | `kafka-e2e-small` | `d1.2xlarge`，16 核 / 32 GB | 3 | 同上，只跑一兩個測試時選 |

超過上限的 job 會排隊等。四台同時跑會超過記憶體配額一點，細節見 `garm/README.md`。

也可以改開在 OS4Y 的 GCP 專案（另一套 GARM）：

| workflow    | `runs-on` | VM 規格 | 同時最多 |
|-------------|-----------|---------|----------|
| kafka-junit | `kafka-junit-gcp` | `n2d-standard-32`，32 核 / 128 GB | 1 |
| kafka-e2e   | `kafka-e2e-32-gcp` | `n2d-standard-32`，32 核 / 128 GB | 2 |
| kafka-e2e   | `kafka-e2e-gcp`   | `n2d-standard-128`，128 核 / 512 GB | 1 |
| comet-ci    | `comet-ci-gcp`    | `n2-standard-64`（Intel），64 核 / 256 GB | 1 |
| comet-ci    | `comet-ci-128-gcp` | `n2-standard-128`（Intel），128 核 / 512 GB | 1 |
| long-run    | `kafka-long-run-gcp` | `c2-standard-30`（Intel），30 核 / 120 GB | 3 |
| long-run    | `kafka-long-run-c2d-gcp` | `c2d-standard-32`（AMD），32 核 / 128 GB | 3 |

配額各自分開算，不會互相搶：

| 機型 | 配額 | 誰在用 | 全部開滿 |
|------|------|--------|----------|
| N2D | 200 核 | kafka-junit 和 kafka-e2e 共用 | 224 核，超過的那台排隊 |
| C2  | 100 核 | long-run | 90 核 |
| C2D | 100 核 | long-run，還有做 comet-ci 映像檔的那台（16 核） | 96 核，這時做不了映像檔 |
| N2  | 200 核 | comet-ci | 192 核 |

N2D 刻意讓 junit 和 e2e 共用，滿了就排隊。超過配額時 GCP 會拒絕開機器，GARM 每 20 秒左右再試一次，job 一直在 GitHub 排隊，不會失敗
（照 GARM v0.2.2 的程式碼，還沒有實際遇過）。誰先排不算數，空出來的核心夠誰用就給誰，
所以 128 核那台要等其他三台 32 核的至少有一台空著才開得起來。

### 自動關機

正常情況 job 一結束 GARM 就刪機器。保險是每台 GCP 機器開機就排好自動關機，job 沒開始的也算：

| scale set | 開機後多久關機 | workflow 最多跑 |
|-----------|----------------|-----------------|
| `comet-ci-gcp`、`comet-ci-128-gcp` | 5 小時 | 4 小時 |
| `kafka-junit-gcp` | 11 小時 | 10 小時 |
| `kafka-long-run-gcp`、`kafka-long-run-c2d-gcp` | 12 小時 | 11 小時 50 分 |
| `kafka-e2e-gcp`、`kafka-e2e-32-gcp` | 25 小時 | 24 小時 |

時間寫在 [`garm/gcp-poweroff.sh`](../garm/gcp-poweroff.sh)。加新的 scale set 或改 `timeout-minutes` 時，改好推上來再跑一次，只影響之後新開的機器：

```bash
gcloud compute ssh garm --tunnel-through-iap --project opensourceforyou --zone asia-east1-b --command '
curl -fsSL https://raw.githubusercontent.com/opensource4you/clip/main/garm/gcp-poweroff.sh | bash'
```

關機後資料還在不在，看 GARM：

- GARM 正常：它發現 job 斷了就會刪掉機器和磁碟，救不回來。要留的東西請在跑的時候就存出來（long-run 會自己上傳中間結果）。
- GARM 壞了：機器停著，磁碟還在。**先做 snapshot 再修 GARM**，因為它一恢復就會把機器刪掉：

```bash
gcloud compute snapshots create rescue-<機器名稱> --project opensourceforyou \
  --source-disk <機器名稱> --source-disk-zone asia-east1-b --labels team=<組名>,purpose=rescue
```

Kafka 的兩個 workflow 都用 `machine` 選機器，名字就是規格：

| workflow    | `machine` | `runs-on` | 什麼時候選 |
|-------------|-----------|-----------|------------|
| kafka-junit | `openstack-32c-64g`（預設） | `kafka-junit` | 平常用這個 |
| kafka-junit | `gcp-32c-128g` | `kafka-junit-gcp` | OpenStack 要排隊時 |
| kafka-e2e   | `openstack-16c-32g` | `kafka-e2e-small` | 跑一兩個測試 |
| kafka-e2e   | `openstack-32c-64g`（預設） | `kafka-e2e` | 全套也能跑 |
| kafka-e2e   | `gcp-32c-128g` | `kafka-e2e-32-gcp` | OpenStack 要排隊時 |
| kafka-e2e   | `gcp-128c-512g` | `kafka-e2e-gcp` | 要快點跑完全套。只有一台而且比較貴，平常不要選 |

kafka-e2e 的容器儲存要不要放 tmpfs 不用選，VM 開好後看實際的記憶體決定（至少 128 GB，而且每核至少 3 GB），
目前只有 `gcp-128c-512g` 符合，其他三種都寫在磁碟上（`gcp-32c-128g` 系統看到的是 125 GB）。

kafka-e2e 的機器都不適合比較效能：N2D 有兩代 CPU（Rome 和 Milan），每次可能開到不一樣的。要比較就用 [long-run](#long-run)。

comet-ci 也用 `machine` 選：`gcp-64c-256g`（預設）或 `gcp-128c-512g`，什麼時候選見下面的 [comet-ci](#comet-ci)。

從排隊到開始跑大約 4 分鐘（開 VM、下載 runner）。`runs-on` 寫的是 scale set 的名字，不是 label，
所以不能寫成 `[self-hosted, linux, ...]`。

## long-run

[long-run](https://github.com/opensource4you/clip/actions/workflows/long-run.yml) 給沒有自己 workflow 的測試用：壓力測試、效能比較。
現在只有 `kafka`（任何帳號的 fork 都可以）能跑，其他 repo 會被擋掉。
常跑、需要特別處理的還是用自己的 workflow（kafka-junit、kafka-e2e、comet-ci）。

1. 把 script 放進 repo 的一個分支。編譯、安裝 JDK、參數都寫在裡面，結果寫到 `$RESULTS_DIR`，
   可以照 [`example.sh`](scripts/long-run/example.sh) 寫，細節在 [`run.sh`](scripts/long-run/run.sh) 的開頭。
2. 按 Run workflow，在「說明」寫這次在測什麼（必填，會變成標題，也是公開的）。repo、版本和 script 寫在結果頁最上面。
3. 先用預設的 `github-4c-16g`（GitHub 的免費機器）試 script 會不會動，再選 GCP 的機器正式跑。
4. 跑到一半的進度在 check run「long-run #編號」，每 5 分鐘更新一次。要查別的，在同一個 repo 推 `clip-ask` 分支。

script 跑完就刪機器。最多跑 11 小時，時間到會被停掉，機器最晚 12 小時內關機（見[自動關機](#自動關機)）。
GCP 有兩種機器可以選，都是 long-run 專用，各最多三台，一種排隊時可以選另一種：

| `machine` | CPU | 規格 | 跑滿 12 小時估計 |
|-----------|-----|------|------------------|
| `gcp-30c-120g` | Intel（C2） | 30 核 / 120 GB | 約 US$22 |
| `gcp-32c-128g` | AMD（C2D） | 32 核 / 128 GB | 約 US$20 |

每種都只有一代 CPU，同一種機器不同次的效能數字才好比較。**同一組比較要選同一種機器**，兩種之間的數字不能比。
repo 要是公開的，log 和結果任何人都看得到，不能公開的東西不要在這裡跑。

每組有自己的 scale set 和 `team` 標籤，GCP 帳單才分得開。workflow 看 repo 名稱決定送到哪一組。
C2 和 C2D 各 100 核，所以各組加起來每種最多三台。要加新的專案：在 GARM 建 `<組名>-long-run-gcp`（C2D 的是 `<組名>-long-run-c2d-gcp`），再改 `long-run.yml` 的 `runs-on` 和 Validate inputs。

## 安全設定（clip 是 public repo，務必先做）

任何人都能對 public repo 開 PR，而 `pull_request` 事件會用 PR 裡的 workflow 檔，
所以有人可以在 PR 裡新增一個 `runs-on: self-hosted` 的 workflow，在 VM 上跑任意程式。

1. 外人的 PR 要 approve 才跑 workflow（網頁在 Settings -> Actions -> General）：
   ```bash
   gh api -X PUT repos/opensource4you/clip/actions/permissions/fork-pr-contributor-approval \
     -f approval_policy=all_external_contributors
   ```
   之後看到外人的 PR 等待 approve 時，先確認沒改到 `.github/` 再按。
2. runner VM 上沒有任何長期憑證：GitHub 的 PAT 和 OpenStack 的憑證只在 `garm` 那台上，
   runner VM 拿到的是只能用一次的 runner 識別證，開機用的 user data 裡只有一張短效的憑證（約 25 分鐘）。
   VM 也沒有放 ssh 金鑰，跑完就刪掉。
3. log 是公開的，workflow 不要印出任何機密。token 不能用 workflow_dispatch 的 input 傳
   （input 會顯示在 run 頁面），要放在 secrets。


## VM 上有什麼

VM 是 Ubuntu 26.04 cloud image（根目錄是 ext4），缺的東西由 workflow 自己裝。comet-ci 用自己的映像檔。
kafka-e2e 可以用先放好舊版 Kafka 和快取的 image，準備會快很多，做法見 [`garm/image/README.md`](../garm/image/README.md)。
乾淨的 image 是這樣：

- 映像檔本來就有：python3、tar、curl。OpenStack 的還有 unzip，GCP 的沒有。
- workflow 開頭用 `apt-get` 裝：git、jq、zip；e2e 另外裝 podman 和 uidmap，JDK 由 `actions/setup-java` 裝。
- comet-ci 只裝 git 和 podman，編譯和測試都在容器裡，用的是 [`comet/test-comet.sh`](../comet/test-comet.sh)，跟 VM 的 Ubuntu 版本無關。
- e2e 另外要讓 rootless podman 能在 runner 底下跑（subuid/subgid、`loginctl enable-linger` 和 `XDG_RUNTIME_DIR`），見 workflow 的 Prepare host。
- 不用 Fedora cloud image：它的根目錄是 btrfs，Kafka 和 podman overlay 大量 fsync 時，
  btrfs 的 metadata 保留和 transaction commit 會把整台機器卡住（大規模跑 e2e 時重現過）。
  - 4.2 以後（含 trunk）的 ducker-ak 會自動偵測 docker 或 podman，用 podman 就能跑。
    3.9 到 4.1 的 ducker-ak 只會呼叫 docker，workflow 用 `.github/scripts/kafka/docker-shim.sh` 轉給 podman。
  - build 用的 JDK：Gradle 9.1 以後用 25，更舊的分支（3.9 到 4.1）用 21。
- 每次都是新的 VM，所以除非用上面說的 image，不然沒有 Gradle cache，e2e 的 ducker 映像檔也每次重新 build。

## comet-ci

[comet-ci](https://github.com/opensource4you/clip/actions/workflows/comet-ci.yml) 跑 Apache DataFusion Comet 在 PR 上的測試
（Rust、Comet 自己的測試、Spark SQL、Iceberg、TPC-H、TPC-DS 和格式檢查），不用在自己的 fork 等。
官方在合併前才跑的也先跑：sql_hive、PyArrow UDF、Delta 和 benchmark 的編譯檢查。按 Run workflow，通常填兩格就好：

| 欄位 | 填什麼 |
|------|--------|
| `account` | PR 作者的 GitHub 帳號（fork 的名字要是 `datafusion-comet`） |
| `branch` | PR 的分支 |

`suite` 決定跑哪些，預設是 `all`：

| `suite` | 跑什麼 |
|---------|--------|
| `all`（預設） | 官方在 PR 上和合併前跑的，38 組 |
| `nightly` | 官方每天才跑的，62 組：Spark 3.5、4.0、4.2 的 Spark SQL 和 Comet 測試、Iceberg 1.9 和 1.10、Delta、Miri |
| `full` | 上面兩個都跑，100 組 |
| `rust`、`comet`、`spark`、`iceberg`、`pyarrow`、`tpc`、`checks` | `all` 裡的其中一種。`comet` 是 Comet 自己的測試，`pyarrow` 是 PyArrow UDF，`checks` 是格式和編譯檢查 |

只想跑其中幾組時填 `groups`，例如 `sql_core-1,comet-exec-spark4.0_2.13`，填了就不看 `suite`。有哪些組見 [`comet/README.md`](../comet/README.md)。

`machine` 平常不用改。選 `nightly` 或 `full` 時改選 `gcp-128c-512g`；`all` 換 128 核不會比較快，因為最久的一組就要快 1 小時。

- 測的是分支本身，不會先合併 main，跟 fork 的 CI 一樣。分支太舊、沒有 `dev/local-ci.sh` 時要先同步 main。
- 還在跑的時候看 run 頁面左邊的「進度 #編號」：跑完幾組、失敗哪幾組、哪些還在跑，有變就更新。
- 跑完後結果頁列出每組的時間和失敗的測試，也有在自己電腦重跑的指令。完整 log 和測試報告在 artifact `comet-ci-results`。
- 不包含 macOS 和 CodeQL，也不包含 Delta 的 S3 測試（要在容器裡再開容器）。官方手動才跑的 Spark SQL Writer 測試也沒有，因為它現在沒測到 Comet 的 writer（[#6749](https://github.com/apache/datafusion-comet/issues/6749)），同樣的測試 `sql_core` 也有跑。
- PyArrow UDF 在容器裡用的是 Python 3.12，官方是 3.11。
- 同樣的測試也能在自己電腦上跑，用的是同一個容器，見 [`comet/test-comet.sh`](../comet/README.md)。
- Spark SQL 和 Iceberg 照 Comet 的 [`dev/local-ci.sh`](https://github.com/apache/datafusion-comet/blob/main/dev/local-ci.sh) 跑，其他的照官方 `pr_build_linux.yml`、`pyarrow_udf_test.yml`、`delta_build_gate.yml`、`pr_benchmark_check.yml`、`delta_contrib_test.yml` 和 `miri.yml` 的步驟跑，
  版本、分組和參數都從要測的那個分支讀。
  編譯一次，每組測試各用一份原始碼同時跑，見 [`run_tests.sh`](scripts/comet/run_tests.sh)。

實測（Comet main。38 組同時跑 14 組，其他列是當時的 33 組、同時跑 12 組，都全部通過）：

| 機器 | 總時間 | 準備 | 測試 | 測試時 CPU 平均 | 等 CPU | 等磁碟 | 記憶體最高 | 磁碟最高 | 機器費用 |
|------|--------|------|------|-----------------|--------|--------|------------|----------|----------|
| [N2 64 核，38 組](https://github.com/opensource4you/clip/actions/runs/53136668154)（2027-01-01） | 1 小時 7 分鐘 | 8 分鐘 | 58 分鐘 | 44% | 7% | 0% | 125 GB | 82 GB | 約 US$4.0 |
| [N2 64 核，用自己的映像檔](https://github.com/opensource4you/clip/actions/runs/53051798493)（2027-01-01） | 1 小時 20 分鐘 | 9 分鐘 | 70 分鐘 | 37% | 5% | 0% | 108 GB | 68 GB | 約 US$4.8 |
| [N2 64 核](https://github.com/opensource4you/clip/actions/runs/53038128685)（2027-01-01） | 1 小時 35 分鐘 | 25 分鐘 | 67 分鐘 | 35% | 5% | 0% | 107 GB | 68 GB | 約 US$5.7 |
| [N2 32 核](https://github.com/opensource4you/clip/actions/runs/52971224408)（2026-12-31） | 2 小時 38 分鐘 | 35 分鐘 | 121 分鐘 | 61% | 16% | 0% | 95 GB | 65 GB | 約 US$4.7 |

`full` 的 100 組在 [N2 128 核、同時跑 44 組](https://github.com/opensource4you/clip/actions/runs/53218498259)（2027-01-02）：
1 小時 43 分鐘，準備 12 分鐘、測試 89 分鐘，CPU 平均 56%，記憶體最高 415 GB，磁碟最高 186 GB，約 US$12。
過 96 組。失敗的 4 組：1 組是 Comet 的問題（[#8012](https://github.com/apache/datafusion-comet/issues/8012)），
1 組是 Iceberg 有時間限制的測試，機器忙時偶爾會超過，2 組是 Gradle 的 daemon 留給下一組用，之後改成每組自己開一個。
同一台機器再快也差不多要 1 小時半：最久的一組就要 89 分鐘，記憶體也不夠再多跑幾組。

費用用每小時 US$7.2、US$3.6 和 US$1.8 估算，不是帳單。32 核和 64 核之間 comet-ci 也改過：Comet 只編譯一次、不用等 Spark 和 Iceberg 的組先跑、久的組先跑，
所以差距不全是機器造成的。同一組測試在 64 核大約快 1.5 倍（N2 的 2 核共用 1 顆實體核心，32 核全部用滿時每組會變慢）。
33 組時最久的一組是 iceberg-extensions（在 64 核約 70 分鐘），其他組都要等它。改成用 Iceberg 的 `testParallelism` 開兩個 JVM 同時跑之後是 41 分鐘，
現在最久的是 comet-expressions 和 sql_core，大約 50 分鐘，所以只跑這 38 組時再加核心也不會快多少。
上面的時間都還包含一段多餘的編譯，之後改掉了，還沒有在 GCP 上量過：

- Spark 4.1 和 4.2 用的 sbt 有 [bug](https://github.com/sbt/zinc/issues/1794)，Comet 重新打包後會把 sql/core 的測試全部重編。
  現在換成修好的 sbt 1.13.2，在免費機器上準備 Spark 4.1 從 5 分鐘變 2 分鐘（映像檔要用新的 sbt 重做過才有效）。
- 每組 Spark SQL 在自己的路徑開始，sbt 會從頭編譯整個 Spark，在 128 核上每組要 10 到 13 分鐘。
  現在每組都在準備時的路徑看到自己那份原始碼，不用再編譯。

### 映像檔

comet-ci 的 runner 可以用我們自己做的映像檔開機（family `comet-ci`），裡面已經有工具、套件，和編譯好的 Comet main、Spark、Iceberg，
只要編譯那個分支有改的部分。用一般的 Ubuntu 映像檔也能跑，只是每次從頭準備。

用 [`garm/comet-image.sh`](../garm/comet-image.sh) 做，在 Cloud Shell 跑：

```bash
git clone https://github.com/opensource4you/clip && cd clip
bash garm/comet-image.sh start   # 開一台暫時的機器，它自己準備，做好會關機
bash garm/comet-image.sh save    # 大約 1 到 1.5 小時後跑：存成映像檔，刪掉那台
```

GARM 指到 family，重做之後不用改設定。第一次要先讓 GARM 的角色 `garmRunnerManager` 能讀我們自己的映像檔（`compute.images.useReadOnly`），
再到 `garm` 上換過去：`garm-cli scaleset update <scale set ID> --image projects/<專案>/global/images/family/comet-ci`。
Comet 換 Spark 或 Iceberg 版本、或準備時間明顯變長時重做，舊的映像檔要自己刪。

## specula

Specula（TLA+）找 Kafka 的 bug：https://github.com/chia7712/Specula/tree/kafka 。它本身就是 Claude Code 的技能，
所以不經過 GitHub Actions，也不是 runner：在一台專用的 VM 上開著 `claude remote-control`，
從 claude.ai/code 進對應 target 的 session 打字。Claude 在 VM 上執行，TLC 用的是 VM 的 CPU 和記憶體；
瀏覽器關掉也會繼續跑，結果在對話裡和 VM 的 `~/specula-work/<target>/.specula-output/`。

- 用的是登入帳號的訂閱額度（不是 API key），會受額度上限限制；只有登入的人能用。
- 結果可能是還沒公開的漏洞。session 是私人的，但連線期間對話紀錄會存在 Anthropic 的伺服器上（在登入的帳號底下）。
- 這台 VM 上有登入狀態，不要註冊成 runner，也不要拿來跑別人的 PR。
- TLC 吃滿整台機器（目前用 d1.4xlarge：32 核、64GB），五個 target 的 session 可以都開著，但同時只讓一個在跑。
- 一個 target 一個工作目錄（`.specula-output/` 一個目錄只放得下一個 target），所以一個 target 一個 session。
  target 就是 Specula repo 裡 `guidance/<target>.md` 的檔名；要加新的，先用 `writing-modeling-guidance` 這個技能寫出 guidance 檔。

### 設定

`setup-vm.sh` 會裝工具、放 systemd unit、準備 target 的工作目錄；可以重跑，多個 target 就多給幾個名字：

```bash
curl -fsSL https://raw.githubusercontent.com/opensource4you/clip/main/specula/setup-vm.sh | bash -s -- kafka-share-groups
export PATH="$HOME/.local/bin:$PATH"
claude auth login            # 用訂閱登入，每台 VM 一次；setup-token 產生的 token 和 ANTHROPIC_API_KEY 都不能用
```

每個 target 一次：

```bash
T=kafka-share-groups
# 第一次會問要不要啟用、要不要信任這個目錄（回答 y）和 spawn mode（選 1，same-dir，phase 之間才接得上），看到 Connected 後按 Ctrl-C。
# 這裡就要帶 --name：這次建立的 session 之後會被 systemd 那個接回去沿用，沒帶的話名字是自動產生的，分不出是哪個 target
cd ~/specula-work/$T && claude remote-control --name specula-$T
systemctl --user enable --now specula-rc@$T
```

之後 claude.ai/code 的 session 清單裡會有這個 target 的 session（電腦圖示）。名字不對的話，進去問 `pwd` 再在網頁上改名。

### 使用

進 target 的 session，例如：

> 讀 guidance/kafka-share-groups.md，跑 /code-analysis，做完就停，不要接著跑下一個 phase。這台 VM 一次只跑一個 TLC。不要 commit、push 或建立 branch，也不要用 sudo。

phase 的順序：code-analysis、spec-generation、harness-generation、validation-workflow、bug-confirmation、bug-classification。
平常先跑 code-analysis，看完 `modeling-brief.md` 覺得值得做，再在同一個 session 說從 spec-generation 一路跑到 bug-classification。

- TLC 一次要跑 30 分鐘以上，unit 已經把 shell 指令的時間上限調高；只設環境變數有時不會生效，
  同樣的值也寫進 VM 的 `~/.claude/settings.json`：`{"env":{"BASH_DEFAULT_TIMEOUT_MS":"1800000","BASH_MAX_TIMEOUT_MS":"10800000"}}`
- 預設每個指令都會先問過你才執行，長任務會停下來等。可以在網頁上切換權限模式，
  或改起始的模式：`systemctl --user edit specula-rc@<target>`，加上 `[Service]` 和 `Environment=RC_ARGS=--permission-mode <模式>`。
- 在 VM 上看狀態：`systemctl --user list-units 'specula-rc@*'`、`tmux -L specula-<target> attach`（Ctrl-b d 離開，不要按 Ctrl-C）。

## 狀態和結果在哪看

- scale set 和正在跑的 runner：
  https://github.com/organizations/opensource4you/settings/actions/runners （只有 admin 看得到）
- 每次 run 的 log 和 summary：https://github.com/opensource4you/clip/actions
- 沒登入只看得到 run 的狀態，log、summary 和 artifact 要登入 GitHub 才能看（任何帳號都可以）。
  artifact（test report、ducktape results）保留 14 天。
- runner VM 進不去（沒有 ssh 金鑰）。要看 GARM 那邊的狀態，在 `garm` 上：
  ```bash
  garm-cli scaleset list --org <org 的 ID>
  garm-cli runner list --all
  sudo journalctl -u garm -f
  ```
