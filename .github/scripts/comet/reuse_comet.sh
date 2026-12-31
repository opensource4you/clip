# shellcheck shell=bash
# 給 run_tests.sh 複製的那份 local-ci.sh 用的。
# 它準備 Iceberg 和 Spark 時會各自用 Maven 編譯一次 Comet，這裡改成拿 run_tests.sh 已經編譯好的 (在 CLIP_M2)，
# 省掉兩次重複的編譯。Spark 或 Scala 版本跟編譯好的不一樣時，還是照原本的編譯。
eval "original_$(declare -f install_comet)"
install_comet() {
    local spark="" scala=2.13 arg built="$CLIP_M2/org/apache/datafusion" repo="$HOME/.m2/repository/org/apache"
    for arg in "$@"; do
        case "$arg" in
            -Pspark-*) spark=${arg#-Pspark-} ;;
            -Pscala-*) scala=${arg#-Pscala-} ;;
        esac
    done
    if [ ! -d "$built/comet-spark-spark${spark}_$scala" ]; then
        original_install_comet "$@"
        return
    fi
    say "using the Comet built in the first step"
    rm -rf "$repo/datafusion"
    mkdir -p "$repo"
    cp -a "$built" "$repo/"
}
