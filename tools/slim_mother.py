#!/usr/bin/env python3
"""母版轮廓与侧距处理器；不读写 GPOS。

职责只有两项：
1. 删除可证明零长度或共线的冗余轮廓点；不改二次曲线控制点。
2. 收缩拉丁／西里尔的正侧距，并修正对应 advance/lsb；不缩放轮廓，不碰 CJK。

--latin-gap 按 upm 千分比设置侧距上限；--scale 按比例收缩已有正侧距。
U+0020/U+00A0 词隙固定 0.25 em，U+2002 半身，U+2003/U+3000 满身。
字偶距由 tools/fix_latin_kern.py 独占处理，避免两个脚本重复改写 GPOS。

用法：
  python3 tools/slim_mother.py 母版.ttf -o 精修.ttf --scale 0.60
"""
from __future__ import annotations

import argparse
import sys
import unicodedata
from pathlib import Path

from fontTools.ttLib import TTFont
from fontTools.pens.recordingPen import DecomposingRecordingPen
from fontTools.pens.ttGlyphPen import TTGlyphPen

LATIN_MAX = 0x0250          # 拉丁基本区 + 扩展 A/B 开头；CJK 一律不碰
CYR_RANGES = ((0x0400, 0x052F),)  # 西里尔基本区 + 补充；р/у 与 p/y 同形，不能只收拉丁


def is_gap_cp(cp: int) -> bool:
    if 0x20 <= cp < LATIN_MAX:
        return True
    return any(a <= cp <= b for a, b in CYR_RANGES)


# 词隙（U+0020／U+00A0）目标：**固定 0.25 em＝250**，不跟侧距比例走。
#
# 2026-12-10 改，读数：
#   · 上一版让词隙跟 `--scale` 同乘 0.60，母版 280 → **168**（0.168 em）。主人 2026-12-10
#     实机判「过窄空格」。168 也确实低于所有参照：设备自带 Roboto 空格 508/2048
#     ＝**248**（同样 0.25 em 量级）、NotoSansSC 224、母版 280。
#   · 168 是这堆里唯一的窄档，且缩词隙这件事没有理由——`--scale` 压的是**字母侧距**
#     （母版每侧留白中位 56），词隙是排版节奏，不是字形留白。
#   · 取 250：与 Roboto 的 248 只差 2 单位（0.002 em），是 Android 上最不突兀的一档。
WORD_SPACE_EM = 0.25


def space_advance_target(cp: int, old_aw: int, upm: int, scale: float) -> int:
    """空白码目标字宽。表必须收完：未列出的 Zs 不许默默保持。"""
    if cp in (0x20, 0xA0):
        # 不乘 scale：词隙是排版节奏，不是字母侧距（读法见 WORD_SPACE_EM 注释）
        return int(round(upm * WORD_SPACE_EM))
    if cp == 0x2002:
        return upm // 2
    if cp in (0x2003, 0x3000):
        return upm
    raise ValueError(f"未定性的空白码 U+{cp:04X} aw={old_aw}")


def retarget_spaces(font: TTFont, scale: float) -> list[str]:
    """cmap 里每一个 Zs 都定性并写 hmtx。共用字形目标冲突则失败。"""
    upm = font["head"].unitsPerEm
    cmap, hmtx = font.getBestCmap(), font["hmtx"]
    want: dict[str, int] = {}
    source: dict[str, int] = {}
    log: list[str] = []
    for cp, gname in cmap.items():
        if unicodedata.category(chr(cp)) != "Zs":
            continue
        old_aw, _lsb = hmtx[gname]
        tgt = space_advance_target(cp, old_aw, upm, scale)
        if gname in want and want[gname] != tgt:
            raise ValueError(
                f"{gname} 被 U+{source[gname]:04X} 与 U+{cp:04X} 拉成 {want[gname]}/{tgt}")
        want[gname] = tgt
        source[gname] = cp
    for gname, tgt in want.items():
        old_aw, lsb = hmtx[gname]
        if tgt != old_aw:
            hmtx[gname] = (tgt, lsb)
            log.append(f"{gname} U+{source[gname]:04X} {old_aw}→{tgt}")
    return log


