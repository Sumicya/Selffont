#!/system/bin/sh
# Selffont 网页字体判据：一条命令分清「模块没挂上」「网页进程看不见」「看得见却没选中」。
#
# 为什么要有它（2026-12-13 真机：NyaZygisk 477 上系统换了字、网页没换）：
#   本模块换字只有两处落点：
#     · 框架配置（font_fallback*.xml / fonts_base.xml / fonts_ule.xml）——system_server 与
#       应用里的 Typeface 读，系统界面换字就是这条在起作用；
#     · 库存 /system/etc/fonts.xml——Skia 读，网页（Chromium / WebView 渲染进程）与 Flutter
#       走这条（skia/ext/font_utils.cc 的 fontmgr_factory 在 Android 上返回
#       SkFontMgr_New_Android(nullptr)，解析器把路径写死成 /system/etc/fonts.xml）。
#   两条路都要求**读它的那个进程自己看得见模块挂载**。网页渲染进程常被放进独立 mount
#   namespace；能不能看见，由 Zygisk 实现决定，不由字体文件决定。
#   NyaZygisk 上游 d09fb454（2026-12-13，PR #91）起多了「子进程 unshare 之后再把残留模块挂载
#   摘一遍」的清理（clean_module_mount_traces），它只按挂载来源与路径判要不要摘，不豁免 /font。
#   v2.7（1bb0d706）与 38cb3b7 不含这一步；装机版本是否含它要先核实（见 docs）。
#   若装的是含它的版本，会出现一种假象：系统界面换了字，网页没换。
#   这条命令不改任何东西，只把三处进程视图里的事实摆出来，并给出结论。
#
# 用法（在手机上跑，必须 root）：
#   su -c 'sh /data/local/tmp/sf-fonts.sh'         三处视图 + 结论
#   su -c 'sh /data/local/tmp/sf-fonts.sh --log'   另附挂载相关 logcat（只读）
#
# 本脚本刻意不用 2>/dev/null 闷掉读不到的地方：读不到就明说读不到，结论才可信。

R=${SELFFONT_ROOT:-}                                   # 夹具用的根前缀；真机为空
FAKE=${SELFFONT_FAKE_ROOT:-0}
MARK=Selffont-                                         # 插入行与字件的共同标记
MOD=${R}${SELFFONT_MODULES:-/data/adb/modules}/selffont
STATE=$R${SELFFONT_SKIA_STATE:-/data/adb/selffont-skia.state}
SELFTEST=$R/data/adb/selffont-selftest.log
WITH_LOG=0
case ${1:-} in
    '') ;;
    --log) WITH_LOG=1 ;;
    *) printf '未知参数：%s\n用法：sh sf-fonts.sh [--log]\n' "$1"; exit 2 ;;
esac

printf 'Selffont 网页字体判据  %s\n' "$(date +%Y-%m-%dT%H:%M:%S%z)"

if [ "$FAKE" != 1 ] && [ "$(id -u)" != 0 ]; then
    printf '\n[停] 当前不是 root。/proc/<pid>/root 只有 root 读得到，\n'
    printf '     非 root 跑出来的「看不见」不算结论。请用 su。\n'
    exit 3
fi

hr() { printf '\n==================== %s\n' "$1"; }
say() { printf '  %s\n' "$*"; }

# 一个文件里出现几行本模块的字件名。文件不在就是 0（不猜、也不当成错误）。
count_hits() {
    if [ ! -f "$1" ]; then echo 0; return; fi
    c=$(grep -c -F "$MARK" "$1")
    case $c in ''|*[!0-9]*) c=0 ;; esac
    echo "$c"
}

# 一个目录里以本模块字件名开头的文件数。目录不在就是 0。
count_files() {
    n=0
    if [ -d "$1" ]; then
        for f in "$1"/*; do
            [ -f "$f" ] || continue
            case ${f##*/} in
                "$MARK"*) n=$((n + 1)) ;;
            esac
        done
    fi
    echo "$n"
}

