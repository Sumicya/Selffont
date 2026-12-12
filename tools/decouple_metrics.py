#!/usr/bin/env python3
# 解耦测试包专用的行度量改写器（2026-12-12 主人令「a」：出解耦测试包装机对照两处裁字视图）。
#
# 背景：QS WiFi 卡「已连接」与天气组件行在使用 519（母版原生行度量：hhea 1160/−288、
# typo 880/−120、usWin 1160/288、USE_TYPO_METRICS=0）时底被 view 削掉约 2–3px。
# 本工具按主人点明的方案把三张表改写成「默认高度解耦」形态：
#   hhea 1160/−288 -> 880/−120（lineGap 0 不动）
#   typo 880/−120  （已是该形态，照抄不强行再动）
#   usWin 1160/288 -> 1322/549（覆盖 CJK 真墨迹 head −549/1322，避免 usWin 侧再被裁）
#   fsSelection |= 0x80（USE_TYPO_METRICS=1），REGULAR 位 0x40 不动
# 脚本只允许从「母版原生」输入产出「解耦形态」，其它输入直接拒绝，
# 防止把上游已经改过的件静默再改一遍冒充测试包。

from __future__ import annotations

import argparse

from fontTools.ttLib import TTFont

MOTHER_HHEA = (1160, -288, 0)
MOTHER_TYPO = (880, -120, 0)
MOTHER_WIN = (1160, 288)
TARGET_HHEA = (880, -120, 0)
TARGET_WIN = (1322, 549)
USE_TYPO = 0x80
REGULAR_BIT = 0x40


def decouple(src: str, dst: str) -> None:
    font = TTFont(src)
    hhea, os2 = font["hhea"], font["OS/2"]

    got = (hhea.ascent, hhea.descent, hhea.lineGap)
    if got != MOTHER_HHEA:
        raise SystemExit(f"拒绝：输入 hhea 是 {got}，不是母版原生 {MOTHER_HHEA}（只允许解耦母版原生件）")
    got_typo = (os2.sTypoAscender, os2.sTypoDescender, os2.sTypoLineGap)
    if got_typo != MOTHER_TYPO:
        raise SystemExit(f"拒绝：输入 typo 是 {got_typo}，不是母版原生 {MOTHER_TYPO}")
    got_win = (os2.usWinAscent, os2.usWinDescent)
    if got_win != MOTHER_WIN:
        raise SystemExit(f"拒绝：输入 usWin 是 {got_win}，不是母版原生 {MOTHER_WIN}")
    if os2.fsSelection & USE_TYPO:
        raise SystemExit("拒绝：输入已开 USE_TYPO_METRICS，不是母版原生件")
    if not (os2.fsSelection & REGULAR_BIT):
        raise SystemExit(f"拒绝：输入 fsSelection={os2.fsSelection:#04x} 缺 REGULAR 位 0x40")

    before = {
        "hhea": (hhea.ascent, hhea.descent, hhea.lineGap),
        "typo": got_typo,
        "win": got_win,
        "fsSelection": os2.fsSelection,
        "head": (font["head"].yMin, font["head"].yMax),
    }

    hhea.ascent, hhea.descent, hhea.lineGap = TARGET_HHEA
    os2.sTypoAscender, os2.sTypoDescender, os2.sTypoLineGap = got_typo  # 照抄，不强行对齐
    os2.usWinAscent, os2.usWinDescent = TARGET_WIN
    os2.fsSelection = os2.fsSelection | USE_TYPO

    font.save(dst)

    after = {
        "hhea": TARGET_HHEA,
        "typo": got_typo,
        "win": TARGET_WIN,
        "fsSelection": os2.fsSelection,
        "head": (font["head"].yMin, font["head"].yMax),
    }
    for key in before:
        print(f"{key:12s} {before[key]}  ->  {after[key]}")
    print("解耦形态已写入", dst)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("src")
    parser.add_argument("-o", "--output", required=True)
    args = parser.parse_args()
    decouple(args.src, args.output)
