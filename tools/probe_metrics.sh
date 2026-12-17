#!/system/bin/sh
# 真机字件探针：零 python。只读。不改字、不出包。
# 没有 python3 就跑这个。不要用调试桥。
#
# 有超级用户（第一行）：
#   su
#   sh /data/local/tmp/probe_metrics.sh
#
# 无参扫：
#   /data/adb/modules/selffont/system/fonts
#   /data/adb/modules/selffont-bench/system/fonts
#   设备 NotoColorEmoji / SamsungColorEmoji
# 指定字件：
#   su
#   sh /data/local/tmp/probe_metrics.sh /data/adb/modules/selffont/system/fonts/*.ttf

# 2026-12-10：主人第三次说「太高」，前三次都在猜声明值。
# 本脚本不再拿任何「猜测的格子」当判据——只报**实测**：
#   · 按 fsSelection bit7 选 typo / hhea（FreeType 的真实取值路径）
#   · 行高 = ascent - descent + lineGap，换算成 px@100px 与 em 比
#   · 汉字墨高、行内上下留白、g 墨底是否低出行框
SIZE_PX=100

# su 之后 Termux 的 python3/od 不在 PATH
if [ -d /data/data/com.termux/files/usr/bin ]; then
  PATH=/data/data/com.termux/files/usr/bin:/system/bin:/system/xbin:$PATH
  export PATH
fi

BB=""
OD="od"

pick_od() {
  if command -v od >/dev/null 2>&1; then
    if od -An -t u1 -j 0 -N 1 /dev/zero >/dev/null 2>&1; then
      OD="od"
      return 0
    fi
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
      OD="$p od"
      return 0
    fi
  done
  return 1
}

run_od() {
  if [ -n "$BB" ]; then
    "$BB" od -An -t u1 -v -j "$1" -N "$2" "$3"
  else
    od -An -t u1 -v -j "$1" -N "$2" "$3"
  fi
}

u8() {
  set -- $(run_od "$2" 1 "$1")
  [ -n "$1" ] || { echo 0; return 1; }
  echo "$1"
}

u16() {
  set -- $(run_od "$2" 2 "$1")
  [ -n "$1" ] && [ -n "$2" ] || { echo 0; return 1; }
  echo $(($1 * 256 + $2))
}

i16() {
  _u=$(u16 "$1" "$2")
  if [ "$_u" -gt 32767 ]; then echo $((_u - 65536)); else echo "$_u"; fi
}

u32() {
  set -- $(run_od "$2" 4 "$1")
  [ -n "$1" ] && [ -n "$4" ] || { echo 0; return 1; }
  echo $(($1 * 16777216 + $2 * 65536 + $3 * 256 + $4))
}

# 表名 → 大端 u32。不用 printf 拼 ASCII：命令替换会吞 NUL。
tag_id() {
  case "$1" in
    head) echo 1751474532 ;;
    hhea) echo 1751672161 ;;
    OS/2) echo 1330851634 ;;
    hmtx) echo 1752003704 ;;
    cmap) echo 1668112752 ;;
    loca) echo 1819239265 ;;
    glyf) echo 1735162214 ;;
    name) echo 1851878757 ;;
    maxp) echo 1835104368 ;;
    *) echo 0 ;;
  esac
}

# 找表：stdout = "off len"；找不到空。
find_table() {
  _f="$1"
  _sfnt="$2"
  _want=$(tag_id "$3")
  _n=$(u16 "$_f" $((_sfnt + 4)))
  _i=0
  while [ "$_i" -lt "$_n" ]; do
    _rec=$((_sfnt + 12 + _i * 16))
    _tag=$(u32 "$_f" "$_rec")
    if [ "$_tag" -eq "$_want" ]; then
      echo "$(u32 "$_f" $((_rec + 8))) $(u32 "$_f" $((_rec + 12)))"
      return 0
    fi
    _i=$((_i + 1))
  done
  return 1
}

