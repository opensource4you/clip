# kafka/

本機工具。GitHub Actions 用的腳本在 [`.github/scripts/kafka/`](../.github/scripts/kafka/)。

| 檔案 | 用途 |
|---|---|
| `test-kafka.sh` | 用 Podman 把 Kafka 原始碼複製進容器跑測試，不動本機目錄；`-t` 只給測試名稱就能跑，`-p`、`-r` 可同時開多個容器重複跑，驗證測試是否穩定；跑完列出最慢的測試，每輪的耗時存在 `run-<編號>/times.tsv` |
| `test-kafka-e2e.sh` | 把 Kafka 原始碼 rsync 到工作目錄後跑 ducktape 系統測試，不動本機目錄；`-t` 只給測試名稱就能跑，`-r` 用 `--repeat` 驗證測試是否穩定，`--native` 用 native binary 跑 broker；結果、摘要和打包檔存在 `~/test-kafka/e2e-<時間>/` |
| `test-kafka-jmh.sh` | 用 Podman 把 Kafka 原始碼複製進容器，把 JMH benchmark 各跑一次確認跑得起來（冒煙測試，不量效能），不動本機目錄；`-t` 指定 benchmark，`-j` 設定同時跑幾個；結果和每個 benchmark 的 log 存在 `~/test-kafka/jmh-<時間>/` |
| `start_kafka_dist.sh` | 從 release tarball 在本機起 KRaft cluster（多 controller / broker） |
| `scan_cve.sh` | 從任一 git ref 建 release tarball，用 grype 掃 `libs/` |
| `find_slow_tests.py` | 讀 JUnit XML，列出最慢的測試方法 |