# 某个 pid 看到的根（/proc/<pid>/root 是内核按它那份挂载表解析出来的）。
root_of() { printf '%s/proc/%s/root' "$R" "$1"; }

# skia 开关的生效值：口径与 module/skia.sh 的 state() 相同（状态文件的 ver 必须等于当前版本）。
state_eff() {
    st=''; ver=''; cur=''
    [ -f "$STATE" ] && st=$(sed -n 's/^mode=//p' "$STATE" | tail -n 1) && ver=$(sed -n 's/^ver=//p' "$STATE" | tail -n 1)
    [ -f "$MOD/module.prop" ] && cur=$(sed -n 's/^version=//p' "$MOD/module.prop" | head -n 1)
    if [ -n "$st" ] && [ "$ver" = "$cur" ]; then
        case $st in off) echo off ;; *) echo on ;; esac
    else
        echo on
    fi
}

hr '① 模块与开关'
if [ -f "$MOD/module.prop" ]; then
    say "模块 id=$(sed -n 's/^id=//p' "$MOD/module.prop") 版本=$(sed -n 's/^version=//p' "$MOD/module.prop")"
else
    say "[读不到] $MOD/module.prop（模块没装，或 id 不是 selffont）"
fi
say "模块内字件 $(count_files "$MOD/system/fonts") 个（$MARK*）"
if [ -f "$STATE" ]; then
    say "skia 状态文件：$(sed -n 's/^mode=//p' "$STATE" | tail -n 1) / ver=$(sed -n 's/^ver=//p' "$STATE" | tail -n 1)"
else
    say 'skia 状态文件：没有（默认 on）'
fi
say "skia 生效值：$(state_eff)"
# 真机上这几份判据脚本不会自己出现在 /data/local/tmp，装完要手动推一次；方向写在这里，
# 免得下次又对着「文件不存在」猜是谁没装。
if [ "$FAKE" != 1 ] && [ "${SELFFONT_REPO:-}" != 1 ]; then
    say '（真机运行：本脚本与 probe_device.sh 在仓库 tools/ 下，'
    say '  用 adb push tools/sf-fonts.sh /data/local/tmp/ 或管理器跑仓库版本）'
fi
if [ -f "$SELFTEST" ]; then
    say "安装自检（末尾几行）："
    tail -n 6 "$SELFTEST" | while IFS= read -r line; do
        printf '    %s\n' "$line"
    done
else
    say "[读不到] $SELFTEST（装的不是本模块出包，或装完没写日志）"
fi

hr '② 本 shell 的视图（模块挂上时这里就该看得见）'
if [ -f "$R/system/etc/fonts.xml" ]; then
    OWN=$(count_hits "$R/system/etc/fonts.xml")
    say "/system/etc/fonts.xml：$MARK 行 $OWN"
else
    OWN=0
    say '[不存在] /system/etc/fonts.xml（这台机器没有 Skia 那份配置）'
fi
say "/system/fonts：$MARK* 字件 $(count_files "$R/system/fonts") 个"
for dir in system system_ext product; do
    for name in font_fallback.xml fonts_base.xml fonts_ule.xml; do
        p=$R/$dir/etc/$name
        [ -f "$p" ] || continue
        say "/$dir/etc/$name：$MARK 行 $(count_hits "$p")"
    done
done

hr '③ 进程视图（网页渲染进程读的是它自己那份挂载表）'
INI=$(root_of 1)
say "init(1)：/system/etc/fonts.xml 里 $MARK 行 $(count_hits "$INI/system/etc/fonts.xml")；/system/fonts 里字件 $(count_files "$INI/system/fonts") 个"
RENDERERS=''
if [ -n "${SELFFONT_PIDS:-}" ]; then
    RENDERERS=$(printf '%s\n' $SELFFONT_PIDS)
