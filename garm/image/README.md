# clip-kafka image

kafka-e2e 的 runner 原本每次從乾淨的 Ubuntu 開始，光準備就要十幾分鐘到一個多小時，大部分在下載舊版 Kafka。
這裡把不會隨 PR 改變的東西先放進 VM image。

| 放進去 | 不放 |
|---|---|
| 更新過的系統、git、jq、zip、podman | PR 或任何 fork 的程式和編譯結果 |
| 各個還在維護的分支要的舊版 Kafka（`/opt/kafka-packages`） | runner 程式，GARM 開機時裝最新的 |
| 用 trunk 建好的 ducker image 各層 | 憑證、ssh 金鑰 |
| trunk 的 Gradle 套件和編譯快取（`-x test`，沒有測試結果） | 測試結果 |

workflow 看到 `/etc/clip-kafka-image` 和 `/opt/kafka-packages` 才會用這些東西，沒有就照舊全部重抓，所以兩種 image 隨時可以互換。

**舊了會怎樣：** 缺的東西開機後再下載，測試結果不變，只是慢慢變慢。超過 45 天 kafka-e2e 會印一行提醒。
Kafka 發行新版、`tests/docker/Dockerfile` 前面幾行有改，或升級 Gradle 時，早點重做比較划算。

在 GCP 32 核上用 trunk 跑過一次（[#197](https://github.com/opensource4you/clip/actions/runs/53123145884)）：從按下去到開始跑測試 3.7 分鐘，原本中位數是 11.6 分鐘。
其中開 VM 2.3 分鐘，編譯 26 秒，建 ducker image 34 秒。這是最好的情況，PR 改得越多、分支離 trunk 越遠，省得越少。

存一份在 GCP 每月約 US$0.7（14.2 GB，US$0.05/GB），做一次約 16 分鐘、US$1 以內（`n2-standard-16`，標籤 `team=kafka`、`purpose=kafka-e2e-image`）。

## GCP（在 Cloud Shell）

第一次要讓 GARM 讀得到我們自己的 image（只能讀，不能改）：

```bash
gcloud iam roles update garmRunnerManager --project opensourceforyou \
  --add-permissions compute.images.get,compute.images.getFromFamily,compute.images.useReadOnly
```

做 image，第一次和之後重做都是這段：

```bash
curl -fsSL https://github.com/opensource4you/clip/archive/refs/heads/main.tar.gz | tar xz
bash clip-main/garm/image/build-gcp.sh
```

換過去（只要一次，scale set 指的是 family，之後重做會自動用最新的）：

```bash
gcloud compute ssh garm --tunnel-through-iap --project opensourceforyou --zone asia-east1-b --command '
for id in 2 4; do garm-cli scaleset update $id --image projects/opensourceforyou/global/images/family/clip-kafka; done'
```

換回去：同一段，`--image` 改成 `projects/ubuntu-os-cloud/global/images/family/ubuntu-2604-lts-amd64`。

換好、跑過一次沒問題，再用 `gcloud compute images delete` 刪掉更舊的那份。

做到一半斷線的話，再貼一次同一段做 image 的指令，它會找到還開著的那台接著等。

## OpenStack（在 OpenStack 的 `garm`）

做 image，第一次和之後重做都是這段：

```bash
curl -fsSL https://github.com/opensource4you/clip/archive/refs/heads/main.tar.gz | tar xz
sudo bash clip-main/garm/image/build-openstack.sh
```

GARM 的憑證只有 `member` 角色，不能存 image，所以最後一步要自己到後台按「新增即時存檔」，腳本做完會說怎麼按。

最後也會印出換過去和換回來的指令。每次都存成同一個名字 `clip-kafka`，GARM 會拿最新的那份，所以也只要換一次。
