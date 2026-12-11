#!/usr/bin/env python3
"""真机字件探针：零依赖，只读。不改字、不出包。

把整段输出贴回来。不要靠刷一版再看图标。不要用电脑拉取。

★ Android 14+ 的 `su` 会清掉 PATH，`python3: inaccessible or not found` 就是这么来的：
  Termux 的 python3 不在 root 的 PATH 里。三条命令任选一条，都能跑：

  【甲】用绝对路径调 Termux 的 python3（root 也能跑）
    su -c '/data/data/com.termux/files/usr/bin/python3 /data/local/tmp/probe_metrics.py'

  【乙】先把 PATH 补回去，再跑
    su
    PATH=/data/data/com.termux/files/usr/bin:$PATH
    python3 /data/local/tmp/probe_metrics.py

  【丙】完全不用 python3：同目录的壳脚本，只靠 toybox/busybox 的 od
    su
    sh /data/local/tmp/probe_metrics.sh

  注意：设备上不一定有 probe_metrics.sh（报「No such file or directory」就别再找了）。
  甲/乙的 .py 与丙的 .sh 现在给出同一套读数（行高、汉字墨高、g 余量、词隙、**RULER**），
  一份 .py 就够，不必下两个文件。

  Termux 里 /data/local/tmp 可能读不到（沙盒），那就先 cp 进 Termux 家目录再跑：
    cp /sdcard/Download/probe_metrics.py ~/ ; python3 ~/probe_metrics.py

模块目录已装时无参也会自己找字件和属性。

指定字件：
  su -c '/data/data/com.termux/files/usr/bin/python3 /data/local/tmp/probe_metrics.py /data/adb/modules/selffont/system/fonts/*.ttf'
"""
from __future__ import annotations

import glob
import os
import struct
import sys

GRID_ASC, GRID_DESC = 974, -216        # 现行包声明值，仅作对照打印，不作判据
GRID_H = GRID_ASC - GRID_DESC
BOX_ASC, BOX_DESC = 1322, -549         # usWin 裁剪包络＝head 真墨迹；与行框解耦（2026-12-11，主人点名）

# 「太高」必须有刻度：量设备自带字体的行高做对照。
# 2026-12-11：这一段原本只在 probe_metrics.sh 里，而主人的机器上没有那个文件
# （/data/local/tmp/probe_metrics.sh: No such file or directory）。并进 .py 后，
# 一份文件就能拿到 [实测] 与 RULER 两段；.sh 保留给零 python 的场景。
RULER_FILES = [
    "/system/fonts/Roboto-Regular.ttf",
    "/system/fonts/NotoSansCJK-Regular.ttc",
    "/system/fonts/NotoSansSC-Regular.otf",
    "/system/fonts/NotoSansHans-Regular.otf",
    "/system/fonts/NotoSansCJKsc-Regular.otf",
    "/system/fonts/NotoSansMonoCJKsc-Regular.otf",
    "/system/fonts/SourceHanSans-Regular.ttc",
    "/system/fonts/SourceHanSansSC-Regular.otf",
    "/system/fonts/DroidSansFallback.ttf",
    "/system/fonts/DroidSans-Regular.ttf",
    "/system/fonts/MiSans-Regular.ttf",
    "/system/fonts/MiSansVF.ttf",
    "/system/fonts/OPPOSans-Regular.ttf",
    "/system/fonts/vivo-Regular.ttf",
    "/system/fonts/RobotoCondensed-Regular.ttf",
    "/system/fonts/SamsungSans-Regular.ttf",
    "/system/fonts/SECRobotoLight-Regular.ttf",
    "/system/fonts/HONORSans-Regular.ttf",
    "/system/fonts/HwChinese-Regular.ttf",
    "/product/fonts/Roboto-Regular.ttf",
    "/product/fonts/NotoSansCJK-Regular.ttc",
    "/system_ext/fonts/Roboto-Regular.ttf",
]
# 词隙期望：1/4 em。2026-12-10 之前是随侧距缩到 168，主人实机判「过窄」。
SPACE_EM = 0.25

SEARCH_FONTS = [
    "/data/adb/modules/selffont/system/fonts",
    "/data/adb/modules/selffont-bench/system/fonts",
]
SEARCH_PROP = [
    "/data/adb/modules/selffont/module.prop",
    "/data/adb/modules/selffont/system/etc/module.prop",
    "/data/adb/modules/selffont-bench/module.prop",
]
# 设备彩色 emoji 也扫，不靠调试桥搬出来。
EXTRA_FILES = [
    "/system/fonts/NotoColorEmoji.ttf",
    "/system/fonts/NotoColorEmojiFlags.ttf",
    "/system/fonts/NotoColorEmojiLegacy.ttf",
    "/system/fonts/SamsungColorEmoji.ttf",
]

