#!/system/bin/sh
# 网页视图（Via 等）走谷歌字体服务，不读 Magisk 盖在 /system/fonts 的色字。
# 系统目录已经挂上仍豆腐，是这一层，不是没刷。
#
# 用法：sh gms-fonts.sh [status|block|restore]
#   status   打印上次动作
#   block    关掉 FontsProvider / 更新调度，清 /data/fonts 与 GMS 字体目录（安装默认）
#   restore  重新启用那两个组件（已删的下载字体不回滚）
#
# 只动 fonts 这两个组件，不动整个 GMS。与 PIF 可能冲突。
# 夹具：SELFFONT_GMS_ROOT 换根；SELFFONT_PM 换 pm。不许扫宿主机 /data。
set -u
ROOT=${SELFFONT_GMS_ROOT:-}
PM=${SELFFONT_PM:-pm}
PROVIDER='com.google.android.gms/com.google.android.gms.fonts.provider.FontsProvider'
UPDATER='com.google.android.gms/com.google.android.gms.fonts.update.UpdateSchedulerService'
STATE=$ROOT/data/adb/selffont-gms-fonts.state
FONTS=$ROOT/data/fonts

users() {
    found=0
    for up in "$ROOT"/data/user/*; do
        [ -d "$up" ] || continue
        echo "${up##*/}"
        found=1
    done
    [ "$found" = 1 ] || echo 0
}

pm_do() {  # $1=disable|enable  $2=component
    if [ "$PM" = pm ] && ! command -v pm >/dev/null 2>&1; then
        echo "Selffont: 没有 pm，跳过 $1 $2"
        return 0
    fi
    uid=
    for uid in $(users); do
        "$PM" "$1" --user "$uid" "$2" 2>/dev/null || "$PM" "$1" "$2" 2>/dev/null || true
    done
}

clear_downloaded() {
    mkdir -p "$FONTS" 2>/dev/null || true
    rm -rf "$FONTS"/* 2>/dev/null || true
    for d in \
        "$ROOT"/data/data/com.google.android.gms/files/fonts \
        "$ROOT"/data/user/*/com.google.android.gms/files/fonts
    do
        [ -d "$d" ] || continue
        rm -rf "$d" 2>/dev/null || true
    done
}

stop_web() {
    [ -z "$ROOT" ] || return 0
    command -v am >/dev/null 2>&1 || return 0
    am force-stop mark.via 2>/dev/null || true
    am force-stop mark.via.gp 2>/dev/null || true
    am force-stop com.android.webview 2>/dev/null || true
    am force-stop com.google.android.webview 2>/dev/null || true
}

write_state() {
    mkdir -p "${STATE%/*}" 2>/dev/null || true
    printf '%s\n' "$1" > "$STATE" || true
}

case "${1:-status}" in
    status)
        if [ -f "$STATE" ]; then echo "Selffont:gms-fonts=$(cat "$STATE")"
        else echo "Selffont:gms-fonts=off"
        fi
        ;;
    block)
        pm_do disable "$PROVIDER"
        pm_do disable "$UPDATER"
        clear_downloaded
        stop_web
        write_state block
        echo "Selffont: 已挡网页字体服务"
        ;;
    restore)
        pm_do enable "$PROVIDER"
        pm_do enable "$UPDATER"
        write_state restore
        echo "Selffont: 已恢复网页字体服务（下载字库不回滚）"
        ;;
    *)
        echo '用法：gms-fonts.sh [status|block|restore]' >&2
        exit 2
        ;;
esac
