#!/system/bin/sh
# 卸载时按备份与内容校验恢复/撤销模块写入的 Firefox GeckoView 配置和调试应用状态。
# Magisk 与 KernelSU 均在移除模块时执行 uninstall.sh。
MODDIR=${0%/*}
[ -n "$MODDIR" ] || MODDIR=.
if [ -f "$MODDIR/firefox.sh" ]; then
    sh "$MODDIR/firefox.sh" remove
else
    echo "Selffont: 找不到 firefox.sh，跳过 GeckoView 状态恢复" >&2
fi