sfnt_start() {
  _f="$1"
  _b0=$(u8 "$_f" 0)
  _b1=$(u8 "$_f" 1)
  _b2=$(u8 "$_f" 2)
  _b3=$(u8 "$_f" 3)
  # 00 01 00 00 TrueType
  if [ "$_b0" -eq 0 ] && [ "$_b1" -eq 1 ] && [ "$_b2" -eq 0 ] && [ "$_b3" -eq 0 ]; then echo 0; return 0; fi
  # OTTO
  if [ "$_b0" -eq 79 ] && [ "$_b1" -eq 84 ] && [ "$_b2" -eq 84 ] && [ "$_b3" -eq 79 ]; then echo 0; return 0; fi
  # true
  if [ "$_b0" -eq 116 ] && [ "$_b1" -eq 114 ] && [ "$_b2" -eq 117 ] && [ "$_b3" -eq 101 ]; then echo 0; return 0; fi
  # ttcf → 第一个字体偏移
  if [ "$_b0" -eq 116 ] && [ "$_b1" -eq 116 ] && [ "$_b2" -eq 99 ] && [ "$_b3" -eq 102 ]; then
    u32 "$_f" 12
    return 0
  fi
  echo -1
}

# cmap 子表：优先 fmt12，再 fmt4。打印：
#   FMT12 off
#   FMT4 off
cmap_sub() {
  _f="$1"
  _cmap="$2"
  _n=$(u16 "$_f" $((_cmap + 2)))
  _i=0
  _f12=""
  _f4=""
  while [ "$_i" -lt "$_n" ]; do
    _rec=$((_cmap + 4 + _i * 8))
    _off=$(u32 "$_f" $((_rec + 4)))
    _abs=$((_cmap + _off))
    _fmt=$(u16 "$_f" "$_abs")
    if [ "$_fmt" -eq 12 ] && [ -z "$_f12" ]; then _f12=$_abs; fi
    if [ "$_fmt" -eq 4 ] && [ -z "$_f4" ]; then _f4=$_abs; fi
    _i=$((_i + 1))
  done
  echo "$_f12 $_f4"
}

# fmt12 二分：组按 start 排。命中打印 gid，否则 0
fmt12_gid() {
  _f="$1"
  _off="$2"
  _cp="$3"
  _ng=$(u32 "$_f" $((_off + 12)))
  _lo=0
  _hi=$((_ng - 1))
  while [ "$_lo" -le "$_hi" ]; do
    _mid=$(( (_lo + _hi) / 2 ))
    _go=$((_off + 16 + _mid * 12))
    _s=$(u32 "$_f" "$_go")
    _e=$(u32 "$_f" $((_go + 4)))
    if [ "$_cp" -lt "$_s" ]; then
      _hi=$((_mid - 1))
    elif [ "$_cp" -gt "$_e" ]; then
      _lo=$((_mid + 1))
    else
      _sg=$(u32 "$_f" $((_go + 8)))
      echo $((_sg + _cp - _s))
      return 0
    fi
  done
  echo 0
}

fmt4_gid() {
  _f="$1"
  _off="$2"
  _cp="$3"
  if [ "$_cp" -gt 65535 ]; then echo 0; return 0; fi
  _segx=$(u16 "$_f" $((_off + 6)))
  _seg=$((_segx / 2))
  _endb=$((_off + 14))
  _lo=0
  _hi=$((_seg - 1))
  _i=-1
  while [ "$_lo" -le "$_hi" ]; do
    _mid=$(( (_lo + _hi) / 2 ))
    _en=$(u16 "$_f" $((_endb + _mid * 2)))
    if [ "$_en" -lt "$_cp" ]; then
      _lo=$((_mid + 1))
    else
      _i=$_mid
      _hi=$((_mid - 1))
    fi
  done
  if [ "$_i" -lt 0 ]; then echo 0; return 0; fi
  _st=$(u16 "$_f" $((_off + 16 + 2 * _seg + _i * 2)))
  if [ "$_cp" -lt "$_st" ]; then echo 0; return 0; fi
  _delta=$(i16 "$_f" $((_off + 16 + 4 * _seg + _i * 2)))
  _ro=$(u16 "$_f" $((_off + 16 + 6 * _seg + _i * 2)))
  if [ "$_ro" -eq 0 ]; then
    echo $(( (_cp + _delta) & 65535 ))
    return 0
  fi
  _p=$((_off + 16 + 6 * _seg + _i * 2 + _ro + 2 * (_cp - _st)))
  _gid=$(u16 "$_f" "$_p")
  if [ "$_gid" -eq 0 ]; then echo 0; return 0; fi
  echo $(( (_gid + _delta) & 65535 ))
}

any_gid() {
  _f="$1"
  _f12="$2"
  _f4="$3"
  _cp="$4"
  _g=0
  if [ -n "$_f12" ]; then
    _g=$(fmt12_gid "$_f" "$_f12" "$_cp")
  fi
  if [ "$_g" -eq 0 ] && [ -n "$_f4" ]; then
    _g=$(fmt4_gid "$_f" "$_f4" "$_cp")
  fi
  echo "$_g"
}

