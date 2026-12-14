#!/system/bin/sh
# 行距探针：零 python、只读、不改字、不出包。
#
# 为什么要它：2026-12-14 linebox 实验包（声称 hhea/typo 974/−216）装上后
# 主人「看不出来」。肉眼分不出 129 单位（0.13 em），必须读包内字件的真实字段——
# 先确认**包里的值对不对**，再谈屏幕上的效果。两个问题必须分开：
#   ① 包里的 hhea/typo 到底是多少？    ← 本脚本回答
#   ② 屏幕上有没有变化？              ← 肉眼看或截图量，本脚本不管
#
# 用法（su 之后）：
#   sh /data/local/tmp/probe_linebox.sh
#     自动扫已装的 selffont 模块，逐字件报 hhea／typo／usWin／head／fsSelection
#   sh /data/local/tmp/probe_linebox.sh <某个.ttf>
#     只报指定字件
#
# 判据（本包各版本该是什么）：
#   562 / 设备原生         hhea 1048/−271  typo 850/−150/200
#   linebox 实验           hhea  974/−216  typo  974/−216/0
#   decouple 实验          hhea  880/−120  typo（照母版）
#   inkcenter 实验         hhea 1000/−300  typo 1000/−300（fsSelection 开 bit7）
#   bboxcenter 实验        head −266/1051   其余同设备原生
#   bboxstock 实验         head −271/1056   其余同设备原生
#   hcenter 居中实验       hhea 1048/−303  typo 1048/−303/0   框心 372.5、行高 1351
#
# 读数怎么用：
#   · 行高 = ascent − descent + lineGap（单位是 1/1000 em）
#   · 行框中心 = (ascent + descent) / 2；越小越靠上（基线在框内更靠下，字显得更居中）
#   · Android 读哪张表：fsSelection bit7（0x80）开着读 typo，关着读 hhea。
#     OPPO 定制引擎可能在关着时也掺 typo 的 lineGap，所以两张表都要看。

# su 之后 Termux 的 od 不在 PATH
if [ -d /data/data/com.termux/files/usr/bin ]; then
  PATH=/data/data/com.termux/files/usr/bin:/system/bin:/system/xbin:$PATH
  export PATH
fi

BB=""
pick_od() {
  if command -v od >/dev/null 2>&1; then
    if od -An -t u1 -j 0 -N 1 /dev/zero >/dev/null 2>&1; then return 0; fi
  fi
  for p in \
    /data/adb/magisk/busybox \
    /data/adb/ksu/bin/busybox \
    /data/adb/ap/bin/busybox \
    /data/adb/magisk/busybox/busybox \
    /sbin/busybox \
    /system/xbin/busybox
  do
    if [ -x "$p" ] && "$p" od -An -t u1 -j 0 -N 1 /dev/zero >/dev/null 2>&1; then
      BB="$p"
      return 0
    fi
  done
  return 1
}
pick_od || { echo "找不到可用的 od（system/bin 与 busybox 都没有）"; exit 1; }

run_od() {
  if [ -n "$BB" ]; then
    "$BB" od -An -t u1 -v -j "$1" -N "$2" "$3"
  else
    od -An -t u1 -v -j "$1" -N "$2" "$3"
  fi
}

u8()  { set -- $(run_od "$2" 1 "$1"); [ -n "$1" ] || { echo 0; return 1; }; echo "$1"; }
u16() { set -- $(run_od "$2" 2 "$1"); [ -n "$2" ] || { echo 0; return 1; }; echo $(($1 * 256 + $2)); }
i16() { _u=$(u16 "$1" "$2"); if [ "$_u" -gt 32767 ]; then echo $((_u - 65536)); else echo "$_u"; fi; }
u32() {
  set -- $(run_od "$2" 4 "$1")
  [ -n "$4" ] || { echo 0; return 1; }
  echo $(($1 * 16777216 + $2 * 65536 + $3 * 256 + $4))
}

# 表名 → 大端 u32（不用 printf 拼 ASCII：命令替换会吞 NUL）
tag_id() {
  case "$1" in
    head) echo 1751474532 ;;
    hhea) echo 1751672161 ;;
    OS/2) echo 1330851634 ;;
    *)    echo 0 ;;
  esac
}

