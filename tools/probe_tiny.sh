#!/system/bin/sh
# 短行探针。已在 :/ # 时 sh。不要 su -c。
T=/data/data/com.termux/files/usr/bin
PATH=$T:/system/bin:/system/xbin:$PATH
export PATH
echo PROBE_METRICS uid=$(id -u) tiny=1
command -v python3 >/dev/null \
 && echo python3=$(command -v python3) \
 || echo NO_PYTHON3
if ! command -v od >/dev/null; then
 echo NO_OD
 ls /data/adb/modules/selffont/system/fonts
 echo END bad=2
 exit 2
fi
O(){ od -An -t u1 -j $2 -N $3 "$1"; }
u16(){ set -- $(O "$1" $2 2)
 echo $(($1*256+$2)); }
i16(){ u=$(u16 "$1" $2)
 if [ $u -gt 32767 ]
 then echo $((u-65536))
 else echo $u; fi; }
u32(){ set -- $(O "$1" $2 4)
 echo $(($1*16777216+$2*65536+$3*256+$4)); }
# tag u32: head hhea OS/2 cmap loca glyf
TH=1751474532
TA=1751672161
T2=1330851634
TC=1668112752
TL=1819239265
TG=1735162214
ft(){
 f=$1; s=$2; w=$3
 n=$(u16 "$f" $((s+4)))
 i=0
 while [ $i -lt $n ]; do
  r=$((s+12+i*16))
  t=$(u32 "$f" $r)
  if [ $t -eq $w ]; then
   u32 "$f" $((r+8)); return
  fi
  i=$((i+1))
 done
 echo 0
}
sf(){
 b0=$(u16 "$1" 0)
 # 00 01 -> 1 ; OTTO 4F54=20308
 if [ $b0 -eq 1 ]; then echo 0; return; fi
 b=$(u32 "$1" 0)
 # ttcf
 if [ $b -eq 1953784678 ]; then
  u32 "$1" 12; return
 fi
 # true / OTTO
 if [ $b -eq 1953658213 ]; then echo 0; return; fi
 if [ $b -eq 1330926671 ]; then echo 0; return; fi
 echo -1
}
csub(){
 f=$1; c=$2
 n=$(u16 "$f" $((c+2)))
 i=0; f12=0; f4=0
 while [ $i -lt $n ]; do
  rec=$((c+4+i*8))
  o=$(u32 "$f" $((rec+4)))
  a=$((c+o))
  fmt=$(u16 "$f" $a)
  [ $fmt -eq 12 ] && [ $f12 -eq 0 ] && f12=$a
  [ $fmt -eq 4 ] && [ $f4 -eq 0 ] && f4=$a
  i=$((i+1))
 done
 echo $f12 $f4
}
g12(){
 f=$1; o=$2; cp=$3
 ng=$(u32 "$f" $((o+12)))
 lo=0; hi=$((ng-1))
 while [ $lo -le $hi ]; do
  m=$(( (lo+hi)/2 ))
  go=$((o+16+m*12))
  s=$(u32 "$f" $go)
  e=$(u32 "$f" $((go+4)))
  if [ $cp -lt $s ]; then hi=$((m-1))
  elif [ $cp -gt $e ]; then lo=$((m+1))
  else sg=$(u32 "$f" $((go+8)))
   echo $((sg+cp-s)); return
  fi
 done
 echo 0
}
g4(){
 f=$1; o=$2; cp=$3
 [ $cp -gt 65535 ] && { echo 0; return; }
 sx=$(u16 "$f" $((o+6)))
 seg=$((sx/2))
 lo=0; hi=$((seg-1)); i=-1
 while [ $lo -le $hi ]; do
  m=$(( (lo+hi)/2 ))
  en=$(u16 "$f" $((o+14+m*2)))
  if [ $en -lt $cp ]; then lo=$((m+1))
  else i=$m; hi=$((m-1)); fi
 done
 [ $i -lt 0 ] && { echo 0; return; }
 st=$(u16 "$f" $((o+16+2*seg+i*2)))
 [ $cp -lt $st ] && { echo 0; return; }
 d=$(i16 "$f" $((o+16+4*seg+i*2)))
 ro=$(u16 "$f" $((o+16+6*seg+i*2)))
 if [ $ro -eq 0 ]; then
  echo $(( (cp+d)&65535 )); return
 fi
 p=$((o+16+6*seg+i*2+ro+2*(cp-st)))
 g=$(u16 "$f" $p)
 [ $g -eq 0 ] && { echo 0; return; }
 echo $(( (g+d)&65535 ))
}
gid(){
 f=$1; a=$2; b=$3; cp=$4
 g=0
 [ $a -gt 0 ] && g=$(g12 "$f" $a $cp)
 [ $g -eq 0 ] && [ $b -gt 0 ] && g=$(g4 "$f" $b $cp)
 echo $g
}
one(){
 f=$1
 echo FILE $f
 s=$(sf "$f")
 [ "$s" = "-1" ] && { echo "  skip"; return; }
 ho=$(ft "$f" $s $TH)
 ao=$(ft "$f" $s $TA)
 o2=$(ft "$f" $s $T2)
 co=$(ft "$f" $s $TC)
 lo=$(ft "$f" $s $TL)
 go=$(ft "$f" $s $TG)
 if [ $ho -eq 0 ] || [ $ao -eq 0 ]; then
  echo "  缺表"; return
 fi
 asc=$(i16 "$f" $((ao+4)))
 desc=$(i16 "$f" $((ao+6)))
 wa=$(u16 "$f" $((o2+74)))
 wd=$(u16 "$f" $((o2+76)))
 extra=$((-120-desc))
 lh=$((asc-desc))
 echo "  hhea=$asc/$desc win=$wa/$wd"
 echo "  行高=$lh 格子差=$extra"
 if [ $extra -gt 0 ]; then
  echo "  [BAD] 图标下移行底 $desc"
 else
  echo "  [OK] 格子差 $extra"
 fi
 set -- $(csub "$f" $co)
 a=$1; b=$2
 gg=$(gid "$f" $a $b 103)
 if [ $lo -eq 0 ] || [ $go -eq 0 ]; then
  echo "  [?] 无 glyf"
 elif [ $gg -eq 0 ]; then
  echo "  [BAD] g 无映射"
 else
  fmt=$(i16 "$f" $((ho+50)))
  if [ $fmt -eq 0 ]; then
   off=$(u16 "$f" $((lo+gg*2)))
   off=$((off*2))
  else
   off=$(u32 "$f" $((lo+gg*4)))
  fi
  ymin=$(i16 "$f" $((go+off+4)))
  ymax=$(i16 "$f" $((go+off+8)))
  lg=$((desc-ymin))
  echo "  [obs] g y=[$ymin,$ymax] 字母差=$lg"
  if [ $ymin -lt $desc ]; then
   echo "  [BAD] 裁 g 墨底 $ymin < $desc"
  else
   echo "  [OK] g 墨底 $ymin >= $desc"
  fi
 fi
}
hit(){
 f=$1
 s=$(sf "$f")
 [ "$s" = "-1" ] && return
 co=$(ft "$f" $s $TC)
 [ $co -eq 0 ] && return
 set -- $(csub "$f" $co)
 a=$1; b=$2
 bn=$(basename "$f")
 got=
 for spec in "129739 1FACB" "129740 1FACC" \
  "129741 1FACD" "129757 1FADD" \
  "129771 1FAEB" "129785 1FAF9" \
  "129786 1FAFA"
 do
  set -- $spec
  g=$(gid "$f" $a $b $1)
  if [ $g -ne 0 ]; then
   got="$got $2"
   echo HIT $bn $2
  fi
 done
}
echo 格子=880/-120
echo "两差：格子差=行底减-120"
echo "字母差=行底减g墨底"
ALL=
MAIN=
if [ -f "$1" ]; then
 ALL="$1