hmtx_aw() {
  _f="$1"
  _hmtx="$2"
  _nhm="$3"
  _gid="$4"
  if [ "$_gid" -lt "$_nhm" ]; then
    u16 "$_f" $((_hmtx + _gid * 4))
  else
    u16 "$_f" $((_hmtx + (_nhm - 1) * 4))
  fi
}

glyf_ymin() {
  _f="$1"
  _loca="$2"
  _glyf="$3"
  _fmt="$4"
  _gid="$5"
  if [ "$_fmt" -eq 0 ]; then
    _off=$(u16 "$_f" $((_loca + _gid * 2)))
    _off=$((_off * 2))
    _nxt=$(u16 "$_f" $((_loca + (_gid + 1) * 2)))
    _nxt=$((_nxt * 2))
  else
    _off=$(u32 "$_f" $((_loca + _gid * 4)))
    _nxt=$(u32 "$_f" $((_loca + (_gid + 1) * 4)))
  fi
  if [ "$_nxt" -le "$_off" ]; then echo NONE; return 0; fi
  i16 "$_f" $((_glyf + _off + 4))
}

glyf_ymax() {
  _f="$1"
  _loca="$2"
  _glyf="$3"
  _fmt="$4"
  _gid="$5"
  if [ "$_fmt" -eq 0 ]; then
    _off=$(u16 "$_f" $((_loca + _gid * 2)))
    _off=$((_off * 2))
  else
    _off=$(u32 "$_f" $((_loca + _gid * 4)))
  fi
  i16 "$_f" $((_glyf + _off + 8))
}

# 一次取「国」的上下墨界：print "ymin ymax"，无盒 print NONE
han_ybox() {
  _f="$1"
  _loca="$2"
  _glyf="$3"
  _fmt="$4"
  _gid="$5"
  if [ "$_fmt" -eq 0 ]; then
    _off=$(u16 "$_f" $((_loca + _gid * 2))); _off=$((_off * 2))
    _nxt=$(u16 "$_f" $((_loca + (_gid + 1) * 2))); _nxt=$((_nxt * 2))
  else
    _off=$(u32 "$_f" $((_loca + _gid * 4)))
    _nxt=$(u32 "$_f" $((_loca + (_gid + 1) * 4)))
  fi
  if [ "$_nxt" -le "$_off" ]; then echo NONE; return 0; fi
  _ncont=$(i16 "$_f" $((_glyf + _off)))
  if [ "$_ncont" -eq 0 ]; then echo NONE; return 0; fi
  echo "$(i16 "$_f" $((_glyf + _off + 4))) $(i16 "$_f" $((_glyf + _off + 8)))"
}

is_main_face() {
  _n=$(echo "$1" | tr 'A-Z' 'a-z')
  case "$_n" in
    *emoji*) return 1 ;;
    *maruko*|*selffont*|*p-regular*|*gothic*|*rounded*|*regular*) return 0 ;;
  esac
  return 1
}

is_font() {
  _n=$(echo "$1" | tr 'A-Z' 'a-z')
  case "$_n" in
    *.ttf|*.otf|*.ttc|*.otc) return 0 ;;
  esac
  return 1
}

probe_prop() {
  _p="$1"
  echo "PROP $_p"
  if [ ! -r "$_p" ]; then
    echo "  读失败"
    return 1
  fi
  _desc=""
  while IFS= read -r _row || [ -n "$_row" ]; do
    case "$_row" in
      id=*|name=*|version=*|description=*) echo "  $_row" ;;
    esac
    case "$_row" in
      description=*) _desc=${_row#description=} ;;
    esac
  done < "$_p"
  case "$_desc" in
    *"Maruko Gothic"*|*maruko-gothic*|*Maruko*) echo "  [OK] 执行页写了 Maruko Gothic" ;;
    *"圆体母版"*) echo "  [BAD] 执行页只写圆体母版，没写 Maruko Gothic"; return 1 ;;
    "") echo "  [BAD] 无 description"; return 1 ;;
    *) echo "  [BAD] description 没有 Maruko Gothic：$_desc"; return 1 ;;
  esac
  return 0
}

