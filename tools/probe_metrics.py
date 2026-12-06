#!/usr/bin/env python3
"""真机/本机字件探针：零依赖，只读。核 454 契约（行高/裁剪沿/空白表/空壳剪映射）。

用法：
  python3 tools/probe_metrics.py [字件.ttf ...]
  不给路径则扫常见模块与 /system/fonts。
整段输出贴回来。用完 rm。
"""
from __future__ import annotations

import glob
import os
import struct
import sys

EXPECT = {
    "hhea": (880, -216),
    "typo": (880, -216),
    "win": (974, 216),
    "head": (880, -216),
    "space": 168,
    "en": 500,
    "em": 1000,
    "ideo": 1000,
}

# 只扫本模块。不许把 /system/fonts 里的 gothic 系统字当成这一包。
SEARCH = [
    "/data/adb/modules/selffont/system/fonts",
]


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
    return cmap


def hmtx_aw(raw: bytes, number_of_hmetrics: int, gid: int) -> int:
    if gid < number_of_hmetrics:
        return u16(raw, gid * 4)
    return u16(raw, (number_of_hmetrics - 1) * 4)


def glyf_ybbox(glyf: bytes, loca: bytes, index_to_loc: int, gid: int, ng: int):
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
    x_min, y_min, x_max, y_max = struct.unpack_from(">hhhh", glyf, off + 2)
    return (x_min, y_min, x_max, y_max)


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
    nhm, ng = u16(hhea, 34), u16(hhea, 32) + 1  # numberOfHMetrics; numGlyphs 在 maxp
    if b"maxp" in t:
        ng = u16(t[b"maxp"], 4)
    typo_asc, typo_desc = i16(os2, 68), i16(os2, 70)
    win_asc, win_desc = u16(os2, 74), u16(os2, 76)
    fs_sel = u16(os2, 62)
    typo_bit = bool(fs_sel & 0x80)
    lines.append(f"  upm={upm} hhea={asc}/{desc} typo={typo_asc}/{typo_desc} "
                 f"win={win_asc}/{win_desc} head={y_max}/{y_min} USE_TYPO={int(typo_bit)}")

    def chk(name, got, exp):
        flag = "OK" if got == exp else "BAD"
        lines.append(f"  [{flag}] {name} 得 {got} 要 {exp}")

    chk("hhea", (asc, desc), EXPECT["hhea"])
    chk("typo", (typo_asc, typo_desc), EXPECT["typo"])
    chk("win", (win_asc, win_desc), EXPECT["win"])
    chk("head", (y_max, y_min), EXPECT["head"])
    chk("USE_TYPO", typo_bit, True)

    cmap = parse_cmap(cmap_raw)
    want_aw = {0x20: ("SPACE", EXPECT["space"]), 0xA0: ("NBSP", EXPECT["space"]),
               0x2002: ("EN", EXPECT["en"]), 0x2003: ("EM", EXPECT["em"]),
               0x3000: ("IDEO", EXPECT["ideo"])}
    for cp, (name, exp) in want_aw.items():
        if cp not in cmap:
            lines.append(f"  [BAD] {name} U+{cp:04X} 无映射")
            continue
        aw = hmtx_aw(hmtx, nhm, cmap[cp])
        chk(f"{name} aw", aw, exp)

    for cp, name in ((0x0457, "yi"), (0x04E8, "barredO"), (0x037A, "ypoge"), (0x0384, "tonos")):
        lines.append(f"  [{'OK' if cp not in cmap else 'BAD'}] {name} U+{cp:04X} "
                     f"{'已剪' if cp not in cmap else '仍占映射 gid='+str(cmap[cp])}")

    loca, glyf = t.get(b"loca"), t.get(b"glyf")
    loc_fmt = i16(head, 50)
    if loca and glyf:
        for cp, name in ((0x786E, "确"), (0x67, "g"), (0x53D6, "取"), (0x6D88, "消")):
            if cp not in cmap:
                lines.append(f"  [BAD] {name} U+{cp:04X} 无映射")
                continue
            box = glyf_ybbox(glyf, loca, loc_fmt, cmap[cp], ng)
            if box is None:
                lines.append(f"  [?] {name} 无 glyf 盒")
                continue
            _x0, ymin, _x1, ymax = box
            clip = "碰沿" if ymax > 974 or ymin < -216 else "墨不碰974/-216"
            tag = "BAD" if name == "g" and ymin < desc else "obs"
            if tag == "BAD":
                clip = f"伸出行高底{desc}会裁"
            lines.append(f"  [{tag}] {name} y=[{ymin},{ymax}] {clip}")
    return lines


def find_fonts(args: list[str]) -> list[str]:
    if args:
        return args
    found = []
    for pat in SEARCH:
        for d in glob.glob(pat):
            if not os.path.isdir(d):
                continue
            for fn in sorted(os.listdir(d)):
                if fn.lower().endswith((".ttf", ".otf")):
                    p = os.path.join(d, fn)
                    if any(k in fn.lower() for k in ("maruko", "selffont", "p-regular", "gothic")):
                        found.append(p)
    # 去重保序
    out, seen = [], set()
    for p in found:
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out


def main() -> int:
    print("PROBE_METRICS 454-contract  uid=%s" % os.getuid())
    fonts = find_fonts(sys.argv[1:])
    if not fonts:
        print("NO_FONT 把字件路径当参数，或 su 后再跑")
        return 2
    bad = 0
    for p in fonts:
        try:
            block = probe_one(p)
        except Exception as e:
            block = [f"FILE {p}", f"  EXC {type(e).__name__}: {e}"]
            bad += 1
        print("\n".join(block))
        if any("[BAD]" in x for x in block):
            bad += 1
    print("END bad_files=%d" % bad)
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
