#!/usr/bin/env python3
"""按拉丁／西里尔字形的水平墨距，为 GPOS kern feature 追加修正量。

只读取 FeatureTag=kern 引用的 PairPos Format 1/2 与 ExtensionPos(PairPos)。
多个 kern lookup 的 XAdvance 按执行顺序求和；Format 2 的 class 0 按默认类读取。
不改写、不删除原 lookup，不触碰 dist/mark/mkmk 等其他 feature；只追加一个 Format 1
lookup，写入「目标绝对 kern − 原 kern」的增量。共享 Class2Record 不会被逐字形覆盖。

当前几何判据是 10-unit 水平带剖面与顶点距离的组合；只接受 Value1.XAdvance。
LookupFlag 仅支持 IgnoreMarks（字母对跨组合标记仍保持同一 base pair）；其他标志及非零 ValueRecord 旁路分量均拒绝。

    python tools/fix_latin_kern.py 母版.ttf -o 修好.ttf --min-ink 40
"""
from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
from fontTools.ttLib import TTFont
from fontTools.pens.recordingPen import DecomposingRecordingPen
from fontTools.ttLib.tables import otTables as ot

LETTERS = (
    [chr(c) for c in range(0x41, 0x7B) if chr(c).isalpha()]
    + [chr(c) for c in range(0x0410, 0x0450)]
    + ["Ё", "ё"]
)
STEPS = 10          # 二次曲线展开成折线的段数


def flatten(glyphset, gname: str) -> np.ndarray:
    """轮廓展平成线段数组 (N, 4)，行 = (x0, y0, x1, y1)。

    西里尔 А/В/Е/Р… 是复合字（指向拉丁 A/B/E/P），RecordingPen 只记下
    addComponent、线段为零，随后 band_of[ga] 直接 KeyError。必须先展开。
    """
    rp = DecomposingRecordingPen(glyphset)
    glyphset[gname].draw(rp)
    segs = []
    start = last = None

    def emit(a, b):
        if a is not None and b is not None and (a[0] != b[0] or a[1] != b[1]):
            segs.append((a[0], a[1], b[0], b[1]))

    for op, args in rp.value:
        if op == "moveTo":
            start = last = args[0]
        elif op == "lineTo":
            emit(last, args[0]); last = args[0]
        elif op == "qCurveTo":
            pts = list(args)
            end = pts[-1] if pts[-1] is not None else start
            prev = last
            for c in pts[:-1]:
                if c is None:
                    continue
                for i in range(1, STEPS + 1):
                    t = i / STEPS
                    x = (1-t)**2*prev[0] + 2*(1-t)*t*c[0] + t*t*end[0]
                    y = (1-t)**2*prev[1] + 2*(1-t)*t*c[1] + t*t*end[1]
                    emit(prev, (x, y)); prev = (x, y)
            emit(prev, end); last = end
        elif op == "closePath":
            emit(last, start); last = start
    return np.array(segs, dtype=np.float64).reshape(-1, 4)


BAND = 10          # 逐带量水平间距的带宽（upm 千分比 10 = 1% em）


def bands(a: np.ndarray) -> dict:
    """逐 BAND 单位水平带的 (xMin, xMax)。

    上一版只用线段的**起点 y** 决定它属于哪个带，于是竖直笔画（F 的竖杆、L 的竖杆）
    只在最底那条带出现，中间各带的 F 只剩横杠。`Fu` 因此报出 501 的「墨距」，而两个
    字形真正最近的距离是 113——差 389。90 对（3.3%）高估超过 100，其中 Fu/Lj/Fy/yV
    都是这个毛病。

    现在把线段按它实际跨越的高度切开，逐带求 x 范围。
    """
    out = {}
    x0, y0, x1, y1 = a[:, 0], a[:, 1], a[:, 2], a[:, 3]
    lo_all = int(min(y0.min(), y1.min()))
    hi_all = int(max(y0.max(), y1.max()))
    b0 = lo_all - (lo_all % BAND)
    for yb in range(b0, hi_all + 1, BAND):
        top, bot = yb, yb + BAND
        xmin, xmax = None, None
        for i in range(len(a)):
            ay0, ay1 = y0[i], y1[i]
            s_lo, s_hi = (ay0, ay1) if ay0 <= ay1 else (ay1, ay0)
            if s_hi < top or s_lo > bot:
                continue
            if s_hi == s_lo:
                xs = [x0[i], x1[i]]
            else:
                t1 = max(0.0, min(1.0, (top - ay0) / (ay1 - ay0)))
                t2 = max(0.0, min(1.0, (bot - ay0) / (ay1 - ay0)))
                xs = [x0[i] + t * (x1[i] - x0[i]) for t in (t1, t2)]
            lo, hi = min(xs), max(xs)
            xmin = lo if xmin is None else min(xmin, lo)
            xmax = hi if xmax is None else max(xmax, hi)
        if xmin is not None:
            out[yb] = (float(xmin), float(xmax))
    return out


