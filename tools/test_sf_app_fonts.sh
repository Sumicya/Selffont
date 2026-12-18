#!/bin/sh
set -eu
ROOT=$(mktemp -d)
trap 'rm -rf "$ROOT"' EXIT HUP INT TERM
mkdir -p "$ROOT/system/etc" "$ROOT/data/adb/modules/selffont/system/fonts" \
         "$ROOT/proc/123/cmdline" "$ROOT/proc/123/root/system/fonts"
cat > "$ROOT/system/etc/fonts.xml" <<'XML'
<familyset>
  <family name="sans-serif"><font>Roboto-Regular.ttf</font></family>
  <family name="zdigit"><font>OEM-Digit.ttf</font></family>
  <family name="zdigit-for-medium"><font>OEM-Digit-Medium.ttf</font></family>
  <family name="calendar-numeric"><font>CalendarDigits.ttf</font></family>
</familyset>
XML
cat > "$ROOT/data/adb/modules/selffont/module.prop" <<'PROP'
id=selffont
version=test
PROP
: > "$ROOT/data/adb/modules/selffont/system/fonts/Selffont-Test.ttf"
: > "$ROOT/proc/123/root/system/fonts/Selffont-Test.ttf"
printf 'com.coloros.weather2\000' > "$ROOT/proc/123/cmdline"
OUT=$(SELFFONT_FAKE_ROOT=1 SELFFONT_ROOT="$ROOT" \
      SELFFONT_MODULES=/data/adb/modules sh tools/sf-app-fonts.sh)
printf '%s\n' "$OUT" | grep -q 'family: zdigit'
printf '%s\n' "$OUT" | grep -q 'family: zdigit-for-medium'
printf '%s\n' "$OUT" | grep -q 'family: calendar-numeric'
printf '%s\n' "$OUT" | grep -q 'com.coloros.weather2'
printf '%s\n' "$OUT" | grep -q 'Selffont-visible-files=1'
printf '%s\n' "$OUT" | grep -q '历史真机记录显示全局接管'
printf '%s\n' 'sf-app-fonts fixture: PASS'