else
    for d in "$R"/proc/[0-9]*; do
        [ -d "$d" ] || continue
        [ -f "$d/cmdline" ] || continue
        cmd=$(tr '\0' ' ' < "$d/cmdline")
        case $cmd in
            *sandboxed_process*|*webview_zygote*) RENDERERS="$RENDERERS ${d##*/}" ;;
        esac
    done
fi
TOTAL=0; SEEN=0; BLIND=0
for pid in $RENDERERS; do
    TOTAL=$((TOTAL + 1))
    pr=$(root_of "$pid")
    cmd=$(tr '\0' ' ' < "$R/proc/$pid/cmdline")
    short=$(printf '%s' "$cmd" | cut -c 1-64)
    h=$(count_hits "$pr/system/etc/fonts.xml")
    nf=$(count_files "$pr/system/fonts")
    if [ "$h" -gt 0 ]; then
        SEEN=$((SEEN + 1)); tag=看得见
    else
        BLIND=$((BLIND + 1)); tag=看不见
    fi
    say "pid $pid [$tag] $MARK 行 $h / 字件 $nf  ← $short"
    if [ "$TOTAL" -ge 5 ]; then
        say "（只列前 5 个；共 $TOTAL 个或更多）"
        break
    fi
done
if [ "$TOTAL" = 0 ]; then
    say '没有正在运行的网页渲染进程（--type=renderer / sandboxed_process / webview_zygote 都没找到）'
    say '先打开出问题的那一页，再跑一次这条命令。'
fi

hr '④ 本模块的挂载点（只作记录，不是判据——见下面 2026-12-13 真机纠正）'
# ⚠️ 2026-12-13 真机实测，本段原来那句判据是**不完整的**，已改：
#   原判据写「挂载点含 /font ⇒ NyaZygisk 的字体救援会命中 ⇒ 网页看得见」。
#   真机结果：`KSU on /system/fonts type overlay` 明明含 /font，webview_zygote 仍然看不见。
#   原因是救援与清理在**两条不同的路**上（NyaZygisk 源码）：
#     · module.cpp `abort_zygote_unmount()` 的 /font 救援保护的是 **zygote 自己**，
#       它只在 `nativeForkAndSpecialize_pre` 那条路上被调用；
#     · `webview_zygote` 走的是 `app_specialize_pre` 里的 `DO_REVERT_UNMOUNT`，
#       unshare 时进入干净命名空间（Clean）；
#     · 上游 d09fb454（2026-12-13）起，hook.cpp 还会在 unshare **之后**调
#       `clean_module_mount_traces()` 摘模块挂载，且不豁免 /font。v2.7 与 38cb3b7 没有这一步。
#   所以：**装有 d09fb454 的版本上，字体覆盖会被这一步摘掉**；没有它的版本，原因未定论（见 docs）。
#   是否含 d09fb454 取决于装机的实际二进制，不取决于挂载点长什么样。
# 这一段仍然留着，因为它记录了实际的挂载形态（overlay 来源、lowerdir 顺序），
# 排查「同一份文件被别的模块盖住」时有用。mount 只读。
if command -v mount >/dev/null 2>&1; then
    _mp=$(mount 2>/dev/null | grep -F selffont || true)
    if [ -n "$_mp" ]; then
        printf '%s\n' "$_mp" | while IFS= read -r line; do say "$line"; done
        _hasfont=0
        printf '%s\n' "$_mp" | grep -qE '/system/fonts|/font' && _hasfont=1
        if [ "$_hasfont" = 1 ]; then
            say "⇒ 含 /font：zygote 自身的字体救援会命中（abort zygote unmount）；WebView 子进程的清理路径（d09fb454 及之后）不豁免 /font，见 docs"
        else
            say "⇒ 不含 /font：救援**不会**命中，zygote 与网页子进程会被摘成干净视图"
        fi
    else
        say '[读不到] mount 输出里没有 selffont 字样（可能用了 overlay/别的挂法）'
        say '  改看 /proc/self/mountinfo：'
        grep -F selffont "$R/proc/self/mountinfo" 2>/dev/null | head -n 10 \
            | while IFS= read -r line; do printf '    %s\n' "$line"; done
    fi