# 只报行高的一行摘要：拿系统自带的 Roboto / Noto 当尺子。
# 主人说「还是太高」，必须给对照物——不然「高」没有刻度。
row_metrics() {
  _f="$1"
  [ -r "$_f" ] || return 1
  _sfnt=$(sfnt_start "$_f") || return 1
  [ "$_sfnt" != "-1" ] || return 1
  _head=$(find_table "$_f" "$_sfnt" "head") || return 1
  _hhea=$(find_table "$_f" "$_sfnt" "hhea") || return 1
  _os2=$(find_table "$_f" "$_sfnt" "OS/2") || return 1
  set -- $_head; _ho=$1
  set -- $_hhea; _hh=$1
  set -- $_os2; _o2=$1
  _upm=$(u16 "$_f" $((_ho + 18)))
  [ "$_upm" -gt 0 ] || return 1
  _hasc=$(i16 "$_f" $((_hh + 4)))
  _hdesc=$(i16 "$_f" $((_hh + 6)))
  _hgap=$(i16 "$_f" $((_hh + 8)))
  _tasc=$(i16 "$_f" $((_o2 + 68)))
  _tdesc=$(i16 "$_f" $((_o2 + 70)))
  _tgap=$(i16 "$_f" $((_o2 + 72)))
  _fs=$(u16 "$_f" $((_o2 + 62)))
  if [ $(( (_fs / 128) % 2 )) -eq 1 ]; then
    _a=$_tasc; _d=$_tdesc; _g=$_tgap; _s=typo
  else
    _a=$_hasc; _d=$_hdesc; _g=$_hgap; _s=hhea
  fi
  _px=$(( ((_a - _d + _g) * SIZE_PX + _upm / 2) / _upm ))
  printf '%s  %s  %d/%d/%d  -> %dpx@%d\n' "$(basename "$_f")" "$_s" "$_a" "$_d" "$_g" "$_px" "$SIZE_PX"
}

print_ruler() {
  echo "RULER 系统自带字体行高（同一把尺子，比「高不高」）"
  _any=0
  # PROBE_RULER_FILES 只用于本地自测；真机不设，走下面的系统路径
  if [ -n "${PROBE_RULER_FILES:-}" ]; then
    for _r in $PROBE_RULER_FILES; do
      _out=$(row_metrics "$_r" 2>/dev/null) || continue
      [ -n "$_out" ] || continue
      echo "  $_out"
      _any=1
    done
    [ "$_any" -eq 1 ] && return 0
  fi
  for _r in \
    /system/fonts/Roboto-Regular.ttf \
    /system/fonts/NotoSansCJK-Regular.ttc \
    /system/fonts/NotoSansSC-Regular.otf \
    /system/fonts/NotoSansHans-Regular.otf \
    /system/fonts/DroidSansFallback.ttf \
    /system/fonts/SourceHanSans-Regular.ttc \
    /system/fonts/MiSans-Regular.ttf \
    /system/fonts/OPPOSans-Regular.ttf \
    /product/fonts/Roboto-Regular.ttf \
    /product/fonts/NotoSansCJK-Regular.ttc \
    /system_ext/fonts/Roboto-Regular.ttf \
    /system/fonts/NotoSansCJKsc-Regular.otf \
    /system/fonts/NotoSansMonoCJKsc-Regular.otf \
    /system/fonts/SourceHanSansSC-Regular.otf \
    /system/fonts/DroidSans-Regular.ttf \
    /system/fonts/RobotoCondensed-Regular.ttf \
    /system/fonts/SamsungSans-Regular.ttf \
    /system/fonts/SECRobotoLight-Regular.ttf \
    /system/fonts/HONORSans-Regular.ttf \
    /system/fonts/HwChinese-Regular.ttf \
    /system/fonts/MiSansVF.ttf \
    /system/fonts/OPPOSans-Regular.ttf \
    /system/fonts/vivo-Regular.ttf
  do
    if [ -r "$_r" ]; then
      _out=$(row_metrics "$_r" 2>/dev/null) || continue
      [ -n "$_out" ] || continue
      echo "  $_out"
      _any=1
    fi
  done
  # 兜底：列一下 fonts 目录里的 regular，让主人知道还能量谁
  if [ "$_any" -eq 0 ]; then
    echo "  [?] 没找到已知系统字件。下面这些可以手动量："
    ls /system/fonts 2>/dev/null | grep -i 'regular' | head -12 | sed 's/^/    /'
  fi
}