def outline_paths(font: TTFont, gname: str):
    """展开成逐轮廓段列表。每段是 ('move', pt) / ('line', pt) / ('q', [ctrl...], end)。"""
    gs = font.getGlyphSet()
    pen = DecomposingRecordingPen(gs)
    gs[gname].draw(pen)
    contours, cur = [], []
    for op, args in pen.value:
        if op == "moveTo":
            if cur:
                contours.append(cur)
            cur = [("move", args[0])]
        elif op == "lineTo":
            cur.append(("line", args[0]))
        elif op == "qCurveTo":
            pts = [p for p in args if p is not None]
            cur.append(("q", pts[:-1], pts[-1]))
        elif op == "curveTo":
            raise SystemExit(f"{gname}: 出现三次曲线，本字体不该有，拒绝处理")
        elif op == "closePath":
            if cur:
                contours.append(cur)
                cur = []
    if cur:
        contours.append(cur)
    return contours


def end_of(seg):
    return seg[1] if seg[0] in ("move", "line") else seg[2]


def drop_redundant(segments):
    n = len(segments)
    if n < 3:
        return segments, 0
    keep = [True] * n
    for i in range(1, n):                      # ① 零长度段
        if end_of(segments[i]) == end_of(segments[i - 1]):
            keep[i] = False
    for i in range(n):                         # ② 共线中间点
        if not keep[i] or segments[i][0] != "line":
            continue
        j, guard = (i + 1) % n, 0
        while not keep[j] and guard < n:
            j, guard = (j + 1) % n, guard + 1
        if j == i or segments[j][0] != "line":
            continue
        p, b, q = end_of(segments[i - 1]), end_of(segments[i]), end_of(segments[j])
        cross = (b[0] - p[0]) * (q[1] - p[1]) - (b[1] - p[1]) * (q[0] - p[0])
        if cross == 0 and min(p[0], q[0]) <= b[0] <= max(p[0], q[0]) \
                and min(p[1], q[1]) <= b[1] <= max(p[1], q[1]):
            keep[i] = False
    out = [s for s, k in zip(segments, keep) if k]
    return out, n - len(out)