# mono.html / mono2.html 那 7 个码。
MONO_CPS = (
    (0x1FACB, "1FACB", "Unicode17/18 图里 reserved，预期可以没有"),
    (0x1FACC, "1FACC", "18 monarch butterfly"),
    (0x1FACD, "1FACD", "17 orca"),
    (0x1FADD, "1FADD", "18 pickle"),
    (0x1FAEB, "1FAEB", "18 cracking face"),
    (0x1FAF9, "1FAF9", "18 leftwards thumb"),
    (0x1FAFA, "1FAFA", "18 rightwards thumb"),
)
NEED_COVER = {0x1FACC, 0x1FACD, 0x1FADD, 0x1FAEB, 0x1FAF9, 0x1FAFA}  # 不含 reserved


def u16(b, o):
    return struct.unpack_from(">H", b, o)[0]


def i16(b, o):
    return struct.unpack_from(">h", b, o)[0]


def u32(b, o):
    return struct.unpack_from(">I", b, o)[0]


def tables(data: bytes) -> dict:
    n = u16(data, 4)
    out = {}
    for i in range(n):
        o = 12 + i * 16
        tag = data[o:o + 4]
        off, ln = u32(data, o + 8), u32(data, o + 12)
        out[tag] = data[off:off + ln]
    return out


def sfnt_tables(data: bytes):
    """取第一张字件的表目录；TTC 也按第一面取（尺子够用）。失败返回 None。

    设备上的 NotoSansCJK 是 .ttc，而 tables() 只按裸 sfnt 读（offset=0）。
    这里单独走一条路，不碰主解析路径。
    """
    if data[:4] == b"ttcf":
        try:
            if u32(data, 8) < 1:
                return None
            base = u32(data, 12)
        except struct.error:
            return None
    else:
        base = 0
    try:
        n = u16(data, base + 4)
        out = {}
        for i in range(n):
            o = base + 12 + i * 16
            tag = data[o:o + 4]
            off, ln = u32(data, o + 8), u32(data, o + 12)
            out[tag] = data[off:off + ln]
    except struct.error:
        return None
    return out


