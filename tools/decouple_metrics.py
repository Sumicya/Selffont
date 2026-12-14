#!/usr/bin/env python3
# 实验测试包专用的行度量改写器（2026-12-12）。
#
# 两个变体，都只允许从「母版原生」输入产出，其它输入直接拒绝，
# 防止把上游已经改过的件静默再改一遍冒充测试包。
#
# variant=decouple（2026-12-12 主人令「a」）：QS WiFi 卡「已连接」与天气组件行真机对照。
#   hhea 1160/−288 -> 880/−120（lineGap 0 不动）
#   typo 880/−120  （已是该形态，照抄不强行再动）
#   usWin 1160/288 -> 1322/549（覆盖 CJK 真墨迹 head −549/1322，避免 usWin 侧再被裁）
#   fsSelection |= 0x80（USE_TYPO_METRICS=1），REGULAR 位 0x40 不动
#
# variant=inkcenter（2026-12-12 主人令「a」，Bilibili 推荐行图标 vs 文字墨迹对齐真机对照）：
#   实测（Screenshot_2026-12-12-17-14-47-48，1272×2800）：六行推荐项图标
#   （圆角方块+三角／列表，Bilibili 内置 drawable，不在字体里）恒比同行文字墨迹
#   高出 6–9px（数字 ink 20px → 约半个字高）；顶部统计行 Δ≈1px、弹幕胶囊 Δ≈0，属正常。
#   机制假设：渲染时 icon 锚在行盒／基线几何上，数字墨迹压在基线下，
#   母版原生 hhea（1160/−288）的行盒中心在基线上方约 436 个单位，
#   数字 ink 中心在基线上方 350 个单位（cap 700u），图标随盒心浮起。
#   本变体把两张表改成「以墨迹中心对称」的盒子：
#     hhea (1000, −300, 0)
#     typo (1000, −300, 0)   ← 两表同值，与 fsSelection 位无关，Android 无论按哪张读都同盒
#     usWin 1160/288 不动、head 不动、轮廓／cmap／advance 一律不动
#     fsSelection |= 0x80（USE_TYPO_METRICS=1）——两表同值，该位只是排除读法分歧
#   不切墨判据：CJK 墨顶 883 ≤ 1000（余 117）；g／j／y 墨底 −216 ≥ −300（余 84）。
#   行距比母版（1.448em）收窄到 1.3em——与「上下定位漂」不同源，换届若仍被判
#   「行距变窄」由主人定，不自选回退。
#
# variant=linebox（2026-12-14，主人点名「974/−216 出包」）：
#   这一档是 2026-11-27 真机判「过」的历史值（git 记录原话：
#   「框心 380.5（≈墨心 377.4，贴近设备 380 正中带）」），后被 588bc30
#   「整份重写」撤销、3465cdc 换成设备原生 1048/−271（框心 388.5）。
#   hhea 974/−216/0、typo 974/−216/0
#   **不开 USE_TYPO_METRICS**（两种读法同值，开不开都一样；
#     不开这一位是为了让本变体只测「hhea 换值」一件事，
#     与 inkcenter 的「开位 + 换值」两步分开，免得读法分歧混进结论）
#   usWin 1160/288 不动、head 不动、轮廓／cmap／advance 一律不动
#   不切墨判据：CJK 墨顶 883 ≤ 974（余 91）；g／j／y 墨底 −216 ≥ −216（余 0，贴底不裁）
#   行距比 1048/−271（1.319em）收窄到 1.190em，比母版原生 1.448em 明显更紧。
#
# variant=bboxcenter（2026-12-14，主人点名「可以」）：只改 head.yMin/yMax，hhea 与 typo 不动。
#   两个子档，区别只在「框高要不要一起照抄原厂」：
#     · bboxcenter：head → −266/1051（框高 1317 保持，框心 398.5 → 392.5）
#       head 框心 = (yMin+yMax)/2，当前 −260/1057 得 398.5，原厂 −271/1056 得 392.5。
#       保持框高不动、只把中心压 6 单位，是最小改动。
#     · bboxstock：head → −271/1056（框高 1327、框心 392.5，完全照抄原厂）
#   hhea 1048·−271、typo 850·−150·200、usWin 1048·271、fsSelection 一律不动；
#   轮廓／cmap／advance 一个点不动。
#   **注意**：head bbox 是「全库最高/最低字形」的声明值，改小会让超出部分在
#   声明上被裁——本次两个子档的 yMax 都低于真实墨顶 1057，只差 1~6 单位，
#   且真实墨顶来自 `￣`(U+FFE3) 这类罕见全角符号，正文汉字顶 883 远在框内。
#   真机若见这些符号被切，说明 Android 确实按 head bbox 裁，这本身是有效读数。

