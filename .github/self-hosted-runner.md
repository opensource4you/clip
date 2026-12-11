# Self-hosted runner（社群 VM）

`kafka-junit` 和 `kafka-e2e` 都跑在社群的 OpenStack 上，機器是動態的：
有 job 排隊時 GARM 開一台全新的 VM，跑完就刪掉，所以每個 job 的環境都是乾淨的，VM 上也不會留下任何東西。
GARM 的安裝和設定見 [`garm/README.md`](../garm/README.md)。

同一組測試反覆跑很多次、看穩不穩定，用本機的 `kafka/test-kafka.sh`（`-p`、`-r`、`-t`），不經過 workflow。

| workflow    | `runs-on`（scale set 的名字） | VM 規格 | 同時最多 | 說明 |
|-------------|------------------------------|---------|----------|------|
| kafka-junit | `kafka-junit` | `d1.4xlarge`，32 核 / 64 GB | 1 | 完整跑一次 JUnit，Gradle 自己平行，吃滿整台機器 |
| kafka-e2e   | `kafka-e2e`   | `d1.6xlarge`，48 核 / 160 GB | 1 | ducktape 系統測試，用 rootless podman 起一堆容器 |

從排隊到開始跑大約 4 分鐘（開 VM、下載 runner）。`runs-on` 寫的是 scale set 的名字，不是 label，
所以不能寫成 `[self-hosted, linux, ...]`。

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

VM 是乾淨的 Fedora cloud image，沒有另外做映像檔，缺的東西由 workflow 自己裝：

- 映像檔本來就有：python3、tar、curl、unzip、podman。
- workflow 開頭用 `dnf` 裝：git、jq、zip。JDK 由 `actions/setup-java` 裝。
- e2e 另外要讓 rootless podman 能在 runner 底下跑（`loginctl enable-linger` 和 `XDG_RUNTIME_DIR`），見 workflow 的 Prepare host。
  - 4.2 以後（含 trunk）的 ducker-ak 會自動偵測 docker 或 podman，用 podman 就能跑。
    3.9 到 4.1 的 ducker-ak 只會呼叫 docker，workflow 用 `.github/scripts/kafka/docker-shim.sh` 轉給 podman。
  - build 用的 JDK：Gradle 9.1 以後用 25，更舊的分支（3.9 到 4.1）用 21。
- 每次都是新的 VM，所以沒有 Gradle cache，e2e 的 ducker 映像檔也每次重新 build。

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
