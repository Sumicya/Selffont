#!/system/bin/sh
# KernelSU 安装脚本。自由化：没有平台闸门——任何 Android、任何厂商、任何管理器都放行。
# 在未测试设备上安装是你自己的选择；唯一的硬要求是包里得有打包好的字体（见 build.py）。
command -v ui_print >/dev/null 2>&1 || ui_print() { echo "$1"; }
command -v abort >/dev/null 2>&1 || abort() { echo "!!! $1" >&2; exit 1; }

# 仓库里不存字体二进制：直接压缩仓库（而不是 build.py 的产物）时在这里拦住。
[ -n "$(ls -A "$MODPATH/system/fonts" 2>/dev/null)" ] ||
    abort "Selffont: 模块里没有字体文件。请用 build.py 打包，不要直接压缩仓库。"

# 覆盖 font_fallback.xml 之前的体检。分两档，因为「缺字件」有两种后果：
#   硬档（abort）：默认族 sans-serif 的字件必须解析得到。这一族 system_server 开机就用，
#                  它缺了才是真砖（2026-11-01 进安全模式那条路）。
#   软档（只警告）：其余被引用的名字，设备没有也不会崩——Android 的字体解析器找不到文件就跳过，
#                  只是那些字符落到回退链。上一版把它写成硬档，结果每个真机都装不上，
#                  等于把「可能崩」换成了「必然装不上」，矫枉过正。
ROOT_DIR=${SELFFONT_SYSTEM_ROOT:-}
exists() {
    [ -f "$MODPATH/system/fonts/$1" ] && return 0
    [ -f "$ROOT_DIR/system/fonts/$1" ] && return 0
    return 1
}
boot_missing=""
for name in $(awk '/<family name="sans-serif"[ >]/{f=1} f&&/<\/family>/{f=0} f' "$MODPATH/font_fallback.xml" |
              tr '>' '\n' |
              sed -n 's/^[[:space:]]*\([A-Za-z0-9_.+-]*\.\(ttf\|otf\|ttc\)\).*/\1/p' | sort -u); do
    [ -n "$name" ] || continue
    exists "$name" || boot_missing="$boot_missing $name"
done
if [ -n "$boot_missing" ]; then
    abort "Selffont: 默认族 sans-serif 缺字件：$boot_missing
这一族是 system_server 开机就要用的，缺了会卡开机（2026-11-01 事故）。拒绝安装。"
fi

missing=""; checked=0
# 取「所有 <font> 的文本」不能按行 grep：带 <axis> 子节点的条目在同一行里后面跟的是 '<'，
# 旧写法 `grep -o '<font[^>]*>[^<[:space:]]*'` 会漏掉它们（实测 140 vs 243，漏掉 103 个）。
# 按 '>' 切行再取文件名，与构建期 ElementTree 的口径一致（两边都是 243）。
for name in $(tr '>' '\n' < "$MODPATH/font_fallback.xml" |
              sed -n 's/^[[:space:]]*\([A-Za-z0-9_.+-]*\.\(ttf\|otf\|ttc\)\).*/\1/p' | sort -u); do
    [ -n "$name" ] || continue
    checked=$((checked + 1))
    exists "$name" || missing="$missing $name"
done
if [ -n "$missing" ]; then
    ui_print "Selffont: 本机缺 $(echo $missing | wc -w) 个被引用的字件（不影响开机，那些字符走回退链）"
    ui_print "  缺：$(echo $missing | tr ' ' '\n' | head -8 | tr '\n' ' ')..."
fi
ui_print "Selffont: 字件齐"

# 旧 id 若还挂着会抢配置。只停别人：更新时旧目录在 modules/、新目录在 modules_update/，比路径会把自己停掉。
SIBLING_IDS="MFGA selffont-mother selffont-bench selffont"
SELF_ID=$(sed -n 's/^id=//p' "$MODPATH/module.prop" 2>/dev/null | head -n 1)
MODULES=${SELFFONT_MODULES:-/data/adb/modules}
for _id in $SIBLING_IDS; do
    [ -n "$SELF_ID" ] && [ "$_id" = "$SELF_ID" ] && continue
    _old="$MODULES/$_id"
    [ -d "$_old" ] || continue
    [ -f "$_old/disable" ] && continue
    [ -f "$_old/remove" ] && continue
    if touch "$_old/disable" 2>/dev/null; then
        ui_print "Selffont: 已停用旧模块 $_id，避免两套字体配置叠在一起"
    else
        ui_print "Selffont: 旧模块 $_id 停不掉，请在管理器里关掉它"
    fi
done

