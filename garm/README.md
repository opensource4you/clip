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

## 1. 做 runner 的映像檔

用乾淨的 Fedora cloud image 開一台暫時的 VM，跑 `build-runner-image.sh`，關機後做 snapshot，記下 snapshot 的 ID。

## 2. 安裝 GARM

在 `garm` 上（2 核 / 4 GB，和 runner 同一個網路，security group 只讓 runner 的網段連 9997）：

```bash
sudo install -d -m 700 /etc/garm
sudo vi /etc/garm/clouds.yaml     # application credential，不要貼到別的地方
sudo ./setup-garm.sh --network-id <網路 ID> --url http://<內網 IP>:9997
```

## 3. 接上 GitHub

```bash
garm-cli init --name clip --url http://<內網 IP>:9997
read -rs PAT        # 貼上 PAT 後按 Enter，不會顯示也不進 history
garm-cli github credentials add --name clip-pat --description "runner 管理" \
  --auth-type pat --pat-oauth-token "$PAT" --endpoint github.com
unset PAT
garm-cli org add --name opensource4you --credentials clip-pat --random-webhook-secret
```

## 4. 建立 scale set

```bash
garm-cli scaleset add --org <org 的 ID，garm-cli org list> \
  --provider-name openstack --image <snapshot ID> --flavor <flavor 名稱> \
  --name kafka-junit --runner-group clip --runner-prefix kafka-junit \
  --min-idle-runners 0 --max-runners 2 --enabled
```

workflow 用 `runs-on: kafka-junit`（scale set 的名字）。

## 除錯

```bash
journalctl -u garm -f
garm-cli scaleset runner list <scale set ID>
garm-cli runner show <runner 名稱>      # 看開機每一步的狀態訊息
```