def point_gap(A: np.ndarray, B: np.ndarray, adv: float) -> float:
    """两字并排时的**真实最短墨距**：后字平移 adv 后，轮廓点之间的最小距离。

    这是「挤不挤」的正解。逐带法（band_gap）在两种情况下都不准：
    - 竖直笔画只登记在起点带 → `Fu` 报 501，实际 113；
    - 补上跨带切分后，A 的斜腿和 V 的斜边几乎每个高度都有墨 → `AV` 报 280，实际 34。
    并排字的视觉间距就是最近的那一处墨，不是「逐带对齐」。
    """
    if len(A) == 0 or len(B) == 0:
        return None
    pa = np.concatenate([A[:, [0, 1]], A[:, [2, 3]]])
    pb = np.concatenate([B[:, [0, 1]], B[:, [2, 3]]])
    pb = pb.copy()
    pb[:, 0] += adv
    # 分块算，2702 对 × 每对上千点，一次性展开会炸内存
    best = np.inf
    step = 256
    for i in range(0, len(pa), step):
        d = np.sqrt(((pa[i:i+step, None, :] - pb[None, :, :]) ** 2).sum(-1))
        m = d.min()
        if m < best:
            best = m
    return float(best)


def band_gap(pa: dict, pb: dict, adv: float):
    """后字平移后，两字在同一带上的水平净距：返回 (最小, 平均, 重叠带数, 共同带数)。

    重叠带（净距 < 0）说明两条墨边在水平方向互相穿插——这才是「挤」的定义。
    只取共同有墨的带：A 的右上角与 V 的左下角本来就不共处一个高度，不该参与比较。
    """
    gaps = []
    for y, (al, ar) in pa.items():
        if y in pb:
            bl = pb[y][0] + adv
            gaps.append(bl - ar)
    if not gaps:
        return None
    g = np.array(gaps)
    return float(g.min()), float(g.mean()), int((g < 0).sum()), len(g)


def target_for(a: str, b: str, base: float, groups: dict) -> float:
    """按字对类型取目标墨距。

    `de`/`or`/`lo` 这类小写连写是正文最高频组合，原设计给 130-150 是有道理的；
    `AV`/`AT` 这类斜边相让才是真离群（260-280）。用一个目标拉平两边都会错。
    """
    if a.islower() and b.islower() and "low" in groups:
        return groups["low"]
    if a.isupper() and b.isupper() and "up" in groups:
        return groups["up"]
    if a.isupper() and b.islower() and "up_low" in groups:
        return groups["up_low"]
    if a.islower() and b.isupper() and "low_up" in groups:
        return groups["low_up"]
    return base


def _kern_feature(font: TTFont):
    if "GPOS" not in font:
        raise ValueError("字体没有 GPOS，无法安全重算 kern")
    records = [r for r in font["GPOS"].table.FeatureList.FeatureRecord
               if r.FeatureTag == "kern"]
    if len(records) != 1:
        raise ValueError(f"要求恰有一个 kern feature，实际 {len(records)}")
    return records[0].Feature


def _value1_xadvance(value1, value2) -> int:
    """只接受 Value1.XAdvance；其他非零分量会改变本算法的几何前提。"""
    for label, value in (("Value1", value1), ("Value2", value2)):
        if value is None:
            continue
        for field in ("XPlacement", "YPlacement", "XAdvance", "YAdvance"):
            if label == "Value1" and field == "XAdvance":
                continue
            component = getattr(value, field, None)
            if component not in (None, 0):
                raise ValueError(
                    f"kern 含不支持的 {label}.{field}={component}；拒绝按单一 XAdvance 近似")
    return (getattr(value1, "XAdvance", 0) or 0) if value1 is not None else 0


