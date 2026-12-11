# Self-hosted runner（社群 VM）

> **kafka-junit 已經改用 GARM 動態開 VM（見 `garm/README.md`），下面「一次性容器」的做法目前沒有機器在用，腳本先留著。**

`kafka-junit` 和 `kafka-e2e` 都跑在社群 VM 上。runner 主動往外連 GitHub 拉 job，VM 不用開任何對外 port。

同一組測試反覆跑很多次、看穩不穩定，用本機的 `kafka/test-kafka.sh`（`-p`、`-r`、`-t`），不經過 workflow。

runner 有兩種形式：kafka-junit 用「一次性容器」，kafka-e2e 的 runner 直接裝在 host 上。

| workflow   | runs-on 的 label | 每台位置數 | runner 的形式 | 說明 |
|------------|------------------|------------|---------------|------|
| kafka-junit | `kafka-junit`   | **一個**   | 一次性容器    | 完整跑一次 JUnit，Gradle 自己平行，吃滿整台機器；不要設 `--cpus`、`--memory` |
| kafka-e2e  | `kafka-e2e`      | **一個**   | 裝在 host 上  | e2e 會吃滿整台機器，同時只能跑一個；要用 host 上的 podman 起一堆容器，所以不能放進容器 |

VM 照用途命名（`kafka-e2e-1`、`kafka-junit-1`），runner 的名字會跟著 hostname。
kafka-junit 和 kafka-e2e 都要吃滿整台機器，放在不同的機器上。

## 一次性容器（kafka-junit）

workflow 只管「跑什麼」（裝 JDK、抓 kafka、跑 `./gradlew`）；
隔離和清理由 runner 負責，做法跟 GitHub 的機器一樣是「每個 job 一個全新的環境」：

- VM 上不裝 runner，只有 podman 和 `runner/container-runner.sh`。它跟 GitHub 要一份只能用一次的 runner 設定，
  起一個新容器（`ghcr.io/opensource4you/clip-runner`，由 `runner-image` workflow 每週重建），容器裡的 runner 接一個 job。
- job 結束（成功、失敗、被取消都一樣）runner 就退出，容器整個刪掉；job 留下的 process、Gradle daemon、檔案都不會留到下一個 job。
  systemd（`clip-runner@<N>`）接著再起一個新的。
- 容器不掛 host 的任何目錄，所以沒有共用的 Gradle cache，每個 job 都會重新下載 JDK 和相依套件（幾分鐘）。
- 一台機器同時跑幾個 job 由「位置數」（`--slots`）決定；kafka-junit 一台一個。

**同一個 label 底下不能混用兩種形式**：workflow 分不出來，job 排到裝在 host 上的 runner 就沒有隔離了。

## 安全設定（clip 是 public repo，務必先做）

任何人都能對 public repo 開 PR，而 `pull_request` 事件會用 PR 裡的 workflow 檔，
所以有人可以在 PR 裡新增一個 `runs-on: self-hosted` 的 workflow，在 VM 上跑任意程式。

1. 外人的 PR 要 approve 才跑 workflow（網頁在 Settings -> Actions -> General）：
   ```bash
   gh api -X PUT repos/opensource4you/clip/actions/permissions/fork-pr-contributor-approval \
     -f approval_policy=all_external_contributors
   ```
   之後看到外人的 PR 等待 approve 時，先確認沒改到 `.github/` 再按。
2. VM 上不要放任何憑證（SSH key、雲端 token、gh 登入），網路跟內部環境隔開。
   唯一的例外是一次性容器要用的 token（見「安裝」），它只放在 host 上、容器裡看不到。
   不要把它放進開 VM 時的 user data：VM 裡任何程式（包括容器裡的 job）都能從 metadata 服務（169.254.169.254）讀到 user data。
3. log 是公開的，workflow 不要印出任何機密。token 不能用 workflow_dispatch 的 input 傳
   （input 會顯示在 run 頁面），要放在 secrets。

## 需要的工具

安裝用的 script 都會裝好，這裡只是列出來：

- junit（一次性容器）：host 上只要 podman（rootless）、jq、curl。
  JDK 由 workflow 的 `actions/setup-java` 裝在容器裡，其他工具在映像檔裡（`runner/Dockerfile`）。
