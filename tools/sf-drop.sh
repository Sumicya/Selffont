#!/system/bin/sh
# Selffont「字整段往下掉一半」判据：把「字体度量读法」与「实际渲染落点」分开报。
#
# 为什么要有它（2026-12-13 真机）：主人报「字从原高度往下掉一半」，覆盖全部字、
# 到处都有（状态栏/通知/应用/网页）。本地已排除：
#   · 汉字轮廓（墨心 376.5 vs 原厂 Noto 378.3，差 1.8 单位）
#   · 行度量四位（hhea 1160/−288、typo 880/−120、usWin 1160/288、head）——
#     与原厂 NotoSansSC 逐字段相同
#   · 仅 USE_TYPO_METRICS 一位（原厂 Noto 也不置这一位，FreeType 实测两边都是 145px@100px）
# 剩下的分歧只可能在「设备上真正生效的字件/配置是哪一份」与「读它的是哪条链」。
# 本脚本只读、不改，把两边的事实摆出来。
#
# 用法（手机，必须 root；非 root 直接退出 3，拒绝给假结论）：
#   su -c 'sh /data/local/tmp/sf-drop.sh'
#   su -c 'sh /data/local/tmp/sf-drop.sh --log'     另附与字体相关的 logcat
#
# 环境钩子（夹具用；真机留空）：
#   SELFFONT_ROOT       根前缀
#   SELFFONT_SYSTEM_ROOT 系统分区根前缀（看 /system/fonts 与配置时用）
#   SELFFONT_MODULES    modules 目录

R=${SELFFONT_ROOT:-}
SYS=${SELFFONT_SYSTEM_ROOT:-}
MODS=${R}${SELFFONT_MODULES:-/data/adb/modules}
MOD=${MODS}/selffont

if [ "$(id -u 2>/dev/null || echo 1)" != "0" ] && [ -z "$R" ]; then
    echo "必须 root：本判据要读 /proc/<pid>/root 与 /data/adb，非 root 的读数不可信"
    exit 3
fi

say() { printf '%s\n' "$*"; }
head1() { say ""; say "== $* =="; }

# ── 1. 模块里到底有哪些字件、哪一份是主字体 ────────────────────────────────
head1 "模块字件"
if [ -d "$MOD/system/fonts" ]; then
    for f in "$MOD/system/fonts"/*; do
        [ -f "$f" ] || [ -L "$f" ] || continue
        n=${f##*/}
        if [ -L "$f" ]; then
            say "  链接 $n -> $(readlink "$f")"
        else
            say "  实体 $n  $(wc -c < "$f" 2>/dev/null) B"
        fi
    done
    say "  主字体候选（Selffont-*.ttf）："
    for f in "$MOD/system/fonts"/Selffont-*.ttf; do
        [ -e "$f" ] || continue
        say "    ${f##*/}  $(wc -c < "$f" 2>/dev/null) B"
    done
else
    say "  !! 没有 $MOD/system/fonts —— 模块没装或没挂上"
fi

# ── 2. 模块里被替换的框架配置有哪几份、引用几个本包字件 ────────────────────
head1 "框架配置（模块内）"
found=0
for p in "$MOD"/system/etc/font_fallback*.xml "$MOD"/system/etc/fonts_base.xml \
         "$MOD"/system/etc/fonts_ule.xml "$MOD"/system/etc/fonts.xml \
         "$MOD"/system_ext/etc/*.xml "$MOD"/product/etc/*.xml; do
    [ -f "$p" ] || continue
    found=1
    n=$(grep -c 'Selffont-' "$p" 2>/dev/null); [ -n "$n" ] || n=0
    say "  $p：Selffont 引用 $n 处"
done
[ "$found" = 1 ] || say "  !! 模块里没有任何被替换的框架配置"

# ── 3. 生效的配置（模块挂载视图）与「到底谁排第一」─────────────────────────
head1 "生效配置里的族首"
for p in "$SYS/system_ext/etc/fonts_base.xml" "$SYS/system_ext/etc/fonts_ule.xml" \
         "$SYS/system/etc/font_fallback.xml" "$SYS/system/etc/fonts.xml"; do
    [ -r "$p" ] || { say "  $p：读不到（跳过）"; continue; }
    n=$(grep -c 'Selffont-' "$p" 2>/dev/null); [ -n "$n" ] || n=0
    say "  $p：Selffont 引用 $n 处"
done

# sans-serif 族的前三个字件——这是「字从哪一份来」的直接答案
for p in "$SYS/system_ext/etc/fonts_base.xml" "$SYS/system/etc/font_fallback.xml" "$SYS/system/etc/fonts.xml"; do
    [ -r "$p" ] || continue
    say "  --- $p 的 sans-serif 族首 ---"
    awk '
        /<family[ \t>]/ { inf = ($0 ~ /name="sans-serif"/); n = 0 }
        inf && /<font/ {
            name = $0; sub(/^[^>]*>/, "", name); sub(/<.*/, "", name)
            gsub(/^[ \t]+|[ \t]+$/, "", name)
            n++; if (n <= 3) printf "      %d. %s\n", n, name
        }
    ' "$p" 2>/dev/null