from __future__ import annotations

import argparse

from fontTools.ttLib import TTFont

MOTHER_HHEA = (1160, -288, 0)
MOTHER_TYPO = (880, -120, 0)
MOTHER_WIN = (1160, 288)
USE_TYPO = 0x80
REGULAR_BIT = 0x40

DECOUPLE_HHEA = (880, -120, 0)
DECOUPLE_WIN = (1322, 549)
INK_BOX = (1000, -300, 0)
LINEBOX_BOX = (974, -216, 0)   # 2026-11-27 真机判「过」的那一档
# head bbox 两档：只挪框心 / 照抄原厂。当前 −260/1057，原厂 −271/1056。
BBOX_CENTER = (-266, 1051)     # 框高 1317 不变，框心 392.5
BBOX_STOCK = (-271, 1056)      # 框高 1327、框心 392.5，照抄原厂


def rewrite(src: str, dst: str, variant: str) -> None:
    if variant not in ("decouple", "inkcenter", "linebox", "bboxcenter", "bboxstock"):
        raise SystemExit(f"拒绝：未知 variant {variant}")
    font = TTFont(src)
    hhea, os2 = font["hhea"], font["OS/2"]

    got = (hhea.ascent, hhea.descent, hhea.lineGap)
    if got != MOTHER_HHEA:
        raise SystemExit(f"拒绝：输入 hhea 是 {got}，不是母版原生 {MOTHER_HHEA}（只允许改写母版原生件）")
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

    if variant == "decouple":
        hhea.ascent, hhea.descent, hhea.lineGap = DECOUPLE_HHEA
        os2.sTypoAscender, os2.sTypoDescender, os2.sTypoLineGap = got_typo  # 照抄，不强行对齐
        os2.usWinAscent, os2.usWinDescent = DECOUPLE_WIN
    elif variant == "inkcenter":
        hhea.ascent, hhea.descent, hhea.lineGap = INK_BOX
        os2.sTypoAscender, os2.sTypoDescender, os2.sTypoLineGap = INK_BOX
        # usWin 照母版原生不动：覆盖全库墨迹包络，变体不引入任何裁切
    elif variant in ("bboxcenter", "bboxstock"):
        # 只动 head，另两张表一个字段都不碰
        ymin, ymax = BBOX_CENTER if variant == "bboxcenter" else BBOX_STOCK
        font["head"].yMin, font["head"].yMax = ymin, ymax
        hhea.ascent, hhea.descent, hhea.lineGap = got  # 显式写回原值
        os2.sTypoAscender, os2.sTypoDescender, os2.sTypoLineGap = got_typo
    else:  # linebox
        hhea.ascent, hhea.descent, hhea.lineGap = LINEBOX_BOX
        os2.sTypoAscender, os2.sTypoDescender, os2.sTypoLineGap = LINEBOX_BOX
        # usWin 照母版原生不动
    if variant not in ("linebox", "bboxcenter", "bboxstock"):
        # linebox 刻意不开：两表同值，开不开读法一致；不开才能把「换值」与「开位」
        # 两个变量分开，免得读法分歧混进结论。
        os2.fsSelection = os2.fsSelection | USE_TYPO

    font.save(dst)

    after = {
        "hhea": (hhea.ascent, hhea.descent, hhea.lineGap),
        "typo": (os2.sTypoAscender, os2.sTypoDescender, os2.sTypoLineGap),
        "win": (os2.usWinAscent, os2.usWinDescent),
        "fsSelection": os2.fsSelection,
        "head": (font["head"].yMin, font["head"].yMax),
    }
    print(f"variant={variant}")
    for key in before:
        print(f"{key:12s} {before[key]}  ->  {after[key]}")
    print("实验形态已写入", dst)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("src")
    parser.add_argument("-o", "--output", required=True)
    parser.add_argument("--variant", choices=["decouple", "inkcenter", "linebox", "bboxcenter", "bboxstock"], default="decouple")
    args = parser.parse_args()
    rewrite(args.src, args.output, args.variant)
