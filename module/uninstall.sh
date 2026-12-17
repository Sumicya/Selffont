#!/system/bin/sh
# 卸载时撤销模块在系统外留下的 Firefox GeckoView 调试配置。
# Magisk 与 KernelSU 均在移除模块时执行 uninstall.sh。
MODDIR=${0%/*}
[ -n "$MODDIR" ] || MODDIR=.
if [ -f "$MODDIR/firefox.sh" ]; then
    sh "$MODDIR/firefox.sh" remove
else
    echo "Selffont: 找不到 firefox.sh，跳过 GeckoView 状态恢复" >&2
fi