# 找表：stdout = "off len"；找不到返回 1
find_table() {
  _f="$1"; _sfnt="$2"; _want=$(tag_id "$3")
  _n=$(u16 "$_f" $((_sfnt + 4)))
  _i=0
  while [ "$_i" -lt "$_n" ]; do
    _rec=$((_sfnt + 12 + _i * 16))
    if [ "$(u32 "$_f" "$_rec")" -eq "$_want" ]; then
      echo "$(u32 "$_f" $((_rec + 8))) $(u32 "$_f" $((_rec + 12)))"
      return 0
    fi
    _i=$((_i + 1))
  done
  return 1
}

sfnt_start() {
  _f="$1"
  _b0=$(u8 "$_f" 0); _b1=$(u8 "$_f" 1); _b2=$(u8 "$_f" 2); _b3=$(u8 "$_f" 3)
  if [ "$_b0" -eq 0 ] && [ "$_b1" -eq 1 ] && [ "$_b2" -eq 0 ] && [ "$_b3" -eq 0 ]; then echo 0; return 0; fi
  if [ "$_b0" -eq 79 ] && [ "$_b1" -eq 84 ] && [ "$_b2" -eq 84 ] && [ "$_b3" -eq 79 ]; then echo 0; return 0; fi
  if [ "$_b0" -eq 116 ] && [ "$_b1" -eq 114 ] && [ "$_b2" -eq 117 ] && [ "$_b3" -eq 101 ]; then echo 0; return 0; fi
  if [ "$_b0" -eq 116 ] && [ "$_b1" -eq 116 ] && [ "$_b2" -eq 99 ] && [ "$_b3" -eq 102 ]; then
    u32 "$_f" 12
    return 0
  fi
  echo -1
}

report() {
  _f="$1"
  echo "──────────────────────────────────────────────"
  echo "字件 $_f"
  if [ ! -f "$_f" ]; then echo "  不存在"; return 1; fi
  echo "  大小 $(wc -c < "$_f" 2>/dev/null || echo '?') B"

  _sfnt=$(sfnt_start "$_f")
  if [ "$_sfnt" -lt 0 ]; then echo "  不是 sfnt 字体"; return 1; fi

  # hhea：版本(4) 之后 ascent(2) descent(2) lineGap(2)
  _h=$(find_table "$_f" "$_sfnt" hhea)
  if [ -n "$_h" ]; then
    set -- $_h; _ho=$1
    _asc=$(i16 "$_f" $((_ho + 4)))
    _dsc=$(i16 "$_f" $((_ho + 6)))
    _gap=$(i16 "$_f" $((_ho + 8)))
    echo "  hhea   $((_asc)) / $((_dsc)) / $((_gap))"
    echo "         行高 $((_asc - _dsc + _gap))   框心 $(((_asc + _dsc) / 2))   行高(em) $(((_asc - _dsc + _gap) / 1000)).$((((_asc - _dsc + _gap) % 1000) / 100))"
  else
    echo "  hhea   缺失"
  fi

  # OS/2：sTypoAscender 在 +68，sTypoDescender +70，sTypoLineGap +72
  #        usWinAscent +74，usWinDescent +76；fsSelection 在 +62
  _o=$(find_table "$_f" "$_sfnt" OS/2)
  if [ -n "$_o" ]; then
    set -- $_o; _oo=$1
    _ta=$(i16 "$_f" $((_oo + 68)))
    _td=$(i16 "$_f" $((_oo + 70)))
    _tg=$(i16 "$_f" $((_oo + 72)))
    _wa=$(u16 "$_f" $((_oo + 74)))
    _wd=$(u16 "$_f" $((_oo + 76)))
    _fs=$(u16 "$_f" $((_oo + 62)))
    echo "  typo   $((_ta)) / $((_td)) / $((_tg))"
    echo "         行高 $((_ta - _td + _tg))"
    echo "  usWin  $((_wa)) / $((_wd))"
    _b7=0
    [ $(((_fs / 128) % 2)) -eq 1 ] && _b7=1
    echo "  fsSelection 0x$(printf '%04x' "$_fs")  USE_TYPO_METRICS(bit7)=$_b7"
    if [ "$_b7" -eq 1 ]; then
      echo "         → 引擎读 typo（行高 $((_ta - _td + _tg))、框心 $(((_ta + _td) / 2))）"
    else
      echo "         → 引擎读 hhea（行高 $((_asc - _dsc + _gap))、框心 $(((_asc + _dsc) / 2))）"
    fi
  else
    echo "  OS/2   缺失"
  fi

  # head：xMin +36, yMin +38, xMax +40, yMax +42
  # ★ 2026-12-14 修：原来 yMax 读的是 +40 —— 那是 xMax（2406），
  #   于是「head 框心 928」全是假读数，bboxcenter/bboxstock 的判定也永远不命中。
  _d=$(find_table "$_f" "$_sfnt" head)
  if [ -n "$_d" ]; then
    set -- $_d; _do=$1
    _ymin=$(i16 "$_f" $((_do + 38)))
    _ymax=$(i16 "$_f" $((_do + 42)))
    echo "  head   yMin $((_ymin))  yMax $((_ymax))"
    echo "         框高 $((_ymax - _ymin))   框心 $(((_ymax + _ymin) / 2))"
  else
    echo "  head   缺失"
  fi
}

