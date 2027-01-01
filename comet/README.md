# comet/

本機工具。GitHub Actions 用的腳本在 [`.github/scripts/comet/`](../.github/scripts/comet/)，兩邊跑的是同一支 `run_tests.sh`。

| 檔案 | 用途 |
|---|---|
| `test-comet.sh` | 用 Podman 把 Comet 原始碼複製進容器，跑官方在 PR 上和合併前跑的測試，不動本機目錄；什麼都不帶就全部跑，照機器的資源自動同時跑幾組；`-t` 指定要跑的組，`-p` 自己決定同時跑幾組，`-s` 進容器單獨跑一個測試；log、測試報告和失敗的測試存在 `~/test-comet/<時間>/` |

需要 podman，還有整個 clip（不能只下載這個檔案）。編譯結果和依賴留在 `~/.cache/test-comet`，第二次之後只編譯有改的部分，要從頭來就刪掉它。

有這些組，每組對應官方 CI 的一個 job。`sql_hive`、`pyarrow`、`delta-build-gate` 和 `benchmark-check` 官方在合併前才跑：

| `-t` | 內容 |
|---|---|
| `rust` | Rust 的 clippy 和測試 |
| `comet` | Comet 自己的 Scala 測試：`comet-scans`、`comet-shuffle`、`comet-exec`、`comet-expressions` |
| `spark` | Spark SQL：`catalyst`、`sql_core-1` 到 `sql_core-4`、`sql_hive-1` 到 `sql_hive-4` |
| `iceberg` | Iceberg：`iceberg-shard-1` 到 `iceberg-shard-4`、`iceberg-extensions`、`iceberg-runtime` |
| `pyarrow` | PyArrow UDF 的測試，每個 Spark 版本一組：`pyarrow-udf-spark-4.0`、`-4.1`、`-4.2` |
| `tpc` | TPC-H 和 TPC-DS 的查詢結果對不對：`tpch`、`tpcds`，每次都會先產生 1 GB 的測試資料 |
| `checks` | 格式檢查（`lint`、`scalafix-syntactic`、各個 Spark 版本的 `lint-java-*`）、`strict-scala-warnings`、`celeborn-*`、`delta-build-gate` 和 `benchmark-check`，用 `--list` 看全部 |
| `nightly` | 官方每天才跑的，不帶 `-t` 時不會跑：其他 Spark 版本的 `spark` 和 `comet`（例如 `sql_core-1-spark3.5`、`comet-exec-spark4.0_2.13`）、其他版本的 `iceberg`（例如 `iceberg-runtime-1.10`）、Delta（`delta-*`）和 Miri（`miri-*`）。每個版本都要另外編譯，第一次會很久 |
| `full` | 上面全部 |