def to_glyph(paths, offset_x=0):
    pen = TTGlyphPen(None)
    for segs in paths:
        for seg in segs:
            if seg[0] == "move":
                pen.moveTo((seg[1][0] + offset_x, seg[1][1]))
            elif seg[0] == "line":
                pen.lineTo((seg[1][0] + offset_x, seg[1][1]))
            else:
                pen.qCurveTo(*[(p[0] + offset_x, p[1]) for p in seg[1]], (seg[2][0] + offset_x, seg[2][1]))
        pen.closePath()
    return pen.glyph()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("source", type=Path)
    ap.add_argument("-o", "--output", type=Path, required=True)
    ap.add_argument("--latin-gap", type=int, default=30,
                    help="拉丁每侧留白（upm 千分比，默认 30；0 = 只删点不动间距）")
    ap.add_argument("--scale", type=float, default=0.0,
                    help="按比例收侧距（0.72 = 每侧留白乘 0.72），保留字形之间的相对差异；"
                         "给了这个就不看 --latin-gap")
    ap.add_argument("--no-dedupe", action="store_true")
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 个字形（调试用）")
    args = ap.parse_args()

    font = TTFont(args.source)
    upm = font["head"].unitsPerEm
    cmap, hmtx, glyf = font.getBestCmap(), font["hmtx"], font["glyf"]
    target = args.latin_gap * upm // 1000

    # 只处理拉丁字形。母版有 27,559 个汉字，之前的 todo 把它们全收进来了：去重
    # (`drop_redundant`) 和重画 (`TTGlyphPen`) 对每个字形都生效，于是汉字的轮廓
    # 也被改了——用户明确要求汉字一个点不动。实测签名 vpos=5243b6… → latin=e7d328…。
    # 现在按 cmap 里落在拉丁区的码位建集合，汉字（含 CJK 扩展 A/B）一律不进 todo。
    latin_glyphs = {g for cp, g in cmap.items() if is_gap_cp(cp)}
    order = font.getGlyphOrder()
    todo = [n for n in order if n in latin_glyphs and glyf[n].numberOfContours != 0]
    if args.limit:
        todo = todo[:args.limit]

    pts_before = pts_after = 0
    n_dedup = n_regap = 0
    gaps_before, gaps_after = [], []

    for gname in todo:
        paths = outline_paths(font, gname)
        pts_before += sum(len(c) for c in paths)
        removed_here = 0
        if not args.no_dedupe:
            cleaned, removed = [], 0
            for c in paths:
                cc, r = drop_redundant(c)
                cleaned.append(cc)
                removed += r
            if removed:
                n_dedup += 1
                removed_here = removed
                paths = cleaned
        pts_after += sum(len(c) for c in paths)

        # 拉丁：**只压富余，不补留白**。两侧各设一个上限 target，超过才收到 target；
        #   不足的原样保留；负值（j 的左出、Q 的尾）一律不碰。
        #
        # ★ 2026-11-21 修正。上一版写的是 `new_aw = xmax-xmin+2*target`、`lsb = target`，
        #   即「两侧都强行拉到 target」。后果实测：A 原本左 27 右 21，被撑到 30/30，
        #   advance 653 → 665（+12）；ATA 总宽 1904 → 1913，**越压越宽**。
        #   根因是斜边字母（A V W Y）与圆形（Q）的墨迹本身让出了视觉空白，
        #   留白本来就该小；把全局一个常数当目标，等于把该小的撑大、把该大的压扁。
        #   判据改成「只减不增」：new = min(old, target) if old > 0 else old。
        #   这样任意字形的 advance 恒 <= 原值，可用断言硬保证。
        offset = 0
        new_aw = None
        if gname in latin_glyphs and (target or args.scale):
            xs = [p[0] for c in paths for seg in c for p in
                  ([seg[1]] if seg[0] in ("move", "line") else list(seg[1]) + [seg[2]])]
            if xs:
                xmin, xmax = min(xs), max(xs)
                old_aw, old_lsb = hmtx[gname]
                old_rsb = old_aw - xmax
                gaps_before.append(old_lsb)
                # 只在富余过大时收；负值和本来就窄的保持原样
                if args.scale > 0:
                    # 按比例收：圆体/平体/斜体的光学留白本来就不同，一刀切到同一个数会抹掉这层差异。
                    new_lsb = max(0, int(round(old_lsb * args.scale))) if old_lsb > 0 else old_lsb
                    new_rsb = max(0, int(round(old_rsb * args.scale))) if old_rsb > 0 else old_rsb
                else:
                    new_lsb = min(old_lsb, target) if old_lsb > target else old_lsb
                    new_rsb = min(old_rsb, target) if old_rsb > target else old_rsb
                offset = new_lsb - xmin
                cand = int(round(new_lsb + (xmax - xmin) + new_rsb))
                new_aw = min(cand, old_aw)          # 硬保证：绝不加宽
                gaps_after.append(new_lsb)
                if new_aw != old_aw or offset:
                    n_regap += 1
                else:
                    new_aw = None
        # ★ 只重建「真的改了」的字形。2026-11-21 实测教训：无条件重建会把全字库点数
        #   从 6,844,184 涨到 6,844,485（+301）——TTGlyphPen 重画会补入隐含的 on-curve 点，
        #   而且复合字形被展平成简单字形。删掉的 226 个点还不够补回去的。
        #   判据：删过点，或者需要横向平移（拉丁压间距）。
        if removed_here or offset:
            glyf[gname] = to_glyph(paths, offset)
        if new_aw is not None:
            # lsb 必须等于「新原点下的 xMin」，不是 target
            hmtx[gname] = (new_aw, int(round(xmin + offset)))

    space_log = retarget_spaces(font, args.scale)
    n_regap += len(space_log)
    for row in space_log:
        print(f"空白 {row}")

    print(f"点数 {pts_before} → {pts_after}（删 {pts_before - pts_after}，"
          f"{(pts_before - pts_after) / max(pts_before,1) * 100:.2f}%），涉及 {n_dedup} 个字形")
    if gaps_before:
        import statistics
        print(f"拉丁 {n_regap} 个字形：左侧空 中位 {statistics.median(gaps_before):.0f} → {target}")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    font.save(args.output)
    print(f"写出 {args.output}（{args.output.stat().st_size:,} B）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