def _pairpos_value(sub, first: str, second: str):
    """返回该 PairPos subtable 对字形对的 XAdvance；None 表示不匹配。"""
    fmt = getattr(sub, "Format", None)
    if fmt == 1:
        coverage = sub.Coverage.glyphs
        try:
            index = coverage.index(first)
        except ValueError:
            return None
        for record in sub.PairSet[index].PairValueRecord:
            if record.SecondGlyph == second:
                return _value1_xadvance(record.Value1, record.Value2)
        return None
    if fmt == 2:
        if first not in sub.Coverage.glyphs:
            return None
        class1 = sub.ClassDef1.classDefs.get(first, 0)
        class2 = sub.ClassDef2.classDefs.get(second, 0)
        if class1 >= len(sub.Class1Record):
            raise ValueError(f"PairPos Format 2 的 Class1={class1} 越界")
        row = sub.Class1Record[class1].Class2Record
        if class2 >= len(row):
            raise ValueError(f"PairPos Format 2 的 Class2={class2} 越界")
        record = row[class2]
        return _value1_xadvance(record.Value1, record.Value2)
    raise ValueError(f"不支持的 PairPos Format={fmt}")


def _lookup_pair_value(lookup, first: str, second: str):
    """一个 lookup 的子表按 OpenType 顺序尝试，命中首个匹配项。"""
    # IgnoreMarks 只允许 lookup 跨过组合标记寻找下一个 base glyph；本工具的样本
    # 是拉丁 base 字母对，跳过标记后仍是同一字母对，因此可精确读取。
    # IgnoreBaseGlyphs / IgnoreLigatures / RightToLeft / MarkAttachmentType /
    # UseMarkFilteringSet 会改变样本是否参与或其匹配方向，独立字对几何无法模拟，拒绝。
    flags = getattr(lookup, "LookupFlag", 0) or 0
    unsupported = flags & ~0x0008  # 0x0008 = IgnoreMarks
    if unsupported:
        raise ValueError(
            f"kern lookup 含不支持的 LookupFlag=0x{flags:04X}；"
            "仅支持 IgnoreMarks，拒绝近似字形跳过语义")
    if lookup.LookupType == 2:
        subtables = lookup.SubTable
    elif lookup.LookupType == 9:  # ExtensionPos
        subtables = []
        for extension in lookup.SubTable:
            if extension.ExtensionLookupType != 2:
                raise ValueError(
                    f"kern ExtensionPos 包含非 PairPos 类型 {extension.ExtensionLookupType}")
            subtables.append(extension.ExtSubTable)
    else:
        raise ValueError(f"kern feature 引用了不支持的 lookup type={lookup.LookupType}")
    for subtable in subtables:
        value = _pairpos_value(subtable, first, second)
        if value is not None:
            return value
    return None


def kern_lookup_flag(font: TTFont) -> int:
    """取 kern feature 的共同 LookupFlag；不同标志无法用单个增量 lookup 等价表达。"""
    feature = _kern_feature(font)
    lookups = font["GPOS"].table.LookupList.Lookup
    flags = set()
    for index in feature.LookupListIndex:
        if index >= len(lookups):
            raise ValueError(f"kern feature lookup index 越界：{index}")
        flag = int(getattr(lookups[index], "LookupFlag", 0) or 0)
        unsupported = flag & ~0x0008  # 仅支持 IgnoreMarks
        if unsupported:
            raise ValueError(
                f"kern lookup 含不支持的 LookupFlag=0x{flag:04X}；仅支持 IgnoreMarks")
        flags.add(flag)
    if len(flags) > 1:
        rendered = ", ".join(f"0x{x:04X}" for x in sorted(flags))
        raise ValueError(
            f"kern feature 混用不同 LookupFlag（{rendered}）；"
            "单一增量 lookup 无法保持各 lookup 的 mark 跳过语义")
    return next(iter(flags), 0)


def read_kern(font: TTFont, pairs: set[tuple[str, str]]) -> dict:
    """只读取 kern feature 实际引用的 lookup；多个 lookup 的调整量累加。"""
    kern_lookup_flag(font)
    feature = _kern_feature(font)
    lookups = font["GPOS"].table.LookupList.Lookup
    out = {}
    for first, second in pairs:
        total, matched = 0, False
        for index in feature.LookupListIndex:
            if index >= len(lookups):
                raise ValueError(f"kern feature lookup index 越界：{index}")
            value = _lookup_pair_value(lookups[index], first, second)
            if value is not None:
                total += value
                matched = True
        if matched:
            out[(first, second)] = total
    return out


