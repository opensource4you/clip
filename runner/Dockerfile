# 社群 VM 上一次性 runner 用的映像檔：GitHub 官方的 runner 加上 workflow 會用到的工具。
# JDK 由 workflow 的 actions/setup-java 裝，這裡不放。
# 由 .github/workflows/runner-image.yml 每週重建並推到 ghcr.io/opensource4you/clip-runner，
# 這樣 runner 程式的版本才跟得上（太舊的 runner GitHub 不派 job）。
FROM ghcr.io/actions/actions-runner:latest

USER root
RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 zip \
    && rm -rf /var/lib/apt/lists/*
USER runner
# 官方映像檔沒有設 locale，JVM 會用 US-ASCII：javac 讀不了原始碼裡的非 ASCII 字元，
# 測試裡的非 ASCII 字串也會變成 ??（DumpLogSegmentsTest 因此失敗）
ENV LANG=C.UTF-8 LC_ALL=C.UTF-8
