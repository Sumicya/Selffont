#!/system/bin/sh
# Selffont app-specific font coverage audit.
# Read-only: identifies OEM digit-family aliases and the actual font files visible
# to weather/calendar/SystemUI processes. It does not change font configuration.
#
# Usage:
#   su -c 'sh /data/local/tmp/sf-app-fonts.sh'
# Optional fixture root:
#   SELFFONT_ROOT=/tmp/root SELFFONT_MODULES=/data/adb/modules

R=${SELFFONT_ROOT:-}
MODS=${R}${SELFFONT_MODULES:-/data/adb/modules}
MOD=$MODS/selffont
MARK=Selffont-
say() { printf '%s\n' "$*"; }
section() { say ""; say "== $* =="; }

if [ "${SELFFONT_FAKE_ROOT:-0}" != 1 ] && [ "$(id -u 2>/dev/null || echo 1)" != 0 ]; then
    say "必须 root：需要读取 /proc/<pid>/root 的进程挂载视图。"
    exit 3
fi

# Find every installed Android font configuration, including OEM-specific files.
CONFIGS=""
for part in system system_ext product; do
    for name in fonts.xml font_fallback*.xml fonts_base*.xml fonts_ule*.xml; do
        for p in "$R/$part/etc"/$name; do
            [ -r "$p" ] || continue
            CONFIGS="$CONFIGS $p"
        done
    done
done

section "模块与字体配置"
if [ -f "$MOD/module.prop" ]; then
    say "模块：$(sed -n 's/^id=//p' "$MOD/module.prop" | head -n 1) / $(sed -n 's/^version=//p' "$MOD/module.prop" | head -n 1)"
else
    say "模块目录不存在：$MOD"
fi
say "模块 Selffont 字件："
if [ -d "$MOD/system/fonts" ]; then
    for f in "$MOD/system/fonts"/Selffont-*; do
        [ -e "$f" ] || [ -L "$f" ] || continue
        if [ -L "$f" ]; then
            say "  ${f##*/} -> $(readlink "$f")"
        else
            say "  ${f##*/} ($(wc -c < "$f" 2>/dev/null) B)"
        fi
    done
else
    say "  [无]"
fi

section "数字 / 天气 / 日历 / 时钟相关字体族"
if [ -z "$CONFIGS" ]; then
    say "没有找到可读的字体配置。"
else
    for p in $CONFIGS; do
        say "-- $p"
        awk '
          function emit() {
            if (family != "" && family ~ /(digit|number|numeric|weather|calendar|clock|date)/) {
              print "  family: " family
              if (fonts == "") print "    [无 font 节点]"
              else printf "%s", fonts
            }
          }
          /<family([[:space:]>])/ {
            emit()
            family = ""
            fonts = ""
            if (match($0, /name="[^"]+"/)) {
              family = substr($0, RSTART + 6, RLENGTH - 7)
              family = tolower(family)
            }
          }
          /<font([[:space:]>])/ {
            line = $0
            sub(/^.*<font[^>]*>/, "", line)
            sub(/<\/font>.*/, "", line)
            gsub(/^[[:space:]]+|[[:space:]]+$/, "", line)
            if (line != "") fonts = fonts "    " line "\n"
          }
          /<\/family>/ { emit(); family = ""; fonts = "" }
          END { emit() }
        ' "$p"
    done
fi

section "重点别名（曾经尝试接管、但导致锁屏数字上移）"
say "zdigit / zdigit-for-medium："
found=0
for p in $CONFIGS; do
    if grep -qiE 'name="zdigit(-for-medium)?"' "$p"; then
        found=1
        grep -inE 'name="zdigit(-for-medium)?"|<font' "$p" | head -n 40 | sed "s|^|  $p:|"
    fi
done
[ "$found" = 1 ] || say "  当前可读配置中未找到这两个精确族名。"

section "天气 / 日历 / SystemUI 进程"
seen=0
for d in "$R"/proc/[0-9]*; do
    [ -r "$d/cmdline" ] || continue
    cmd=$(tr '\000' ' ' < "$d/cmdline" 2>/dev/null)
    case "$(printf '%s' "$cmd" | tr '[:upper:]' '[:lower:]')" in
        *weather*|*calendar*|*systemui*|*launcher*)
            pid=${d##*/}
            root=$R/proc/$pid/root
            n=0
            for f in "$root"/system/fonts/$MARK*; do
                [ -e "$f" ] || [ -L "$f" ] || continue
                n=$((n + 1))
            done
            say "pid=$pid Selffont-visible-files=$n cmd=$cmd"
            seen=1
            ;;
    esac
done
[ "$seen" = 1 ] || say "没有匹配到正在运行的进程；先打开天气与日历页面，再运行一次。"

section "判读边界"
say "1. 配置里存在 zdigit 不等于天气/日历一定使用它；必须结合目标进程与实际 Typeface 选择验证。"
say "2. 进程看得到 Selffont 字件只证明挂载可见，不证明该 App 选择了 Selffont。"
say "3. 本脚本不改 zdigit：历史真机记录显示全局接管会抬高锁屏数字，且未改变日历图标。"
say "4. WebView 的进程命名空间另用 tools/sf-fonts.sh 检查；若 webview_zygote 看不见挂载，字体配置侧不能修复。"
say ""
say "完。请回传完整输出，并附天气与日历数字的截图（同字号、同屏含系统原生数字作对照）。"