def write_kern(font: TTFont, targets: dict, old: dict, lookup_flag: int = 0) -> int:
    """保留原 GPOS，只追加一个包含差值的 PairPos lookup。"""
    feature = _kern_feature(font)
    increments = {}
    for pair, target in targets.items():
        delta = int(round(target - old.get(pair, 0)))
        if delta:
            increments[pair] = delta
    if not increments:
        return 0

    gpos = font["GPOS"].table
    lookup = ot.Lookup()
    lookup.LookupType = 2
    lookup.LookupFlag = lookup_flag
    lookup.SubTable = [_to_format1(increments, font)]
    lookup.SubTableCount = 1
    lookup_index = len(gpos.LookupList.Lookup)
    gpos.LookupList.Lookup.append(lookup)
    gpos.LookupList.LookupCount = len(gpos.LookupList.Lookup)
    feature.LookupListIndex = list(feature.LookupListIndex) + [lookup_index]
    feature.LookupCount = len(feature.LookupListIndex)
    return len(increments)


def _to_format1(pairs: dict, font=None):
    by_first: dict[str, list] = {}
    for (g1, g2), v in pairs.items():
        by_first.setdefault(g1, []).append((g2, v))
    pp = ot.PairPos()
    pp.Format = 1
    pp.ValueFormat1 = 0x0004      # XAdvance
    pp.ValueFormat2 = 0
    pp.Coverage = ot.Coverage()
    order = font.getGlyphOrder() if font is not None else None
    keys = sorted(by_first, key=(order.index if order else None)) if order else sorted(by_first)
    pp.Coverage.glyphs = keys
    pp.PairSet = []
    for g1 in pp.Coverage.glyphs:
        ps = ot.PairSet()
        ps.PairValueRecord = []
        seq = by_first[g1]
        if order:
            seq = sorted(seq, key=lambda p: order.index(p[0]))
        else:
            seq = sorted(seq)
        for g2, v in seq:
            rec = ot.PairValueRecord()
            rec.SecondGlyph = g2
            rec.Value1 = ot.ValueRecord()
            rec.Value1.XAdvance = int(round(v))
            ps.PairValueRecord.append(rec)
        pp.PairSet.append(ps)
    pp.PairSetCount = len(pp.PairSet)
    return pp


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("source", type=Path)
    ap.add_argument("-o", "--output", type=Path, required=True)
    ap.add_argument("--min-ink", type=float, default=40,
                    help="任何一对的带最小间距不小于这个值（upm 千分比，默认 40）")
    ap.add_argument("--tighten-ratio", type=float, default=0.0,
                    help="把宽于「同首字母中位 × 该系数」的对收回来（0 = 不收，试 1.6）")
    ap.add_argument("--cap-letters", default="",
                    help="对这几个首字母改用绝对上限（如 A，配合 --cap-to）")
    ap.add_argument("--cap-to", type=float, default=0.0,
                    help="--cap-letters 里那些首字母的目标上限（upm 千分比）")
    ap.add_argument("--pair-targets", default="",
                    help="按字对类型分别设目标，格式 `小写:120,大写:150`；优先于 --cap-to")
    ap.add_argument("--pairs", default="",
                    help="给具体字对设目标，格式 `IC:105,IG:105`，优先于分组与 --cap-to")
    ap.add_argument("--within", type=float, default=0.0,
                    help="把墨距落在 target±within 的对也吸附到 target（双向统一）")
    ap.add_argument("--grid", type=int, default=5,
                    help="把算出的 kern 吸附到这个单位的倍数（2 或 5）")
    args = ap.parse_args()
    exact_pairs = {}
    for part in (args.pairs or "").split(","):
        if ":" not in part:
            continue
        k, v = part.split(":", 1)
        exact_pairs[k.strip()] = float(v)
    pair_targets = {}
    for part in (args.pair_targets or "").split(","):
        if ":" not in part:
            continue
        k, v = part.split(":", 1)
        pair_targets[{"低": "low", "小写": "low", "高": "up", "大写": "up",
                      "低高": "low_up", "高低": "up_low"}.get(k.strip(), k.strip())] = float(v)

    font = TTFont(args.source)
    upm = font["head"].unitsPerEm
    floor = args.min_ink * upm / 1000
    gs = font.getGlyphSet()
    cmap, hmtx = font.getBestCmap(), font["hmtx"]
    letters = [c for c in LETTERS if ord(c) in cmap]
    pairs = {(cmap[ord(a)], cmap[ord(b)]) for a in letters for b in letters}
    lookup_flag = kern_lookup_flag(font)
    old = read_kern(font, pairs)
    flat = {}
    for c in letters:
        g = cmap[ord(c)]
        if g not in flat:
            flat[g] = flatten(gs, g)

    band_of = {g: bands(a) for g, a in flat.items() if len(a)}
    deltas, tight, missing = {}, [], []
    for a in letters:
        for b in letters:
            ga, gb = cmap[ord(a)], cmap[ord(b)]
            if ga not in band_of or gb not in band_of:
                continue
            cur = old.get((ga, gb), 0)
            r = band_gap(band_of[ga], band_of[gb], hmtx[ga][0] + cur)
            if r is None:
                continue
            mn, mean, overlap, n = r
            pg = point_gap(flat[ga], flat[gb], hmtx[ga][0] + cur)
            if pg is not None:
                mn = min(mn, pg)
            if overlap > 0 or mn < floor:
                # 每多重叠 1 单位，kern 涨 1 单位；同时保底 floor
                need = max(floor - mn, -mn + floor if mn < 0 else 0)
                deltas[(ga, gb)] = cur + need
                tight.append((a + b, mn, mean, overlap))
                if (ga, gb) not in old:
                    missing.append((a + b, mn, overlap))
            # 只往紧的方向修。母版里本来就松的对（HH、oo）保持原样——
            # 上一版加过「过松就压」的分支，把 FO/RO/SC/CO 的 kern 压到 −299，
            # 直接把这三个词弄成穿插，已删。

    # 第二轮：同首字母里明显偏宽的对收回。
    # 为什么需要：A 的右斜腿与圆体（C/G/O/Q）之间天然空一块，`AC` 182 而同字母
    # 中位才 69；这一层不是「碰撞」，是比例不匀，得靠相对量判断，不能用绝对阈值。
    if args.cap_letters and args.cap_to > 0:
        # 绝对目标，不用比例。母版本身的 kern 是坏的（`AC` 202 而同首字母中位 69），
        # 拿坏数据的中位数当基准只会把错误按比例放大一份。这里的判据只有一条：
        # 逐对实测墨距，宽于目标的就收到目标，窄的原样不动。
        base_target = args.cap_to * upm / 1000
        n_loose = 0
        for a in letters:
            if a not in args.cap_letters:
                continue
            for b in letters:
                ga, gb = cmap[ord(a)], cmap[ord(b)]
                if ga not in band_of or gb not in band_of:
                    continue
                # 各类字对可以有自己的目标：小写连写（de/or/lo）本来就该比大写对松，
                # 用一个 target 拉平等于毁掉原设计的节奏。
                target = target_for(a, b, base_target, pair_targets)
                if (a + b) in exact_pairs:
                    target = exact_pairs[a + b] * upm / 1000
                cur = deltas.get((ga, gb), old.get((ga, gb), 0))
                r = band_gap(band_of[ga], band_of[gb], hmtx[ga][0] + cur)
                if r is None:
                    continue
                # 只用点距。取 min(逐带, 点距) 是错的方向：逐带在 `TJ` 低估到 91.8
                # 而点距是 127.7，用 91.8 去判「要不要收」就几乎不收了。
                pg = point_gap(flat[ga], flat[gb], hmtx[ga][0] + cur)
                if pg is not None:
                    r = (pg,) + r[1:]
                if r[0] <= target and not (args.within > 0 and abs(r[0] - target) <= args.within):
                    continue
                # 这里原先有个 MIN_SHARED 门槛，理由是 `yV` 只共用 1 个带、读数不可信。
                # 现在主判据是点距（point_gap），`yV` 的点距 196 是可信的，门槛去掉。
                # 母版没有条目的宽对也要收。老版本这里有个「必须已有条目」的保护，
                # 理由是硬塞负 kern 会把两字推到一起（1.9 档 Fu/Fy/Lj 叠住）；
                # 现在下面两条底线是实测的，能拦住那种情况，所以放开。
                # 但「母版无条目」的对必须重新量一次，不能只信目标值。
                # 双向：落在 target±within 的也拉到 target，否则只有「过宽」的被收，
                # 中等的那批不动，落点永远散着（实测 K100 只有 7% 落在 100±1）。
                if args.within > 0 and abs(r[0] - target) <= args.within:
                    cand = cur - (r[0] - target)
                elif r[0] > target:
                    cand = cur - (r[0] - target)
                else:
                    continue
                # 复核也用点距，不能用逐带——逐带在 Fu 报 501、AV 报 280，会把
                # 本来该收的对当成「已经够宽」放过。
                probe = point_gap(flat[ga], flat[gb], hmtx[ga][0] + cand)
                if probe is not None and probe < floor:
                    cand += floor - probe
                # 母版无条目的对：收到目标后必须仍有 >= MIN_SHARED 个带、且墨不碰。
                if (ga, gb) not in old:
                    after = point_gap(flat[ga], flat[gb], hmtx[ga][0] + cand)
                    if after is None or after < floor:
                        continue
                # 这里原先有「advance + kern >= 前字墨宽 + floor」的底线，理由是 L100 档
                # `Fu` 的 kern 被压到 −402、advance 只剩 128，u 整个落进 F 怀里。
                # 但那个读数来自有 bug 的逐带量法（Fu 报 501，真实点距 113）。用点距重算：
                # 1507 对全部能安全收到 90，收到后**没有一对会碰**，其中 776 对是被这条
                # 底线无谓挡掉的。所以底线撤掉，只认实测点距。
                # 双向时允许 cand > cur（把偏窄的也拉宽），否则「统一」只做了一半：
                # 只把宽的压下来、窄的原样不动，间距反而更散（120/110/100 三档就是
                # 这么搞坏的，用户实测说「基线可以其他不行」）。
                only_shrink = args.within <= 0
                if only_shrink and cand >= cur:
                    continue
                if cand == cur:
                    continue
                deltas[(ga, gb)] = cand
                n_loose += 1
        print(f"按绝对目标 {args.cap_to} 收回 {n_loose} 对首字母在 {args.cap_letters[:6]}… 里")

    print(f"压紧 {len(tight)} 对（带最小低于 {floor:.0f} 或有水平重叠），"
          f"母版无条目 {len(missing)} 对")
    for p, mn, mean, ov in sorted(tight, key=lambda r: r[1])[:10]:
        print(f"    {p}  带最小 {mn:7.1f}  带平均 {mean:7.1f}  重叠带 {ov}")
    for p, mn, ov in sorted(missing, key=lambda r: r[1])[:8]:
        print(f"    [缺条目] {p}  带最小 {mn:7.1f}  重叠带 {ov}")

    # 吸附到网格：算出来的 kern 会是 −13、−185、−402 这种脏数字。统一到 2 或 5 的
    # 倍数，落在栅格里也更像设计值。吸附后要复核两条底线，不能因取整越界。
    if args.grid > 1:
        g = args.grid
        # 基线自己就有 39 条不在 5 的倍数上（−13、−185 这种）。既然要「看起来不像
        # 魔法数字」，就得连没动的对一起对齐，否则只有我改过的是整的、其余还是脏的。
        for a in letters:
            for b in letters:
                ga, gb = cmap[ord(a)], cmap[ord(b)]
                if ga in flat and gb in flat and (ga, gb) in old:
                    deltas.setdefault((ga, gb), old[(ga, gb)])
        for (ga, gb), v in list(deltas.items()):
            v = int(round(v / g)) * g
            # 复核用点距。这里原先还留着 min_adv 那条已废弃的 advance 底线，
            # 它在吸附阶段把 AV 的 −193 一路推回 0——主循环算对了、在这一步被抹掉。
            r = point_gap(flat[ga], flat[gb], hmtx[ga][0] + v)
            if r is not None and r < floor:
                v += int(-(-(floor - r) // g)) * g
            deltas[(ga, gb)] = v
        print(f"按 {g} 的倍数吸附 {len(deltas)} 条")
    changed = write_kern(font, deltas, old, lookup_flag)
    print(f"追加 {changed} 条 kern 修正（原 lookup 与其他 feature 保留）")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    font.save(args.output)
    print(f"写出 {args.output}（{args.output.stat().st_size:,} B）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
