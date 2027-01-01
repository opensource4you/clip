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
# 其他版本的 Spark 和 Iceberg：Comet 已經用那個版本編譯好放在 CLIP_REPO，sbt 和 Gradle 都從那裡拿，不碰 ~/.m2，
# 這樣好幾個版本才能同時準備
if [ -n "${CLIP_REPO:-}" ]; then
    # shellcheck disable=SC2034  # 後面清理時用的
    MAVEN_REPO="$CLIP_REPO"
    build_native() { :; }
    install_comet() {
        local arg key="" scala=""
        for arg in "$@"; do
            case "$arg" in
                -Pspark-*) key=${arg#-Pspark-} ;;
                -Pscala-*) scala=${arg#-Pscala-} ;;
            esac
        done
        compgen -G "$CLIP_REPO/org/apache/datafusion/comet-spark-spark${key}_${scala:-*}" > /dev/null || die "no Comet for $* in $CLIP_REPO"
        say "using the Comet built for Spark $key"
    }
    eval "original_$(declare -f gradlew)"
    gradlew() { original_gradlew "-Dmaven.repo.local=$CLIP_REPO" --init-script "$CLIP_SCRIPTS/test_parallelism.gradle" "$@"; }
fi