else
    say '没有 mount 命令'
fi

hr '⑤ 排除列表（被排除的应用会拿到干净命名空间）'
CFG=$R/data/system_de/nyazygisk/config.prop
if [ -f "$CFG" ]; then
    got=0
    while IFS= read -r line; do
        case $line in
            exclude_apps=*|exclude_unmount=*) say "$line"; got=1 ;;
        esac
    done < "$CFG"
    [ "$got" = 1 ] || say '（config.prop 里没有 exclude_apps / exclude_unmount：没有排除任何应用）'
else
    say "没有 $CFG（不是 NyaZygisk，或工作目录不同）"
    say 'KernelSU 自带卸载看管理器里该应用的「卸载模块」开关；开着它的应用一样会看不见模块字件。'
fi

ST=$(state_eff)
hr '⑥ 结论'
if [ ! -f "$R/system/etc/fonts.xml" ]; then
    say '这机器没有 /system/etc/fonts.xml：Skia 那条路不存在，网页字体只由框架配置与页面自己决定。'
    say '系统界面换了字而网页没换时，先抓页面自己指定了什么家族（devtools 的 computed font-family）。'
elif [ "$OWN" = 0 ] && [ "$ST" = off ]; then
    say 'skia=off：库存 fonts.xml 那条路是关的，网页与 Flutter 都不会变字。'
    say "开：su -c 'sh /data/adb/modules/selffont/skia.sh on'，然后重启。"
elif [ "$OWN" = 0 ]; then
    say '模块自身没挂上：本 shell 视图里 /system/etc/fonts.xml 没有我们的行。'
    say '先解决挂载（模块已启用、已重启、没有被「卸载模块」），字体选择无从谈起。'
elif [ "$TOTAL" = 0 ]; then
    say "模块已挂上（$OWN 行），但这次没看到网页渲染进程：先打开出问题的那一页再跑一次。"
elif [ "$BLIND" -gt 0 ]; then
    say "网页进程看不见模块挂载（$BLIND/$TOTAL）：问题在命名空间，不在字体文件。"
    say '源码依据（NyaZygisk loader/src/injector/hook.cpp 的 unshare 钩子）：'
    say '  带 DO_REVERT_UNMOUNT 的进程（webview_zygote 就是）在 unshare 时进入干净命名空间（Clean）。'
    say '  上游 d09fb454（2026-12-13，PR #91）起，unshare 之后还会调 clean_module_mount_traces()，'
    say '  把模块挂载从它自己的命名空间里摘掉，且不豁免 /font；v2.7 与 38cb3b7 不含这一步。'
    say '⇒ 若本机 NyaZygisk 含 d09fb454，字体覆盖会在这一步被摘；若不含，原因在别处（未定论，见 docs）。'
    say '先查那个应用的「卸载模块」与 ⑤ 的 exclude_unmount；改完重启该应用即可，不必重启整机。'
else
    say "网页进程看得见模块挂载（$SEEN/$TOTAL），$MARK 行也插在 /system/etc/fonts.xml 里。"
    say '那么问题在选择：页面 CSS 指定的家族，或网页自带 webfont（@font-face）优先于系统字体。'
    say '记下那一页的地址与 computed font-family，再决定要不要动字体侧。'
fi

if [ "$WITH_LOG" = 1 ]; then
    hr '⑦ 挂载相关 logcat（只读）'
    if command -v logcat >/dev/null; then
        logcat -d -v brief | grep -iE 'ZygiskContext|zygiskd|MountNamespace|unmount|fonts\.xml' | tail -n 40
    else
        say '没有 logcat 命令'
    fi
fi

printf '\n完。把上面整段贴回来。\n'