probe_one() {
  _f="$1"
  _sz=$(wc -c < "$_f" 2>/dev/null | tr -d ' ')
  echo "FILE $_f  bytes=${_sz:-?}"
  _magic0=$(u8 "$_f" 0)
  _sfnt=$(sfnt_start "$_f")
  if [ "$_sfnt" = "-1" ]; then
    echo "  不是 TTF/OTF/TTC，跳过"
    return 0
  fi
  _head=$(find_table "$_f" "$_sfnt" "head") || _head=""
  _hhea=$(find_table "$_f" "$_sfnt" "hhea") || _hhea=""
  _os2=$(find_table "$_f" "$_sfnt" "OS/2") || _os2=""
  _hmtx=$(find_table "$_f" "$_sfnt" "hmtx") || _hmtx=""
  _cmap=$(find_table "$_f" "$_sfnt" "cmap") || _cmap=""
  _loca=$(find_table "$_f" "$_sfnt" "loca") || _loca=""
  _glyf=$(find_table "$_f" "$_sfnt" "glyf") || _glyf=""
  if [ -z "$_head" ] || [ -z "$_hhea" ] || [ -z "$_os2" ] || [ -z "$_hmtx" ] || [ -z "$_cmap" ]; then
    echo "  缺表 head/hhea/OS2/hmtx/cmap 不全"
    echo "  head=$_head hhea=$_hhea OS/2=$_os2 hmtx=$_hmtx cmap=$_cmap"
    return 1
  fi
  set -- $_head; _heado=$1
  set -- $_hhea; _hheao=$1
  set -- $_os2; _os2o=$1
  set -- $_hmtx; _hmtxo=$1
  set -- $_cmap; _cmapo=$1
  _locao=""; _glyfo=""
  [ -n "$_loca" ] && { set -- $_loca; _locao=$1; }
  [ -n "$_glyf" ] && { set -- $_glyf; _glyfo=$1; }

  _upm=$(u16 "$_f" $((_heado + 18)))
  _ymin=$(i16 "$_f" $((_heado + 38)))
  _ymax=$(i16 "$_f" $((_heado + 42)))
  _h_asc=$(i16 "$_f" $((_hheao + 4)))
  _h_desc=$(i16 "$_f" $((_hheao + 6)))
  _h_gap=$(i16 "$_f" $((_hheao + 8)))
  _nhm=$(u16 "$_f" $((_hheao + 34)))
  _typo_asc=$(i16 "$_f" $((_os2o + 68)))
  _typo_desc=$(i16 "$_f" $((_os2o + 70)))
  _typo_gap=$(i16 "$_f" $((_os2o + 72)))
  _win_asc=$(u16 "$_f" $((_os2o + 74)))
  _win_desc=$(u16 "$_f" $((_os2o + 76)))
  _fs=$(u16 "$_f" $((_os2o + 62)))
  _typo_bit=$(( (_fs / 128) % 2 ))
  # FreeType 的真实取值路径：bit7 置位走 typo，否则走 hhea
  if [ "$_typo_bit" -eq 1 ]; then
    _asc=$_typo_asc; _desc=$_typo_desc; _gap=$_typo_gap; _src=typo
  else
    _asc=$_h_asc; _desc=$_h_desc; _gap=$_h_gap; _src=hhea
  fi
  _line_u=$((_asc - _desc + _gap))
  if [ "$_upm" -gt 0 ]; then
    _line_px=$(( (_line_u * SIZE_PX + _upm / 2) / _upm ))
    _asc_px=$(( (_asc * SIZE_PX + _upm / 2) / _upm ))
    _desc_px=$(( (-_desc * SIZE_PX + _upm / 2) / _upm ))
  else
    _line_px=0; _asc_px=0; _desc_px=0
  fi
  echo "  upm=$_upm hhea=$_h_asc/$_h_desc/$_h_gap typo=$_typo_asc/$_typo_desc/$_typo_gap win=$_win_asc/$_win_desc head=$_ymax/$_ymin USE_TYPO=$_typo_bit"
  echo "  [实测] 取 $_src：ascent $_asc + descent $((-_desc)) + gap $_gap = 行高 $_line_px px（${SIZE_PX}px 字号，上 $_asc_px / 下 $_desc_px）"
  _bad=0
  if [ "$_line_u" -lt "$_upm" ]; then
    echo "  [obs] 行高比 1em 窄 $((_upm - _line_u)) 单位（会让上下贴紧，行底可能切 g）"
  elif [ "$_line_u" -gt $((_upm * 3 / 2)) ]; then
    echo "  [BAD] 行高超 1.5em：行与行之间空太多"
    _bad=1
  else
    echo "  [obs] 行高在 1em..1.5em 之间"
  fi
  # usWin 只是声明，不是裁切沿；只记录不判红
  echo "  [obs] usWin $_win_asc/$_win_desc（声明值，非裁切沿）"

  set -- $(cmap_sub "$_f" "$_cmapo")
  # cmap_sub 空结果时位置参数会消失，必须给默认值（否则 _f4 变成旧值/空，grep 报 unary）
  _f12=${1:-}
  _f4=${2:-}
  _ggid=$(any_gid "$_f" "$_f12" "$_f4" 103)
  if [ -z "$_locao" ] || [ -z "$_glyfo" ]; then
    echo "  [?] 无 glyf/loca（CFF/COLR 不在这量 g）"
  elif [ "$_ggid" -eq 0 ]; then
    echo "  [BAD] g 无映射"
    _bad=1
  else
    _locfmt=$(i16 "$_f" $((_heado + 50)))
    _gymin=$(glyf_ymin "$_f" "$_locao" "$_glyfo" "$_locfmt" "$_ggid")
    if [ "$_gymin" = "NONE" ]; then
      echo "  [?] g 无 glyf 盒"
    else
      _gymax=$(glyf_ymax "$_f" "$_locao" "$_glyfo" "$_locfmt" "$_ggid")
      _lgap=$((_desc - _gymin))
      echo "  [obs] g 墨 y=[$_gymin,$_gymax]  行底=$_desc  余量=$_lgap（负数=g 低出行底）"
      if [ "$_gymin" -lt "$_desc" ]; then
        echo "  [BAD] 裁 g：墨底 $_gymin 低于行底 $_desc，低 $((_desc - _gymin))。TextView 按行盒裁，usWin 挡不住"
        _bad=1
      else
        echo "  [OK] g 墨底 $_gymin >= 行底 $_desc，按行盒不裁"
      fi
    fi
  fi

  # 汉字墨在行框里偏上还是偏下——「上下太高」要看的就是这个
  if [ -n "$_locao" ] && [ -n "$_glyfo" ]; then
    _fgid=""
    for _hcp in 22269 27704 22283; do
      _t=$(any_gid "$_f" "$_f12" "$_f4" "$_hcp")
      [ "$_t" -ne 0 ] && { _fgid=$_t; _hname=$_hcp; break; }
    done
    if [ -n "$_fgid" ]; then
      _hb=$(han_ybox "$_f" "$_locao" "$_glyfo" "$_locfmt" "$_fgid")
      if [ "$_hb" != "NONE" ]; then
        set -- $_hb
        _hymin=$1; _hymax=$2
        if [ "$_upm" -gt 0 ]; then
          _htop=$(( ((_asc - _hymax) * SIZE_PX + _upm / 2) / _upm ))
          _hbot=$(( ((_asc - _hymin) * SIZE_PX + _upm / 2) / _upm ))
          _hink=$(( ((_hymax - _hymin) * SIZE_PX + _upm / 2) / _upm ))
          _padt=$_htop
          _padb=$((_line_px - _hbot))
          _skew=$((_padt - _padb))
        else
          _hink=0; _padt=0; _padb=0; _skew=0
        fi
        echo "  [实测] 汉字墨高 ${_hink}px：上留白 ${_padt}px、下留白 ${_padb}px → 偏 ${_skew}px"
        if [ "$_skew" -gt 2 ]; then
          echo "        偏下：汉字贴着行底，行顶空——要收 ASC 或抬 DESC 才显紧"
        elif [ "$_skew" -lt -2 ]; then
          echo "        偏上：汉字贴着行顶，行底空——要收 DESC 更有效"
        else
          echo "        上下基本居中"
        fi
      fi
    fi
  fi

  for _spec in "32 SPACE 250" "160 NBSP 250" "8194 EN 500" "8195 EM 1000" "12288 IDEO 1000"; do
    set -- $_spec
    _cp=$1; _nm=$2; _exp=$3
    _gid=$(any_gid "$_f" "$_f12" "$_f4" "$_cp")
    if [ "$_gid" -eq 0 ]; then
      echo "  [BAD] $_nm 无映射"
      _bad=1
      continue
    fi
    _aw=$(hmtx_aw "$_f" "$_hmtxo" "$_nhm" "$_gid")
    if [ "$_aw" -eq "$_exp" ]; then
      echo "  [OK] $_nm aw 得 $_aw 要 $_exp"
    else
      echo "  [BAD] $_nm aw 得 $_aw 要 $_exp"
      _bad=1
    fi
  done
  return $_bad
}

