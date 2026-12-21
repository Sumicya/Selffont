"""本地复算 `build.yml` 验收步的现行判据。

判据与「验收（汉字不平移、拉丁侧距、行距照母版原生）」对应：

1. 安装字行度量 == 母版原生（hhea 1160/−288、typo 880/−120、usWin 1160/288；2026-12-11 整份重写撤销行距手术）
2. 汉字不被平移（碎块清理点名码位除外）
3. 汉字 advance 仍是 1000
4. lsb == xMin

汉字定位脚本可以留在仓库，出包不调用。
"""
from __future__ import annotations

import argparse
import io
import sys
from pathlib import Path

from fontTools.ttLib import TTFont

STRAY_DROPPED = {chr(c) for c in (
    0x65E5, 0x8BBA, 0x653A, 0x4434, 0x9966,
    0x34F0, 0x3B35, 0x3BA3, 0x497B, 0x58AB,
    0x5DFD, 0x6300, 0x698B, 0x7468, 0x7506,
    0x8B1C, 0x8C1A, 0x94BE, 0x9502, 0x9D8C,
    0x34EA, 0x4980, 0x74F4, 0x8BA9, 0x8C26,
    0x949B, 0x949C, 0x949F,
)}


def cjk(cp):
    return 0x4E00 <= cp <= 0x9FFF or 0x3400 <= cp <= 0x4DBF


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mother", type=Path, help="原始母版")
    ap.add_argument("version", type=Path, help="出包实际用的那一份")
    args = ap.parse_args()

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from build import MOTHER_HHEA, MOTHER_TYPO, MOTHER_WIN

    before = TTFont(args.mother)
    packed = args.version.read_bytes()
    after = TTFont(io.BytesIO(packed))

    want = (MOTHER_HHEA[0], MOTHER_HHEA[1], 0)
    got = (after["hhea"].ascent, after["hhea"].descent, after["hhea"].lineGap)
    typo = (after["OS/2"].sTypoAscender, after["OS/2"].sTypoDescender, after["OS/2"].sTypoLineGap)
    win = (after["OS/2"].usWinAscent, after["OS/2"].usWinDescent)
    print(f"1. 行距 hhea = {got}，期望 {want}（母版原生）  {'通过' if got == want else '失败'}")
    print(f"   typo = {typo}  usWin = {win}（期望 {MOTHER_TYPO[0]}/{MOTHER_TYPO[1]} 与 {MOTHER_WIN[0]}/{MOTHER_WIN[1]}）")
    ok = got == want and typo[:2] == MOTHER_TYPO
    ok = ok and win == MOTHER_WIN
    ok = ok and after["OS/2"].fsSelection == before["OS/2"].fsSelection

    cmap = before.getBestCmap()
    gb, ga = before["glyf"], after["glyf"]
    hb, ha = before["hmtx"], after["hmtx"]

    shifted = bad_adv = lsb_bad = 0
    for cp, gname in cmap.items():
        if not cjk(cp):
            continue
        b, a = gb[gname], ga[gname]
        if b.numberOfContours <= 0:
            continue
        if chr(cp) in STRAY_DROPPED:
            continue
        dx, dy = round(a.xMin - b.xMin), round(a.yMin - b.yMin)
        if dx or dy:
            shifted += 1
        if hb[gname][0] != ha[gname][0]:
            bad_adv += 1
        if ha[gname][1] != ga[gname].xMin:
            lsb_bad += 1
    print(f"2. 汉字被平移 {shifted}（必须 0）  {'通过' if shifted == 0 else '失败'}")
    print(f"3. advance 变了 {bad_adv}  {'通过' if bad_adv == 0 else '失败'}")
    print(f"4. lsb≠xMin {lsb_bad}  {'通过' if lsb_bad == 0 else '失败'}")
    ok = ok and shifted == 0 and bad_adv == 0 and lsb_bad == 0
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