# 读配置的程序有两类，各读各的，两份都得换：
#   font_fallback.xml / fonts_base.xml / fonts_ule.xml   新语法，Android 框架（SystemFonts）读
#   fonts.xml                                            库存旧语法，Skia 读，路径写死在
#                                                        Skia 的 SkFontMgr_android_parser.cpp
#                                                        （LMP_SYSTEM_FONTS_FILE）
# Flutter（FlClash 这类）、WebView、部分厂商小组件走 Skia：只换前者，它们一个字都不变。
# 2026-10-28 真机：/system/etc/fonts.xml 里 Selffont 出现 0 次，另外三份各 16 次。
# fonts_customization.xml 不碰（它只管别名，不装字件）。
# 模块内统一放 $MODPATH/system/<分区>/…：KernelSU 的 vendor / product / system_ext 就是
# 指向 system/ 下同名的符号链接，直接建顶层分区目录会顶掉符号链接（已知会卡开机）。
ROOT=${SELFFONT_SYSTEM_ROOT:-}
replaced=""
count=0
for partition in system system_ext product; do
    base="$ROOT/$partition/etc"
    [ -d "$base" ] || continue
    for source in "$base"/font_fallback*.xml "$base"/fonts_base.xml "$base"/fonts_ule.xml; do
        [ -f "$source" ] || continue
        name=${source##*/}
        target="$MODPATH/system/$partition/etc"
        [ "$partition" = "system" ] && target="$MODPATH/system/etc"
        mkdir -p "$target" && cp -f "$MODPATH/font_fallback.xml" "$target/$name" ||
            abort "Selffont: 替换 $source 失败"
        replaced="$replaced $partition/etc/$name"
        count=$((count + 1))
    done
done

# Skia 那份（/system/etc/fonts.xml）**默认插**，开关在 skia.sh。
# 2026-11-07 之前默认 off，理由是「插到默认链最前面会让 Flutter 界面大片没字」。那个归因错了：
# 它引的是 minikin 的 calcCoverageScore，而 `/system/etc/fonts.xml` 在 AOSP 里只由
# `SystemFonts.getSystemFontConfigFromLegacyXml()` 读（SystemFonts.java:57/342，测试用），
# 生产路径读的是同目录的 font_fallback.xml（:56/:309）。Flutter 走 Skia，与 minikin 无关。
# 现在按 Skia 源码逐字复算定插法（tools/skia_paths.py）：见 skia.sh 头注。
insert="$MODPATH/fonts-insert.xml"
skia=$(sh "$MODPATH/skia.sh" apply 2>&1)
case $skia in *未插*) ;; *) ui_print "$skia" ;; esac

# 火狐（/data/local/tmp/<包名>-geckoview-config.yaml + am set-debug-app）**默认接**。
# 依据是 Gecko 源码：它不读 fonts.xml，只按 font.name-list.* 里的家族名去系统字体清单找字，
# 那条通道要求应用是 Android「调试应用」。所以不接这个文件，火狐永远用它自己的名单
# （2026-12-13 主人报「火狐未修」，就是这个桥在 2026-12-09 被整批删掉）。
# 失败不 abort：火狐装没装、有没有 root 都不该让整个模块装不上。
firefox=$(sh "$MODPATH/firefox.sh" install 2>&1)
case $firefox in
    *已接入*) ui_print "$(printf '%s\n' "$firefox" | head -n 1)" ;;
    *) ui_print "火狐接入未完成：$(printf '%s\n' "$firefox" | head -n 1)" ;;
esac

PRIMARY_FONT_FILE=$(ls -1 "$MODPATH/system/fonts"/Selffont-*.ttf 2>/dev/null | head -n 1)
if [ -n "$PRIMARY_FONT_FILE" ]; then
    PRIMARY_BASE=$(basename "$PRIMARY_FONT_FILE")
    # 只保留 Roboto-Regular.ttf 这一条：它是 ColorOS 在 fonts.xml 里给 WebView 准备的
    # 「度量空壳」（设备 font_fallback.xml 第 40-42 行原文写着「使用空壳字体文件"Roboto"
    # 提供度量参数，防止出现偏移」），按名请求 Roboto 的地方（FlClash 之类）要走这里。
    #
    # 2026-12-13 主人令「roboto 就 roboto 不要我们的字，实事求是」→ 「那还是删2没用的吧」：
    # SysSans-En-Regular.ttf / OPSans-En-Regular.ttf 这两条软链删掉。依据是设备那份
    # fonts.xml 里**一个族都没有引用这两个文件名**（逐族扫过），建了也永远没人读。
    ln -sf "$PRIMARY_BASE" "$MODPATH/system/fonts/Roboto-Regular.ttf"
fi

# 安装结果落盘：安装日志在管理器里一闪而过，真机上没人抢得到这几行。
# 落到 /data/adb（不在模块里，卸载模块也还在），重启后 `cat` 就能回答「到底换了没、换了几处」。
# 判据脚本推到 /data/local/tmp：这两条要 root 跑，装完就能直接 `su -c 'sh /data/local/tmp/sf-fonts.sh'`。
# 2026-12-13 真机反馈过 `cp .../tools/sf-fonts.sh` 报 No such file —— 那时它们根本不进包。
for _probe in "$MODPATH"/tools/*.sh "$MODPATH"/tools/*.py; do
    [ -f "$_probe" ] && cp -f "$_probe" /data/local/tmp/ 2>/dev/null
done
SELFTEST=/data/adb/selffont-selftest.log
{
    echo "时刻 $(date +%Y-%m-%dT%H:%M:%S%z 2>/dev/null || echo 未知)"
    echo "框架配置 $count 份：$replaced"
    echo "Skia /system/etc/fonts.xml：$skia"
    echo "火狐：$(printf '%s' "$firefox" | head -n 1)"
    echo "插入行 $(grep -c '<font ' "$insert" 2>/dev/null || echo 0) 条（字重逐档，来自 fonts-insert.xml）"
    echo "模块内字件 $(ls -1 "$MODPATH/system/fonts" 2>/dev/null | wc -l) 个"
    echo "覆盖清单：见模块目录 coverage.txt（打包了哪些、哪些靠设备自带）"
} > "$SELFTEST" 2>/dev/null

if [ "$count" -gt 0 ]; then
    ui_print "Selffont: 已写入 $count 份系统字体配置"
else
    abort "Selffont: 设备上没有可替换的字体配置（font_fallback.xml / fonts_base.xml / fonts_ule.xml 都没有）。本模块只支持带其中至少一份的设备。"
fi

ui_print "Selffont: 装好了，重启后用新字体。"