- e2e：git、python3、zip、podman（rootless 即可），加上 host 上的 JDK（含 `javac`），因為 build 是在 host 上跑 `./gradlew`。
  - 4.2 以後（含 trunk）的 ducker-ak 會自動偵測 docker 或 podman，用 podman 就能跑。
    3.9 到 4.1 的 ducker-ak 只會呼叫 docker，workflow 用 `.github/scripts/kafka/docker-shim.sh` 轉給 podman。
  - Host 上的 JDK 25 可以 build 4.2 以後的分支。3.9 到 4.1 的 Gradle 太舊，不能在 JDK 25 上跑，
    workflow 會用 `actions/setup-java` 另外裝 JDK 21 來 build。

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

## 安裝：一次性容器（kafka-junit）

### 1. token（每台 VM 都要放一份）

`runner/container-runner.sh` 每起一個 runner 都要呼叫 GitHub API，所以 host 上要有一個能建立 runner 的 fine-grained token。兩種選一種：

| | 註冊在 clip（預設） | 註冊在 org |
|---|---|---|
| token 的權限 | Repository access 只選 `clip`，Repository permissions 的 **Administration: Read and write** | Organization permissions 的 **Self-hosted runners: Read and write** |
| `setup-container-runner.sh` 的參數 | 不用加 | `--scope orgs/opensource4you` |
| 其他設定 | 無 | runner group 要允許 public repo，並限定只有 `clip` 能用（Settings -> Actions -> Runner groups） |
| token 外流的後果 | 可以改 clip 的設定（Administration 的範圍很大） | 只能增刪 org 的 runner |

token 外流時，兩種都能註冊假的 runner 去接 job，所以到期日設短一點，外流就立刻撤銷。

**所有容器 runner 的 VM 共用同一顆 token。** token 在 GitHub 上只顯示一次，之後加機器就從已經裝好的機器複製過去
（在自己電腦上執行，token 不會顯示在畫面上，最後印出的數字應該是 93 左右）：

```bash
ssh <已經裝好的機器> 'cat ~/.config/clip-runner/token' \
  | ssh <新機器> 'mkdir -p ~/.config/clip-runner && chmod 700 ~/.config/clip-runner && umask 077 && cat > ~/.config/clip-runner/token && wc -c ~/.config/clip-runner/token'
```

token 到期（或懷疑外流而撤銷）時，建一顆新的，每一台都要換：重新寫入 `~/.config/clip-runner/token` 即可，
不用重啟，下一次起 runner 時就會讀到。沒換的機器會起不了新的 runner（log 裡是 401）。

第一次建 token、或每一台都拿不到舊的時候，才需要下面這一步。

在 VM 上（token 用貼的，不要出現在指令列或 shell 歷史裡）：

```bash
mkdir -p ~/.config/clip-runner && chmod 700 ~/.config/clip-runner
# 出現 token: 之後貼上（終端機用 Ctrl+Shift+V，畫面不會顯示），按 Enter
read -rsp 'token: ' t && (umask 077; printf '%s' "$t" > ~/.config/clip-runner/token); unset t; echo
wc -c ~/.config/clip-runner/token   # 確認不是 0；fine-grained token 大約 93 個字元
```

### 2. 安裝

在 VM 上跑，或貼到開 VM 時的 user data（「發動雲實例」->「設置」->「自訂腳本」，前面加一行 `#!/bin/bash`）。
Fedora 和 Ubuntu 24.04 以上都能用。user data 會用 root 執行，裝給 `fedora` 這個帳號（`--user` 可以改）。先裝再放 token 也可以，runner 會每 10 秒重試。

```bash
# kafka-junit：一個位置，不限制 CPU 和記憶體；註冊在 org 的 runner group clip（id 3）
curl -fsSL https://raw.githubusercontent.com/opensource4you/clip/main/runner/setup-container-runner.sh \
  | bash -s -- --labels kafka-junit --scope orgs/opensource4you --group-id 3
```

重跑會用新的參數蓋掉舊設定，**也會重啟 runner，正在跑的 job 會被中斷**，所以要先確認那台是 Idle。

只是要更新 `run.sh`（repo 裡的 `runner/container-runner.sh` 改了）的話不用重跑安裝，換掉檔案就好，
正在跑的 job 不受影響，下一次起 runner 時生效：