# 判定当前是哪个版本，方便一眼对照
verdict() {
  _f="$1"
  _sfnt=$(sfnt_start "$_f")
  _h=$(find_table "$_f" "$_sfnt" hhea)
  _o=$(find_table "$_f" "$_sfnt" OS/2)
  _d=$(find_table "$_f" "$_sfnt" head)
  [ -n "$_h" ] && { set -- $_h; _asc=$(i16 "$_f" $(($1 + 4))); _dsc=$(i16 "$_f" $(($1 + 6))); }
  [ -n "$_o" ] && { set -- $_o; _ymin_ok=1; }
  [ -n "$_d" ] && { set -- $_d; _ymin=$(i16 "$_f" $(($1 + 38))); _ymax=$(i16 "$_f" $(($1 + 42))); }
  _name="未知形态"
  case "$_asc/$_dsc" in
    1048/-271) _name="设备原生 / 562" ;;
    974/-216)  _name="linebox 实验（2026-11-27 判过档）" ;;
    880/-120)  _name="decouple 实验" ;;
    1000/-300) _name="inkcenter 实验" ;;
    1048/-303) _name="hcenter 居中实验（框心 372.5）" ;;
    1160/-288) _name="母版原生（未盖章）" ;;
  esac
  if [ "$_name" = "设备原生 / 562" ] && [ -n "$_ymin" ]; then
    case "$_ymin/$_ymax" in
      -266/1051) _name="bboxcenter 实验" ;;
      -271/1056) _name="bboxstock 实验" ;;
    esac
  fi
  echo "  判定：$_name"
}

echo "行距探针（只读）"
echo "口径：数值单位是 1/1000 em；行高 = ascent − descent + lineGap"
echo "     框心 = (ascent + descent) / 2，越小越靠上"
echo

if [ "$#" -gt 0 ]; then
  for f in "$@"; do report "$f"; verdict "$f"; done
  exit 0
fi

i=0
for d in /data/adb/modules/*/system/fonts; do
  [ -d "$d" ] || continue
  case "$d" in
    *selffont*) ;;
    *) continue ;;
  esac
  for f in "$d"/*.ttf "$d"/*.otf "$d"/*.ttc; do
    [ -f "$f" ] || continue
    i=$((i + 1))
    report "$f"
    verdict "$f"
  done
done

if [ "$i" -eq 0 ]; then
  echo "没找到已装的 selffont 模块字件。"
  echo "手动指定：sh $0 /data/adb/modules/selffont/system/fonts/*.ttf"
fi

echo
echo "──────────── 该是什么 ────────────"
echo "562 / 设备原生   hhea 1048/−271  typo 850/−150/200   head −260/1057"
echo "linebox 实验     hhea  974/−216  typo  974/−216/0    head −260/1057"
echo "bboxcenter 实验  hhea 1048/−271  typo 850/−150/200   head −266/1051"
echo "bboxstock 实验   hhea 1048/−271  typo 850/−150/200   head −271/1056"
echo "hcenter 居中实验 hhea 1048/−303  typo 1048/−303/0    head −260/1057"
echo
echo "若读数是设备原生而你以为刷了实验包：包没换掉，先查模块目录与开机是否自动停用。"
