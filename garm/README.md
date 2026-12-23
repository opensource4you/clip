# 動態 runner（GARM）

有 job 排隊時才在 OpenStack 開一台 VM 當 runner，跑完就刪掉。由 `garm` 這台小 VM 上的
[GARM](https://github.com/cloudbase/garm) 負責，用 Scale Sets 模式：GARM 主動向 GitHub 問有沒有 job，不用對外開 port。

憑證放哪裡：

| | `garm` | runner VM |
|---|---|---|
| GitHub PAT（org 的 Self-hosted runners 讀寫） | 有 | 沒有 |
| OpenStack application credential | 有 | 沒有 |
| 一次性的 runner 識別證 | 經手 | 有，只能用一次 |

user data 裡只有一張短效（約 25 分鐘）的開機憑證，只能讓那台 VM 向 GARM 領自己的識別證。長期的憑證不放 user data。

`garm` 是整套裡最重要的一台：不對外開放連線、ssh 只給管理的人、上面不裝別的東西、不跑測試。

## 目前的設定

- `garm`：`d1.medium`（2 核 / 4 GB），Fedora，在 `public` 網路上，只有公開 IP。
- runner 用乾淨的 `Ubuntu-26.04`（雲端提供的公開映像檔），沒有另外做映像檔；runner 程式由 GARM 在開機時下載，
  缺的工具由 workflow 自己裝。代價是從排隊到開始跑大約 4 分鐘。
  - 不用 Fedora：根目錄是 btrfs，e2e 大量 fsync 時會把整台卡住，見 `.github/self-hosted-runner.md`。
  - 雲端會不定期換新映像檔，舊的會被停用（例如 `Ubuntu-26.04-old`）。scale set 記的是映像檔 ID，
    換了之後 runner 會開不起來，要用 `garm-cli scaleset update <scale set ID> --image <新的 ID>` 改過去。
- `garm` 和 runner 都在 `default` 安全性群組。群組內互通，所以 runner 連得到 `garm` 的 9997；
  9997 沒有對外開放，也不能開。
- runner 和 GARM 之間目前走 HTTP（還沒加 TLS）。

| scale set | flavor | 最多幾台 |
|---|---|---|
| `kafka-junit` | `d1.4xlarge`（32 核 / 64 GB） | 2 |
| `kafka-e2e` | `d1.4xlarge`（32 核 / 64 GB） | 2 |
| `kafka-e2e-small` | `d1.2xlarge`（16 核 / 32 GB） | 3 |

e2e 有兩種大小，跑的人在 `kafka-e2e` workflow 的 `machine` 選：`openstack-16c-32g` 用 `kafka-e2e-small`，`openstack-32c-64g`（預設）用 `kafka-e2e`。

runner 的 flavor 都是每核 2 GB。e2e 卡的是 CPU：每核只能放 1.5 個 ducker 容器，再多 SASL_SSL 測試就會
startup timeout (見 `.github/scripts/kafka/ducker_sizing.sh`)，每核實際用約 1.35 GB (容器 1.05 GB 加 ducker01 0.3 GB)，
再多的記憶體用不到。以前 large 用 `d1.6xlarge`（48 核 / 160 GB），每台約有 100 GB 閒著，還讓記憶體配額只夠開一台。

配額是 208 vCPU / 512 GB。`garm` 和專案裡其他固定的 VM 用掉 68 GB，剩 444 GB 給 runner，
全部開滿 (2 junit + 2 e2e + 3 e2e-small) 是 176 vCPU / 352 GB，記憶體夠，要看的是 vCPU：
176 加上固定 VM 的 vCPU 不能超過 208。

開不起來的那台 job 會繼續排隊，等前面有一台跑完才輪得到。
專案裡多了固定的 VM，或要再調高上限之前，先重算一次。

## 從頭安裝

### 1. 安裝 GARM

在 `garm` 上。先在 OpenStack 後台建一組 application credential（角色 `member`，不勾「不受限制」），下載 `clouds.yaml` 放上去：

```bash
sudo install -d -m 700 /etc/garm
sudo install -m 600 -o root ~/clouds.yaml /etc/garm/clouds.yaml && rm ~/clouds.yaml
curl -fsSLO https://raw.githubusercontent.com/opensource4you/clip/main/garm/setup-garm.sh && chmod +x setup-garm.sh
sudo ./setup-garm.sh --network-id <public 網路的 ID> --url http://<garm 的 IP>:9997
```

### 2. 初始化、接上 GitHub

啟動後馬上初始化：第一個連上的人可以設定管理員。

```bash
garm-cli init --name clip --url http://<garm 的 IP>:9997
read -rs PAT        # 貼上 PAT 後按 Enter，不會顯示也不進 history
garm-cli github credentials add --name clip-pat --description "runner management" \
  --auth-type pat --pat-oauth-token "$PAT" --endpoint github.com
unset PAT
garm-cli org add --name opensource4you --credentials clip-pat --random-webhook-secret
```

PAT 是 fine-grained token：Resource owner 選 `opensource4you`，Organization permissions 只開 Self-hosted runners 的 Read and write。

`garm-cli org show <ID>` 的 `Pool manager running` 要一兩分鐘才會變成 `true`，不用急著重啟。

### 3. 建立 scale set

```bash
garm-cli scaleset add --org <org 的 ID，garm-cli org list> \
  --provider-name openstack --image <映像檔 ID> --flavor d1.4xlarge \
  --name kafka-junit --runner-group clip --runner-prefix kafka-junit \
  --min-idle-runners 0 --max-runners 1 --enabled
```

workflow 用 `runs-on: kafka-junit`（scale set 的名字）。換規格或上限：

```bash
garm-cli scaleset update <scale set ID> --flavor d1.4xlarge
garm-cli scaleset update <scale set ID> --max-runners 2
```

## 除錯

```bash
sudo journalctl -u garm -f
garm-cli scaleset runner list <scale set ID>
garm-cli runner show <runner 名稱>      # 看開機每一步的狀態訊息
```