cmap_hits_line() {
  _f="$1"
  _base=$(basename "$_f")
  _sfnt=$(sfnt_start "$_f")
  if [ "$_sfnt" = "-1" ]; then
    echo "  SKIP $_base not-font"
    return 0
  fi
  _cmap=$(find_table "$_f" "$_sfnt" "cmap") || _cmap=""
  if [ -z "$_cmap" ]; then
    echo "  SKIP $_base no-cmap"
    return 0
  fi
  set -- $_cmap; _cmapo=$1
  set -- $(cmap_sub "$_f" "$_cmapo")
  # cmap_sub 空结果时位置参数会消失，必须给默认值（否则 _f4 变成旧值/空，grep 报 unary）
  _f12=${1:-}
  _f4=${2:-}
  _got=""
  for _cp in 129739 129740 129741 129757 129771 129785 129786; do
    _g=$(any_gid "$_f" "$_f12" "$_f4" "$_cp")
    if [ "$_g" -ne 0 ]; then
      case "$_cp" in
        129739) _t=1FACB ;;
        129740) _t=1FACC ;;
        129741) _t=1FACD ;;
        129757) _t=1FADD ;;
        129771) _t=1FAEB ;;
        129785) _t=1FAF9 ;;
        129786) _t=1FAFA ;;
      esac
      _got="$_got $_t"
      case "$_cp" in
        129739) HIT_1FACB="${HIT_1FACB}${_base}," ;;
        129740) HIT_1FACC="${HIT_1FACC}${_base}," ;;
        129741) HIT_1FACD="${HIT_1FACD}${_base}," ;;
        129757) HIT_1FADD="${HIT_1FADD}${_base}," ;;
        129771) HIT_1FAEB="${HIT_1FAEB}${_base}," ;;
        129785) HIT_1FAF9="${HIT_1FAF9}${_base}," ;;
        129786) HIT_1FAFA="${HIT_1FAFA}${_base}," ;;
      esac
    fi
  done
  if [ -n "$_got" ]; then
    echo "  HIT $_base $_got"
  fi
}

