#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# 反例测试：旧清理规则会删除状态文件，导致 skia.sh 在下次启动时回到默认 on。
set -eu

ROOT=$(CDPATH= cd "$(dirname "$0")/.." && pwd)
TMP=$(mktemp -d "${TMPDIR:-/tmp}/selffont-garbage-test.XXXXXX")
trap 'rm -rf "$TMP"' 0 HUP INT TERM

mkdir -p "$TMP/data/adb"
STATE="$TMP/data/adb/selffont-skia.state"
LOG="$TMP/data/adb/selffont-selftest.log"
printf 'mode=off\nver=test\n' > "$STATE"
printf 'temporary log\n' > "$LOG"

SELFFONT_SCAN_BASE="$TMP" SELFFONT_SKIA_STATE="$STATE" \
    sh "$ROOT/tools/check_garbage.sh" --delete > "$TMP/output"

if [ ! -f "$STATE" ]; then
    cat "$TMP/output"
    echo "FAIL: Skia state file was deleted" >&2
    exit 1
fi
if [ -e "$LOG" ]; then
    cat "$TMP/output"
    echo "FAIL: disposable log was not deleted" >&2
    exit 1
fi

echo "garbage selftest: state preserved; disposable log removed"