def row_metrics(path: str) -> str | None:
    """只报行高的一行摘要：拿系统自带字体当尺子。"""
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        return None
    if data[:4] not in (b"\x00\x01\x00\x00", b"true", b"OTTO", b"ttcf"):
        return None
    t = sfnt_tables(data)
    if not t or b"head" not in t or b"hhea" not in t or b"OS/2" not in t:
        return None
    head, hhea, os2 = t[b"head"], t[b"hhea"], t[b"OS/2"]
    upm = u16(head, 18)
    if upm <= 0:
        return None
    h_asc, h_desc, h_gap = i16(hhea, 4), i16(hhea, 6), i16(hhea, 8)
    t_asc, t_desc, t_gap = i16(os2, 68), i16(os2, 70), i16(os2, 72)
    use_typo = bool(u16(os2, 62) & 0x80)
    asc, desc, gap = (t_asc, t_desc, t_gap) if use_typo else (h_asc, h_desc, h_gap)
    src = "typo" if use_typo else "hhea"
    px = ((asc - desc + gap) * 100 + upm // 2) // upm
    return "%s  %s  %d/%d/%d  -> %dpx@100" % (os.path.basename(path), src, asc, desc, gap, px)


def print_ruler() -> None:
    print("RULER 系统自带字体行高（同一把尺子，比「高不高」）")
    seen = 0
    # PROBE_RULER_FILES 只用于本地自测；真机不设，走下面的系统路径
    files = os.environ.get("PROBE_RULER_FILES", "").split() or RULER_FILES
    for path in files:
        line = row_metrics(path)
        if line:
            print("  " + line)
            seen += 1
    if seen == 0:
        print("  [?] 没找到已知系统字件。下面这些可以手动量：")
        try:
            regs = sorted(f for f in os.listdir("/system/fonts")
                          if "regular" in f.lower())[:12]
            for f in regs:
                print("    " + f)
        except OSError:
            pass


def parse_cmap(raw: bytes) -> dict:
    n = u16(raw, 2)
    recs = []
    for i in range(n):
        plat, enc, off = u16(raw, 4 + i * 8), u16(raw, 6 + i * 8), u32(raw, 8 + i * 8)
        recs.append((plat, enc, off))
    cmap = {}
    for plat, enc, off in recs:
        fmt = u16(raw, off)
        if fmt == 4:
            seg = u16(raw, off + 6) // 2
            end = [u16(raw, off + 14 + 2 * i) for i in range(seg)]
            start = [u16(raw, off + 16 + 2 * seg + 2 * i) for i in range(seg)]
            delta = [i16(raw, off + 16 + 4 * seg + 2 * i) for i in range(seg)]
            ro_base = off + 16 + 6 * seg
            rangeoff = [u16(raw, ro_base + 2 * i) for i in range(seg)]
            for i in range(seg):
                for cp in range(start[i], end[i] + 1):
                    if rangeoff[i] == 0:
                        gid = (cp + delta[i]) & 0xFFFF
                    else:
                        p = ro_base + 2 * i + rangeoff[i] + 2 * (cp - start[i])
                        gid = u16(raw, p)
                        if gid:
                            gid = (gid + delta[i]) & 0xFFFF
                    if gid:
                        cmap[cp] = gid
        elif fmt == 12:
            ng = u32(raw, off + 12)
            for i in range(ng):
                s, e, start_gid = struct.unpack_from(">III", raw, off + 16 + i * 12)
                for cp in range(s, e + 1):
                    cmap[cp] = start_gid + (cp - s)
        elif fmt == 14:
            continue
    return cmap


def parse_name(raw: bytes) -> dict:
    count, stroff = u16(raw, 2), u16(raw, 4)
    out = {}
    for i in range(count):
        rec = 6 + i * 12
        plat, enc, lang, nid, ln, off = struct.unpack_from(">HHHHHH", raw, rec)
        blob = raw[stroff + off:stroff + off + ln]
        if plat == 3 and enc in (1, 10):
            try:
                text = blob.decode("utf-16-be")
            except UnicodeDecodeError:
                continue
        elif plat == 1:
            try:
                text = blob.decode("latin-1")
            except UnicodeDecodeError:
                continue
        else:
            continue
        if nid not in out:
            out[nid] = text
    return out


def hmtx_aw(raw: bytes, number_of_hmetrics: int, gid: int) -> int:
    if gid < number_of_hmetrics:
        return u16(raw, gid * 4)
    return u16(raw, (number_of_hmetrics - 1) * 4)


def glyf_ybbox(glyf: bytes, loca: bytes, index_to_loc: int, gid: int):
    if index_to_loc == 0:
        off = u16(loca, gid * 2) * 2
        nxt = u16(loca, (gid + 1) * 2) * 2
    else:
        off = u32(loca, gid * 4)
        nxt = u32(loca, (gid + 1) * 4)
    if nxt <= off or off + 10 > len(glyf):
        return None
    ncon = i16(glyf, off)
    if ncon == 0:
        return (0, 0, 0, 0)
    return struct.unpack_from(">hhhh", glyf, off + 2)


def probe_prop(path: str) -> list[str]:
    lines = [f"PROP {path}"]
    try:
        text = open(path, "r", encoding="utf-8", errors="replace").read()
    except OSError as e:
        lines.append(f"  读失败 {e}")
        return lines
    desc = ""
    for row in text.splitlines():
        if row.startswith("description="):
            desc = row.split("=", 1)[1]
        if row.startswith(("id=", "name=", "version=", "description=")):
            lines.append(f"  {row}")
    if "Maruko Gothic" in desc or "maruko-gothic" in desc.lower():
        lines.append("  [OK] 执行页写了 Maruko Gothic")
    elif "圆体母版" in desc:
        lines.append("  [BAD] 执行页只写圆体母版，没写 Maruko Gothic")
    elif not desc:
        lines.append("  [BAD] 无 description")
    else:
        lines.append("  [BAD] description 没有 Maruko Gothic：%s" % desc[:80])
    return lines


def is_main_face(fn: str) -> bool:
    n = fn.lower()
    return any(k in n for k in ("maruko", "selffont", "p-regular", "gothic", "rounded"))


def rendered_metrics(t: dict, upm: int, size: int = 100) -> dict:
    """**实测渲染高度**：不依赖任何第三方库，直接按 FreeType 的算法算出来。

    2026-12-10 主人第三次说「太高」，前三次都在猜 hhea 数值。猜错的原因：
    hhea/typo 只是**声明**，界面实际高度是 FreeType 读出来的 ascent+descent，
    两者不一定相等（平台读 typo 还是 hhea 取决于 USE_TYPO_METRICS 与实现）。

    本函数按 FreeType 的口径算，并按 px 缩放到给定字号：

      · 若 fsSelection bit7 (USE_TYPO_METRICS) 置位 → 取 OS/2 的 typo 三值
      · 否则取 hhea 三值（这是 FreeType 的默认路径）
      · 行高 px = round((ascent - descent + lineGap) * size / upm)

    同时给出行内留白：汉字墨的上下界在行框里的位置，用来判断「字在行里偏上还是偏下」。
    """
    out = {}
    if b"hhea" not in t or b"OS/2" not in t or b"head" not in t:
        return out
    hhea, os2, head = t[b"hhea"], t[b"OS/2"], t[b"head"]
    h_asc, h_desc, h_gap = i16(hhea, 4), i16(hhea, 6), i16(hhea, 8)
    t_asc, t_desc, t_gap = i16(os2, 68), i16(os2, 70), i16(os2, 72)
    use_typo = bool(u16(os2, 62) & 0x80)
    asc, desc, gap = (t_asc, t_desc, t_gap) if use_typo else (h_asc, h_desc, h_gap)
    out["source"] = "typo" if use_typo else "hhea"
    out["declared"] = (asc, desc, gap)
    out["line_px"] = round((asc - desc + gap) * size / upm) if upm else 0
    out["ascent_px"] = round(asc * size / upm) if upm else 0
    out["descent_px"] = round(-desc * size / upm) if upm else 0
    # 汉字墨在行框里的位置（用 head 的全局 bbox 近似「最高的字」，取 0x56FD「国」更准）
    if b"loca" in t and b"glyf" in t and b"cmap" in t:
        cmap = parse_cmap(t[b"cmap"])
        loc_fmt = i16(head, 50)
        box = None
        for cp in (0x56FD, 0x6C38, 0x570B):   # 国 / 永 / 國
            if cp in cmap:
                box = glyf_ybbox(t[b"glyf"], t[b"loca"], loc_fmt, cmap[cp])
                if box:
                    out["han_cp"] = cp
                    break
        if box:
            _x0, ymin, _x1, ymax = box
            # 转成「从行顶往下」的像素坐标
            top = round((asc - ymax) * size / upm)
            bottom = round((asc - ymin) * size / upm)
            out["han_top_px"] = top
            out["han_bottom_px"] = bottom
            out["han_ink_px"] = bottom - top
            out["pad_top"] = top
            out["pad_bottom"] = round(out["line_px"] - bottom)
            out["skew"] = out["pad_top"] - out["pad_bottom"]
    # g 的墨底（判断会不会低出行框）
    if b"loca" in t and b"glyf" in t and b"cmap" in t:
        cmap = parse_cmap(t[b"cmap"])
        if ord("g") in cmap:
            box = glyf_ybbox(t[b"glyf"], t[b"loca"], i16(head, 50), cmap[ord("g")])
            if box:
                out["g_ymin"] = box[1]
                out["g_over"] = desc - box[1]   # >0 表示 g 低出行框多少
    return out


def probe_one(path: str) -> list[str]:
    lines = [f"FILE {path}  bytes={os.path.getsize(path)}"]
    data = open(path, "rb").read()
    if data[:4] not in (b"\x00\x01\x00\x00", b"true", b"OTTO"):
        lines.append("  不是 TTF/OTF，跳过")
        return lines
    t = tables(data)
    need = [b"head", b"hhea", b"OS/2", b"hmtx", b"cmap"]
    miss = [x.decode() for x in need if x not in t]
    if miss:
        lines.append(f"  缺表 {miss}")
        return lines
    head, hhea, os2, hmtx, cmap_raw = t[b"head"], t[b"hhea"], t[b"OS/2"], t[b"hmtx"], t[b"cmap"]
    upm = u16(head, 18)
    y_min, y_max = i16(head, 38), i16(head, 42)
    asc, desc = i16(hhea, 4), i16(hhea, 6)
    nhm = u16(hhea, 34)
    typo_asc, typo_desc = i16(os2, 68), i16(os2, 70)
    win_asc, win_desc = u16(os2, 74), u16(os2, 76)
    typo_bit = bool(u16(os2, 62) & 0x80)
    line_h = asc - desc
    names = parse_name(t[b"name"]) if b"name" in t else {}
    fam = names.get(1, "")
    full = names.get(4, "")
    lines.append(f"  name.family={fam!r}  full={full!r}")
    lines.append(
        f"  upm={upm} hhea={asc}/{desc} typo={typo_asc}/{typo_desc} "
        f"win={win_asc}/{win_desc} head={y_max}/{y_min} USE_TYPO={int(typo_bit)}"
    )
    lines.append(f"  声明行高(hhea)={line_h}（格子{GRID_H}={GRID_ASC}/{GRID_DESC}）")
    # ★ 关键是这条：真正渲染出来多高。声明值不等于界面高度。
    rm = rendered_metrics(t, upm)
    if rm:
        src = "OS/2 typo（USE_TYPO_METRICS 已开）" if rm["source"] == "typo" else "hhea（USE_TYPO 未开）"
        lines.append(
            f"  [实测] 按 {src} 算：ascent {rm['ascent_px']} + descent {rm['descent_px']}"
            f" = **行高 {rm['line_px']}px**（100px 字号）"
        )
        if "han_ink_px" in rm:
            verdict = ("居中" if abs(rm["skew"]) <= 3
                       else ("偏下·上行留白多" if rm["skew"] > 0 else "偏上·下行留白多"))
            lines.append(
                f"  [实测] 「{chr(rm['han_cp'])}」墨高 {rm['han_ink_px']}px："
                f"上留白 {rm['pad_top']}px、下留白 {rm['pad_bottom']}px "
                f"→ 偏 {rm['skew']:+d}px **{verdict}**"
            )
        if "g_over" in rm:
            if rm["g_over"] > 0:
                lines.append(
                    f"  [BAD] g 墨底 {rm['g_ymin']} 低出行框底 {rm['declared'][1]} "
                    f"共 {rm['g_over']} 单位 → **会被行框切**")
            else:
                lines.append(
                    f"  [OK] g 墨底 {rm['g_ymin']} 在行框底 {rm['declared'][1]} 内"
                    f"（余 {-rm['g_over']} 单位）")
    if win_asc < BOX_ASC or win_desc < -BOX_DESC:
        lines.append(f"  [BAD] usWin {win_asc}/{win_desc} 小于裁剪沿 {BOX_ASC}/{-BOX_DESC}")
    else:
        lines.append(f"  [OK] usWin {win_asc}/{win_desc} 盖裁剪沿")

    cmap = parse_cmap(cmap_raw)
    loca, glyf = t.get(b"loca"), t.get(b"glyf")
    loc_fmt = i16(head, 50)
    if loca and glyf and 0x67 in cmap:
        box = glyf_ybbox(glyf, loca, loc_fmt, cmap[0x67])
        if box is None:
            lines.append("  [?] g 无 glyf 盒")
        else:
            _x0, ymin, _x1, ymax = box
            letter_gap = desc - ymin
            lines.append(
                f"  [obs] g y=[{ymin},{ymax}]  行底={desc}  裁剪底={-win_desc}  "
                f"字母差={letter_gap}（>0 裁 g）"
            )
            # 2026-12-10 改：g 低过 descent 是**正常**的（母版低 96、设备 Noto 低 130）。
            # 旧判据在这里报 BAD，于是为了让探针变绿，行底被一路推深，真机上汉字上缩。
            if ymin < desc:
                lines.append(
                    f"  [OK] g 墨底 {ymin} 低于行底 {desc}（低 {desc - ymin}）："
                    f"与母版/Noto 同口径，不裁字形，只影响行距"
                )
            else:
                lines.append(f"  [OK] g 墨底 {ymin} >= 行底 {desc}")
    elif 0x67 not in cmap:
        lines.append("  [BAD] g 无映射")

    for cp, name, exp in (
        (0x20, "SPACE", round(upm * SPACE_EM)),
        (0xA0, "NBSP", round(upm * SPACE_EM)),
        (0x2002, "EN", 500),
        (0x2003, "EM", 1000),
        (0x3000, "IDEO", 1000),
    ):
        if cp not in cmap:
            lines.append(f"  [BAD] {name} 无映射")
            continue
        aw = hmtx_aw(hmtx, nhm, cmap[cp])
        flag = "OK" if aw == exp else "BAD"
        lines.append(f"  [{flag}] {name} aw 得 {aw} 要 {exp}")
    return lines


def cmap_hits(path: str) -> tuple[str, dict]:
    data = open(path, "rb").read()
    if data[:4] not in (b"\x00\x01\x00\x00", b"true", b"OTTO"):
        return ("not-font", {})
    t = tables(data)
    if b"cmap" not in t:
        return ("no-cmap", {})
    cmap = parse_cmap(t[b"cmap"])
    hit = {}
    for cp, _tag, _note in MONO_CPS:
        gid = cmap.get(cp, 0)
        hit[cp] = gid
    return ("ok", hit)


def find_fonts(args: list[str]) -> tuple[list[str], list[str]]:
    """返回 (主字体完整度量, 全部要扫 cmap 的字件)。"""
    if args:
        mains, allf = [], []
        for a in args:
            if os.path.isfile(a):
                allf.append(a)
                if is_main_face(os.path.basename(a)):
                    mains.append(a)
        if not mains:
            mains = list(allf)
        return mains, allf
    allf = []
    mains = []
    for pat in SEARCH_FONTS:
        for d in glob.glob(pat):
            if not os.path.isdir(d):
                continue
            for fn in sorted(os.listdir(d)):
                if not fn.lower().endswith((".ttf", ".otf", ".ttc", ".otc")):
                    continue
                p = os.path.join(d, fn)
                allf.append(p)
                if is_main_face(fn):
                    mains.append(p)
    for p in EXTRA_FILES:
        if os.path.isfile(p):
            allf.append(p)
    out, seen = [], set()
    for p in allf:
        if p not in seen:
            seen.add(p)
            out.append(p)
    mout, mseen = [], set()
    for p in mains:
        if p not in mseen:
            mseen.add(p)
            mout.append(p)
    return mout, out


def find_props(explicit: str | None) -> list[str]:
    if explicit:
        return [explicit]
    return [p for p in SEARCH_PROP if os.path.isfile(p)]


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    prop = None
    if "--prop" in argv:
        i = argv.index("--prop")
        prop = argv[i + 1]
        del argv[i:i + 2]
    print("PROBE_METRICS icon/g/prop/mono-cmap  uid=%s" % os.getuid())
    print("格子=%s/%s 行高=%s  裁剪沿=%s/%s" % (GRID_ASC, GRID_DESC, GRID_H, BOX_ASC, BOX_DESC))
    print("两差：格子差=现行行底-(%s)；字母差=行底-g墨底。>0 分别是撑图标 / 裁g" % GRID_DESC)
    print_ruler()
    mains, allf = find_fonts(argv)
    props = find_props(prop)
    if not mains and not allf and not props:
        print("NO_FONT 无参时扫模块字体目录。现在目录空或没装模块。")
        print("有超级用户：su 后再跑本脚本。不要用调试桥拉取。")
        print("没有 python3 先报：command -v python3")
        return 2
    bad = 0
    for p in props:
        block = probe_prop(p)
        print("\n".join(block))
        if any("[BAD]" in x for x in block):
            bad += 1
    for p in mains:
        try:
            block = probe_one(p)
        except Exception as e:
            block = [f"FILE {p}", f"  EXC {type(e).__name__}: {e}"]
            bad += 1
        print("\n".join(block))
        if any("[BAD]" in x for x in block):
            bad += 1

    print("MONO_CMAP 扫 %d 个字件，码=%s" % (
        len(allf), ",".join(tag for _cp, tag, _n in MONO_CPS)))
    owners = {cp: [] for cp, _t, _n in MONO_CPS}
    for p in allf:
        try:
            st, hit = cmap_hits(p)
        except Exception as e:
            print("  EXC %s %s: %s" % (p, type(e).__name__, e))
            continue
        if st != "ok":
            print("  SKIP %s %s" % (p, st))
            continue
        got = [tag for cp, tag, _n in MONO_CPS if hit.get(cp)]
        if got:
            print("  HIT %s  %s" % (os.path.basename(p), " ".join(got)))
        for cp, tag, _n in MONO_CPS:
            if hit.get(cp):
                owners[cp].append(os.path.basename(p))
    print("MONO_UNION")
    for cp, tag, note in MONO_CPS:
        files = owners[cp]
        if files:
            print("  [HAS] U+%04X %s  in %s  (%s)" % (cp, tag, ",".join(files), note))
        elif cp not in NEED_COVER:
            print("  [SKIP] U+%04X %s  无字件有它（%s）" % (cp, tag, note))
        else:
            print("  [MISS] U+%04X %s  无字件有它（%s）" % (cp, tag, note))
            bad += 1
    print("END bad=%d" % bad)
    print("把上面从 PROBE_METRICS 到 END 整段贴回来。")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
