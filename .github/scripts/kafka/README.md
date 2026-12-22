# .github/scripts/kafka/

GitHub Actions 用的腳本（`.github/workflows/kafka-*.yml`、`publish-results.yml`）。本機工具在 [`kafka/`](../../../kafka/)。

| 檔案 | 用途 |
|---|---|
| `check_gradle_command.sh` | 檢查 workflow 輸入的 Gradle 指令只含 task、`--tests`、`-P`、少數 flag |
| `ducktape_log_digest.py` | 把 ducktape 的 results 濃縮成只剩 WARN / ERROR / FATAL 和 stack trace 的 log (重複的合併)，`kafka/test-kafka-e2e.sh` 用來產生要上傳檢查的 bundle |
| `ducker_sizing.sh` | 依可用記憶體 (扣掉容器儲存的 tmpfs，`CONTAINER_STORAGE_TMPFS_GB`) 和 CPU 決定 ducker 容器數、ducktape `--max-parallel` 和容器的記憶體上限 (`DUCKER_RUN_MEMORY`)；kafka-e2e 和本機的 `kafka/test-kafka-e2e.sh` 共用 |
| `native_build_args.sh` | native 模式 build ducker image 要帶的 build arg：把 Dockerfile 寫死 aarch64 的 `GRAALVM_URL` 換成這台機器的架構；kafka-e2e 和本機的 `kafka/test-kafka-e2e.sh` 共用 |
| `count_tests.sh` | 估計這次會跑幾個 ducktape 測試（數 `def test_`、`@parametrize` 和 `@matrix`，不啟動 ducktape）；kafka-e2e 的 plan job 用來決定開多大的 VM |
| `resolve_tests.sh` | 把測試名稱（檔名、Class、Class.method、method）解析成 ducktape 路徑；kafka-e2e 的 `tc_paths` 和本機 `kafka/test-kafka-e2e.sh` 的 `-t` 共用 |
| `docker-shim.sh` | kafka-e2e 把它裝成 PATH 裡的 `docker`，讓只會呼叫 docker 的 ducker-ak（3.9 到 4.1）改用 podman |
| `junit_failures.py` | 讀 JUnit XML，列出失敗 / flaky 的測試，`--summary` 給 `GITHUB_STEP_SUMMARY` |
| `ducktape_summary.py` | 讀 ducktape `report.json`，產 `GITHUB_STEP_SUMMARY`：統計、失敗 / flaky 的測試，和 `@cluster(num_nodes)` 要得比實際用得多的測試 (KAFKA-21758)，以及最慢的 10 個測試 |
| `ducktape_failed_dirs.py` | 讀 ducktape `report.json`，列出失敗 / flaky 的測試的結果目錄；kafka-e2e 用來另外打包只有失敗測試的小 artifact (`e2e-failed-results`) |
| `e2e_progress.py` | 整理 kafka-e2e 的 console：`build` 把 ducker image 的每個 Dockerfile STEP 收成 group；`test` 每個測試結束印一行 `[done/total] 結果 test (耗時)`，失敗的附錯誤，很久沒進度時印還在跑的測試。只讀 stdin，完整輸出照樣寫進 `e2e.log` |
| `junit_durations.py` | 讀 JUnit XML，輸出各 class 和 method 的耗時（CSV），`publish-results` 用 |
| `ducktape_durations.py` | 讀 ducktape `report.json`，輸出每個測試的狀態和耗時（CSV），`publish-results` 用 |
| `ducktape_joblog.py` | 沒有 artifact 時（runner 被外部關掉，後面的步驟全部被跳過）從 kafka-e2e 的 job log 重建 `summary.md` 和 `tests.csv`，`publish-results` 用 |
| `runner_stop_watch.sh` | 診斷用：runner 的 systemd service 在測試中途被停掉或重啟時，把當下的 systemd job、journal 和 apt 紀錄印到 console（VM 之後就被刪掉，事後查不到）；kafka-e2e 和 kafka-junit 的 Run tests 放背景跑 |
| `neigh_table_watch.sh` | 診斷用：記錄 kernel 鄰居表 (ARP / NDP) 的用量，確認是不是容器太多把表撐滿 (`gc_thresh3`)：`watch` 在 kafka-e2e 的 Run tests 放背景每 10 秒取樣，`report` 印最高用量、`table_fulls` 和 dmesg 的 overflow 訊息，`summary` 印一行給 `GITHUB_STEP_SUMMARY`。只看不改設定 |
| `disk_io_watch.sh` | 診斷用：記錄磁碟的 util、寫的 await、flush 延遲 (`/proc/diskstats`) 和 IO 壓力 (`/proc/pressure/io`)，看建 / 刪 partition 很慢時是不是碟頂滿了：`watch` 在 kafka-e2e 的 Run tests 放背景每 10 秒取樣，`report` 印磁碟資訊 (大小、容器儲存在哪顆碟)、容器儲存最多用了多少 (環境變數 `DISK_IO_GRAPHROOT`，看 tmpfs 的大小夠不夠) 和最忙的時段，`summary` 印一行給 `GITHUB_STEP_SUMMARY`。只看不改設定 |