```bash
curl -fsSL https://raw.githubusercontent.com/opensource4you/clip/main/runner/container-runner.sh -o /tmp/run.sh \
  && install -m 755 /tmp/run.sh ~/.local/share/clip-runner/run.sh && rm /tmp/run.sh
```

要在一台機器上切出多個位置時用 `--slots N --cpus N --memory N`。

映像檔第一次推上去之後，要到 org 的 Packages -> `clip-runner` -> Package settings 把它改成 public，VM 才拉得到。
目前只建 x64 的映像檔。

### 固定註冊（VM 上不放長期 token）

上面的做法每個 job 都重新註冊一個 runner，所以 VM 上要有一顆能管理 runner 的 token。
org 的管理員只願意給一次性的註冊 token 時（例如 ASF Infra 的流程），改用固定註冊：runner 只註冊一次、名字固定，
每個 job 還是在新的容器裡跑。先照上面第 2 步安裝（不用放 token），再：

```bash
# 註冊 token 從 org 的 Settings -> Actions -> Runners -> New runner -> New self-hosted runner 頁面拿，1 小時內有效
curl -fsSL https://raw.githubusercontent.com/opensource4you/clip/main/runner/register-container-runner.sh \
  | bash -s -- --url https://github.com/opensource4you --group clip --token <註冊 token>
```

| | 每次註冊 | 固定註冊 |
|---|---|---|
| VM 上的憑證 | 能增刪 org 裡所有 runner 的 token | 只有這個 runner 自己的身分（`registration-<slot>.tar`） |
| runner 的名字 | 每個 job 不同（`<hostname>-<slot>-<時間>`） | 固定（`<hostname>-<slot>`） |
| job 拿得到的東西 | 用過就失效的一次性設定 | 這個 runner 的身分，可以重複用 |

固定註冊時，在容器裡跑的 job 讀得到 runner 的身分，拿走的話可以冒充這個 runner 去接之後的 job，
所以這種 runner 只能給信任的人的 PR 用。另外 runner 不是 ephemeral 的，靠 `--once` 跑完一個 job 就退出，
退出的瞬間 GitHub 有可能剛好再派一個 job 過來，那個 job 會卡到逾時。

### 3. 在 VM 上看狀態

```bash
systemctl --user list-units 'clip-runner@*'
journalctl --user -u 'clip-runner@*' -f
podman ps
```

## 安裝：裝在 host 上的 runner（kafka-e2e）

工具、JDK、runner 一次裝好；一台一個 runner，名字用 VM 的 hostname。
跟 kafka-junit 一樣註冊在 org 的 runner group `clip`，所有 runner 都在同一頁管理：

```bash
# 註冊 token 從 org 的 Settings -> Actions -> Runners -> New runner -> New self-hosted runner 頁面拿
#（頁面上 ./config.sh --token 後面那串；1 小時內有效，可以重複用在好幾台）
# 在 VM 上
curl -fsSL https://raw.githubusercontent.com/opensource4you/clip/main/runner/setup-host-runner.sh \
  | bash -s -- --labels kafka-e2e --url https://github.com/opensource4you --group clip --token <token>
```

要把已經註冊的 runner 換地方（例如從 repo 搬到 org），先在 runner 的目錄移除再重裝：

```bash
cd ~/actions-runner-kafka-e2e
sudo ./svc.sh stop && sudo ./svc.sh uninstall
./config.sh remove --token <移除用的 token>   # runner 頁面上那台的 ... -> Remove 會給
```

## 狀態和結果在哪看

- Runner 狀態（Idle、Active、Offline、label）：
  https://github.com/opensource4you/clip/settings/actions/runners （只有 admin 看得到）
- 每次 run 的 log 和 summary：https://github.com/opensource4you/clip/actions
- 沒登入只看得到 run 的狀態，log、summary 和 artifact 要登入 GitHub 才能看（任何帳號都可以）。
  artifact（test report、ducktape results）保留 14 天。
- 在 VM 上：
  ```bash
  systemctl list-units 'actions.runner.*'          # 裝在 host 上的 runner
  systemctl --user list-units 'clip-runner@*'      # 一次性容器
  podman ps
  ```
