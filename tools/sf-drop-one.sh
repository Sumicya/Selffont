#!/system/bin/sh
# sf-drop.sh 的「不落地」版：整段粘进 su 里就能跑。只读，不改任何文件。
#
# 2026-12-13 真机：主人报「字从原高度往下掉一半」，覆盖全部字、到处都有（系统界面与应用皆然）。
# 本地已证伪三条：汉字轮廓（墨心 376.5 vs 原厂 378.3）、行度量四位（与原厂 Noto CJK 逐字段相同）、
# 只缺 USE_TYPO_METRICS 位（原厂同样未置）。剩下要问的只有：**到底哪一份字件在某条链上生效**。
#
# 用法：
#   su -c 'sh /data/local/tmp/sf-drop-one.sh'
#   （或直接 su 之后把本文件内容整段贴进去——不需要先放文件）
M=${SELFFONT_MODULE:-/data/adb/modules/selffont}
say() { printf '%s\n' "$*"; }

# ── 1. 同名文件在模块里指向谁（安装脚本的软链是否真在）──────────────
say "== 1. 同名文件在模块里指向谁 =="
for n in Roboto-Regular.ttf SysSans-En-Regular.ttf OPSans-En-Regular.ttf; do
    if [ -e "$M/system/fonts/$n" ]; then
        t=$(readlink "$M/system/fonts/$n" 2>/dev/null)
        say "  $n -> ${t:-（实体文件，不是软链）}"
    else
        say "  $n 不存在"
    fi
done

# ── 2. 生效配置里 sans-serif 族的前三个字件（谁是首选）──────────────
say ""
say "== 2. 生效配置里 sans-serif 族的前三个字件 =="
for p in /system_ext/etc/fonts_base.xml /system_ext/etc/fonts_base_ule.xml \
         /system_ext/etc/fonts_ule.xml /system/etc/font_fallback.xml /system/etc/fonts.xml; do
    [ -r "$p" ] || continue
    n=$(grep -c 'Selffont-' "$p" 2>/dev/null); [ -n "$n" ] || n=0
    say "  $p（Selffont 引用 $n 处）"
    awk '
        /<family[ \t>]/ { inf = ($0 ~ /name="sans-serif"/); n = 0; if (!inf) next }
        inf && /<\/family>/ { inf = 0; next }
        inf && /<font/ {
            name = $0; sub(/^[^>]*>/, "", name); sub(/<.*/, "", name)
            gsub(/^[ \t]+|[ \t]+$/, "", name)
            n++; if (n <= 3) printf "      %d. %s\n", n, name
        }
    ' "$p"
done

# ── 3. 模块里那份字件的行度量：纯 shell 读 sfnt 表头，不依赖 python ──
say ""
say "== 3. 模块字件的行度量（纯 shell 解表，按 fsSelection 位选 hhea/typo）=="
f=$(ls "$M"/system/fonts/Selffont-*.ttf 2>/dev/null | head -n 1)
if [ -n "$f" ]; then
    say "  $(basename "$f")  $(wc -c < "$f") B"
    # 纯 shell 解 sfnt：不依赖 python、不用嵌套 heredoc（`su -c` 下 heredoc 不可靠）。
    u2() { printf '%d' "0x$(dd if="$f" bs=1 skip="$1" count=2 2>/dev/null | od -An -tx1 | tr -d ' \n')"; }
    s2() { _v=$(u2 "$1"); [ "$_v" -ge 32768 ] && _v=$((_v-65536)); printf '%d' "$_v"; }
    u4() { printf '%d' "0x$(dd if="$f" bs=1 skip="$1" count=4 2>/dev/null | od -An -tx1 | tr -d ' \n')"; }
    _n=$(u2 4); _i=0; _ho=0; _oo=0
    while [ "$_i" -lt "$_n" ]; do
        _b=$((12 + _i*16))
        _tag=$(dd if="$f" bs=1 skip="$_b" count=4 2>/dev/null)
        _off=$(u4 $((_b+8)))
        [ "$_tag" = "hhea" ] && _ho=$_off
        [ "$_tag" = "OS/2" ] && _oo=$_off
        _i=$((_i+1))
    done
    if [ "$_ho" -gt 0 ] && [ "$_oo" -gt 0 ]; then
        _ha=$(s2 $((_ho+4))); _hd=$(s2 $((_ho+6))); _hg=$(s2 $((_ho+8)))
        _ta=$(s2 $((_oo+68))); _td=$(s2 $((_oo+70))); _tg=$(s2 $((_oo+72)))
        _wa=$(u2 $((_oo+74))); _wd=$(u2 $((_oo+76))); _fs=$(u2 $((_oo+62)))
        _ut=$(( (_fs / 128) % 2 ))
        if [ "$_ut" = 1 ]; then _a=$_ta; _d=$_td; _g=$_tg; _src=typo
        else _a=$_ha; _d=$_hd; _g=$_hg; _src=hhea; fi
        _lh=$((_a - _d + _g))
        say "    hhea $_ha/$_hd   typo $_ta/$_td   usWin $_wa/$_wd   fsSelection 0x$(printf '%04x' "$_fs")  useTypo=$_ut"
        say "    → 引擎按 $_src 取值：$_a/$_d，行高 $_lh/1000 em = $(( (_lh * 100 + 500) / 1000 ))px @100px 字号"
    else
        say "    !! 解析不到 hhea 或 OS/2（表头布局异常）"
    fi
else
    say "  没有 Selffont-*.ttf —— 模块没装或没挂上"
fi

# ── 4. 正在跑的字体消费者 ───────────────────────────────────────────
say ""
say "== 4. 正在跑的字体消费者（前 12 个）=="
for p in /proc/[0-9]*; do
    c=$(tr '\0' ' ' < "$p/cmdline" 2>/dev/null)
    case "$c" in
        *system_server*|*launcher*|*Launcher*|*webview*|*sandboxed_process*|*chrom*|*fenix*|*firefox*)
            say "  ${p#/proc/}  $c" ;;
    esac
done | head -12

say ""
say "== 怎么读 =="
say "  第 1 段三个名字都 -> Selffont-*.ttf、第 2 段族首也是 Selffont：中文确实用了本包。"
say "  第 1 段有名字是实体原厂文件或 -> 别的字体：那个名字所在的界面不吃本包，掉字与字体度量无关。"
say "  第 2 段里含 Selffont 的那份若排在原厂名之后：本包只是回退，不是首选。"