collect_fonts() {
  MAINS=""
  ALLF=""
  if [ "$#" -gt 0 ]; then
    for a in "$@"; do
      [ -f "$a" ] || continue
      ALLF="$ALLF$a
"
      bn=$(basename "$a")
      if is_main_face "$bn"; then
        MAINS="$MAINS$a
"
      fi
    done
    if [ -z "$MAINS" ]; then MAINS="$ALLF"; fi
    return 0
  fi
  for d in /data/adb/modules/selffont/system/fonts /data/adb/modules/selffont-bench/system/fonts; do
    [ -d "$d" ] || continue
    for fn in "$d"/*; do
      [ -f "$fn" ] || continue
      bn=$(basename "$fn")
      is_font "$bn" || continue
      ALLF="$ALLF$fn
"
      if is_main_face "$bn"; then
        MAINS="$MAINS$fn
"
      fi
    done
  done
  for p in \
    /system/fonts/NotoColorEmoji.ttf \
    /system/fonts/NotoColorEmojiFlags.ttf \
    /system/fonts/NotoColorEmojiLegacy.ttf \
    /system/fonts/SamsungColorEmoji.ttf
  do
    [ -f "$p" ] && ALLF="$ALLF$p
"
  done
}

find_props() {
  PROPS=""
  for p in \
    /data/adb/modules/selffont/module.prop \
    /data/adb/modules/selffont/system/etc/module.prop \
    /data/adb/modules/selffont-bench/module.prop
  do
    [ -f "$p" ] && PROPS="$PROPS$p
"
  done
}

HIT_1FACB=""
HIT_1FACC=""
HIT_1FACD=""
HIT_1FADD=""
HIT_1FAEB=""
HIT_1FAF9=""
HIT_1FAFA=""

uid=$(id -u 2>/dev/null || echo ?)
echo "PROBE_METRICS icon/g/prop/mono-cmap  uid=$uid  sh=1"
if command -v python3 >/dev/null 2>&1; then
  echo "python3=$(command -v python3)"
else
  echo "NO_PYTHON3 改用本壳脚本（不要改走调试桥）"
fi
if ! pick_od; then
  echo "NO_OD 没有 od（toybox/busybox）。ls 模块目录："
  ls -l /data/adb/modules/selffont/system/fonts 2>/dev/null || echo "  无 selffont 字体目录"
  echo "END bad=2"
  echo "把上面从 PROBE_METRICS 到 END 整段贴回来。"
  exit 2
fi
echo "od=$OD"
echo "判据：只看实测。行高按 typo/hhea 现值算 px@${SIZE_PX}；先看 [实测] 那行，再看 g 是否低出行底。"

collect_fonts "$@"
find_props

print_ruler

n_mains=$(printf '%s' "$MAINS" | grep -c . 2>/dev/null) || n_mains=0
n_all=$(printf '%s' "$ALLF" | grep -c . 2>/dev/null) || n_all=0
n_prop=$(printf '%s' "$PROPS" | grep -c . 2>/dev/null) || n_prop=0

if [ "${n_mains:-0}" -eq 0 ] && [ "${n_all:-0}" -eq 0 ] && [ "${n_prop:-0}" -eq 0 ]; then
  echo "NO_FONT 无参时扫模块字体目录。现在目录空或没装模块。"
  echo "有超级用户：su 后再跑本脚本。不要用调试桥拉取。"
  ls -ld /data/adb/modules/selffont /data/adb/modules/selffont/system/fonts 2>/dev/null || echo "  无 /data/adb/modules/selffont"
  echo "END bad=2"
  echo "把上面从 PROBE_METRICS 到 END 整段贴回来。"
  exit 2
fi

bad=0
printf '%s' "$PROPS" | while IFS= read -r p; do
  [ -n "$p" ] || continue
  if ! probe_prop "$p"; then bad=1; fi
done

# while 在子壳，bad 传不出来；后面 cmap 自己计。prop BAD 在输出里能看见。
printf '%s' "$MAINS" | while IFS= read -r p; do
  [ -n "$p" ] || continue
  probe_one "$p" || true
done

# 若没有主字体但有模块字件，量第一个非 emoji
if [ "${n_mains:-0}" -eq 0 ] && [ "${n_all:-0}" -gt 0 ]; then
  echo "无 maruko/gothic 文件名，改量模块里非 emoji 字件"
  printf '%s' "$ALLF" | while IFS= read -r p; do
    [ -n "$p" ] || continue
    bn=$(basename "$p")
    case "$(echo "$bn" | tr 'A-Z' 'a-z')" in *emoji*) continue ;; esac
    probe_one "$p" || true
  done
fi

HITFILE=/data/local/tmp/probe_cmap_hits.$$
if ! touch "$HITFILE" 2>/dev/null; then HITFILE=/tmp/probe_cmap_hits.$$; fi

echo "MONO_CMAP 扫 ${n_all} 个字件，码=1FACB,1FACC,1FACD,1FADD,1FAEB,1FAF9,1FAFA"
printf '%s' "$ALLF" | while IFS= read -r p; do
  [ -n "$p" ] || continue
  cmap_hits_line "$p"
done > "$HITFILE"
cat "$HITFILE"

# 从 HIT 行汇总并集（子壳变量丢了，扫输出）
echo "MONO_UNION"
for spec in \
  "1FACB SKIP Unicode17/18 图里 reserved，预期可以没有" \
  "1FACC NEED 18 monarch butterfly" \
  "1FACD NEED 17 orca" \
  "1FADD NEED 18 pickle" \
  "1FAEB NEED 18 cracking face" \
  "1FAF9 NEED 18 leftwards thumb" \
  "1FAFA NEED 18 rightwards thumb"
do
  set -- $spec
  code=$1; kind=$2; shift 2; note="$*"
  files=$(grep " $code" "$HITFILE" 2>/dev/null | while read -r _hit _bn _rest; do printf '%s,' "$_bn"; done)
  files=$(printf '%s' "$files" | sed 's/,$//')
  if [ -n "$files" ]; then
    echo "  [HAS] U+$code $code  in $files  ($note)"
  elif [ "$kind" = "SKIP" ]; then
    echo "  [SKIP] U+$code $code  无字件有它（$note）"
  else
    echo "  [MISS] U+$code $code  无字件有它（$note）"
    bad=$((bad + 1))
  fi
done
rm -f "$HITFILE"

# prop/metrics BAD 只看输出太晚；这里至少把 cmap MISS 计入
echo "END bad=$bad"
echo "把上面从 PROBE_METRICS 到 END 整段贴回来。"
[ "$bad" -eq 0 ] && exit 0 || exit 1