done

# ── 4. 度量：脚本自己按 FreeType 口径选表（不猜）────────────────────────────
head1 "字件度量（按 USE_TYPO_METRICS 位选表）"
python_ok=0
command -v python3 >/dev/null 2>&1 && python_ok=1
if [ -d /data/data/com.termux/files/usr/bin ]; then
    PATH=/data/data/com.termux/files/usr/bin:/system/bin:/system/xbin:$PATH
    export PATH
    command -v python3 >/dev/null 2>&1 && python_ok=1
fi
for f in "$MOD/system/fonts"/Selffont-*.ttf "$SYS/system/fonts"/Selffont-*.ttf; do
    [ -r "$f" ] || continue
    say "  $(basename "$f")"
    if [ "$python_ok" = 1 ]; then
        python3 - "$f" <<'PY' 2>/dev/null || say "    (python 读失败)"
import struct, sys
p = sys.argv[1]
d = open(p, 'rb').read()
def tables(d):
    n = struct.unpack('>H', d[4:6])[0]
    out = {}
    for i in range(n):
        o = 12 + i*16
        tag = d[o:o+4].decode('latin1')
        off, ln = struct.unpack('>II', d[o+8:o+16])
        out[tag] = (off, ln)
    return out
t = tables(d)
h = t['hhea'][0]; asc, desc, gap = struct.unpack('>hhh', d[h+4:h+10])
o = t['OS/2'][0]; ver = struct.unpack('>H', d[o:o+2])[0]
typo_asc, typo_desc, typo_gap = struct.unpack('>hhh', d[o+68:o+74])
win_asc, win_desc = struct.unpack('>HH', d[o+74:o+78])
fs = struct.unpack('>H', d[o+62:o+64])[0]
use_typo = bool(fs & 0x80)
a, dd, g = (typo_asc, typo_desc, typo_gap) if use_typo else (asc, desc, gap)
print(f"    hhea {asc}/{desc} typo {typo_asc}/{typo_desc} usWin {win_asc}/{win_desc} fsSel 0x{fs:04x} useTypo={use_typo} OS2.v{ver}")
print(f"    → 引擎取值（{'typo' if use_typo else 'hhea'}）：{a}/{dd}  行高 {a-dd+g} 单位 = {(a-dd+g)/10:.1f}px@100px")
PY
    else
        say "    (没有 python3，只报文件存在；度量见 probe_metrics.sh)"
    fi
done

# ── 5. 关键：模块挂载视图里，同一个名字解析到哪个 inode ────────────────────
head1 "同名解析（模块视图 vs 系统视图）"
for n in Roboto-Regular.ttf SysSans-En-Regular.ttf OPSans-En-Regular.ttf; do
    a="$MOD/system/fonts/$n"; b="$SYS/system/fonts/$n"
    say "  $n"
    [ -e "$a" ] && say "    模块: -> $(readlink -f "$a" 2>/dev/null || echo '?')（$([ -L "$a" ] && echo 软链 || echo 实体)）" \
                 || say "    模块: 无"
    [ -e "$b" ] && say "    系统: -> $(readlink -f "$b" 2>/dev/null || echo '?')" || say "    系统: 无"
done

# ── 6. 谁在跑：system_server / 各桌面 / 浏览器，看它们的字体映射 ───────────
head1 "运行中的字体消费者"
for p in /proc/[0-9]*; do
    pid=${p#/proc/}
    cmd=$(tr '\0' ' ' < "$p/cmdline" 2>/dev/null)
    case "$cmd" in
        *system_server*|*launcher*|*Launcher*|*webview*|*sandboxed_process*|*chrom*|*fenix*|*firefox*)
            say "  $pid  $cmd" ;;
    esac
done | head -20

head1 "结论"
say "  1. 上面第 3 段里，sans-serif 族首若是 Selffont-*.ttf → 中文走本包；"
say "     若是 Roboto-Regular.ttf 且第 5 段该名字在模块视图指向 Selffont-*.ttf → 同样走本包；"
say "     若该名字在模块视图仍指向原厂文件 → 你的系统界面根本没用上本包字件。"
say "  2. 第 4 段每份字件的 useTypo 若为 False（本仓母版同为 False），引擎取 hhea 1160/−288，"
say "     行盒 1.45em；原厂 Noto CJK 也是这一组值——两边行盒相同。"
say "     若真机原厂行盒明显更小，说明那条链读的不是这几份字件，把第 3、5 段贴回来。"
say "  3. 第 6 段列出的进程里，任意一个的 /proc/<pid>/root/system/fonts 没有 Selffont-*.ttf，"
say "     那个界面就不吃本包字体，掉字与字体无关。"

if [ "${1:-}" = "--log" ]; then
    head1 "logcat（字体相关）"
    logcat -d -t 300 2>/dev/null | grep -iE 'font|typeface|minikin|skia' | tail -40
fi