"
 MAIN="$1
"
 echo FILE_ARG $1
fi
for d in \
 /data/adb/modules/selffont/system/fonts \
 /data/adb/modules/selffont-bench/system/fonts
do
 [ -d "$d" ] || continue
 for fn in "$d"/*; do
  [ -f "$fn" ] || continue
  case $fn in
   *.ttf|*.otf|*.ttc) ;;
   *) continue ;;
  esac
  ALL="$ALL$fn
"
  bn=$(basename "$fn" | tr A-Z a-z)
  case $bn in
   *emoji*) ;;
   *) MAIN="$MAIN$fn
" ;;
  esac
 done
done
for p in \
 /system/fonts/NotoColorEmoji.ttf \
 /system/fonts/NotoColorEmojiFlags.ttf \
 /system/fonts/SamsungColorEmoji.ttf
do
 [ -f "$p" ] && ALL="$ALL$p
"
done
# Via 豆腐（文件层）：挂载的 NotoColorEmoji 是不是模块那份、带不带 COLR
MC=/data/adb/modules/selffont/system/fonts/NotoColorEmoji.ttf
for p in /system/fonts/NotoColorEmoji.ttf "$MC"
do
 if [ ! -f "$p" ]
 then echo "EMOJI $p MISSING"
  continue
 fi
 sz=$(wc -c <"$p" | tr -d ' ')
 s=$(sf "$p")
 c1=0
 c2=0
 if [ "$s" != "-1" ]
 then
  [ "$(ft "$p" $s 1129270354)" != 0 ] && c1=1
  [ "$(ft "$p" $s 1129333068)" != 0 ] && c2=1
 fi
 echo "EMOJI $p bytes=$sz COLR=$c1 CPAL=$c2"
done
if [ -f /system/fonts/NotoColorEmoji.ttf ] && [ -f "$MC" ]
then
 if cmp -s /system/fonts/NotoColorEmoji.ttf "$MC"
 then echo "EMOJI_CMP SAME"
 else echo "EMOJI_CMP DIFF"
 fi
fi
# fonts.xml 引的 emoji 字件 /system/fonts 是否都在（缺一个就整族豆腐）
for x in /system/etc/fonts.xml /system_ext/etc/fonts.xml
do
 [ -f "$x" ] || continue
 echo "XML_EMOJI $x"
 grep -io '[A-Za-z0-9._-]*emoji[A-Za-z0-9._-]*\.ttf' "$x" \
  | sort -u | while read -r n
 do
  if [ -f "/system/fonts/$n" ]
  then echo "  [OK] $n"
  else echo "  [MISS] $n"
  fi
 done
done
for p in \
 /data/adb/modules/selffont/module.prop \
 /data/adb/modules/selffont-bench/module.prop
do
 [ -f "$p" ] || continue
 echo PROP $p
 grep -E '^(id|name|version|description)=' "$p"
 if grep -q Maruko "$p"; then
  echo "  [OK] Maruko"
 else
  echo "  [BAD] 无 Maruko"
 fi
done
if [ -z "$ALL" ]; then
 echo NO_FONT
 ls -ld /data/adb/modules/selffont \
  /data/adb/modules/selffont/system/fonts
 echo END bad=2
 exit 2
fi
if [ -z "$MAIN" ]; then MAIN=$ALL; fi
printf '%s' "$MAIN" | while read f; do
 [ -n "$f" ] || continue
 case $(basename "$f" | tr A-Z a-z) in
  *emoji*) continue ;;
 esac
 one "$f"
done
echo MONO_CMAP
HF=/tmp/phits.$$
if [ -w /data/local/tmp ]; then
 HF=/data/local/tmp/phits.$$
fi
printf '%s' "$ALL" | while read f; do
 [ -n "$f" ] || continue
 hit "$f"
done > "$HF"
cat "$HF"
echo MONO_UNION
bad=0
for spec in \
 "1FACB SKIP reserved" \
 "1FACC NEED butterfly" \
 "1FACD NEED orca" \
 "1FADD NEED pickle" \
 "1FAEB NEED face" \
 "1FAF9 NEED lthumb" \
 "1FAFA NEED rthumb"
do
 set -- $spec
 c=$1; k=$2; shift 2
 if grep -q " $c" "$HF" 2>/dev/null; then
  echo "  [HAS] U+$c $*"
 else
  if [ $k = SKIP ]; then
   echo "  [SKIP] U+$c $*"
  else
   echo "  [MISS] U+$c $*"
   bad=$((bad+1))
  fi
 fi
done
rm -f "$HF"
echo END bad=$bad
echo 把 PROBE_METRICS 到 END 贴回来
