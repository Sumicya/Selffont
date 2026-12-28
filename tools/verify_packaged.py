#!/usr/bin/env python3
"""出包验收：读 CI 工作区里的成包与母版，逐项核对后把 Markdown 表打到 stdout。

2026-12-28 自 .github/workflows/build.yml 的内嵌 heredoc 抽出：嵌在 YAML 里
的 Python 不进死码扫描、本地也没法单独复现，抽成 tools/ 脚本后两头都补上。
运行契约不变——工作目录为仓根，环境变量 NAME（产物名，不含 .zip）、
MOTHER_NAME（母版文件名）、DECOUPLE_TEST（true 时按实验行度量源件比对）。
读 build/<NAME>.zip 与 work/<母版>（实验包时 work/decouple/<母版>）；
行度量判据单源在 build.verify_packaged_metrics，本脚本只喂数据、打表。
"""
import hashlib, io, os, sys, traceback, zipfile
from fontTools.ttLib import TTFont

# 失败原因必须能读回来：沙箱拉不到 Actions 原始日志（blob.core.windows.net
# 被挡），但 `::error::` 会进 check-runs 的 annotations，那条走 API 能读。
# 不改脚本结构，只挂一个 excepthook，异常时把最后三行打成 annotation。
def _report(exc_type, exc, tb):
    lines = traceback.format_exception(exc_type, exc, tb)
    tail = "".join(lines[-3:]).replace("\n", " | ")
    print(f"::error::{tail[:900]}", file=sys.stderr)
sys.excepthook = _report


def main() -> None:
    name, mother = os.environ["NAME"], os.environ["MOTHER_NAME"]
    raw = open(f"build/{name}.zip", "rb").read()
    with zipfile.ZipFile(f"build/{name}.zip") as z:
        # 主字体进包时是**改名后的安装副本**（Selffont-…），不沿用母版原名：
        # 设备 /system/fonts 里可能本来就有同名文件，同名会让「哪份在跑」说不清。
        # 所以这里按「包里唯一那份带 Maruko 的字件」取，并断言行件名确实是安装名。
        _hits = [n for n in z.namelist()
                 if n.startswith("system/fonts/") and "Maruko" in n.rsplit("/", 1)[-1]]
        assert len(_hits) == 1, f"包里带 Maruko 的字件应该正好一份，实际 {_hits}"
        assert _hits[0].rsplit("/", 1)[-1].startswith("Selffont-"), \
            f"安装副本没改名：{_hits[0]}（与母版原名相同会让设备上的同名文件互相顶掉）"
        packed = z.read(_hits[0])
        prop = z.read("module.prop").decode()
        fonts = [n for n in z.namelist() if n.startswith("system/fonts/")]

    # ★ 2026-12-12：push 构建照 12-13 口径验包（行度量＝设备原生基线）；仅 dispatch 勾选
    #   decouple_test 时，包内字件应等于解耦形态——待比对源件换成 work/decouple/。
    #   轮廓／cmap 基准仍是 work/ 下的原版母版（解耦只动行度量表，轮廓一字节不变）。
    import build
    _verify_src = os.path.join("work", "decouple", mother) if os.environ.get("DECOUPLE_TEST") == "true" \
        else os.path.join("work", mother)
    # ★ 2026-12-14：`keep_line_metrics` 必须跟出包那一步取同一个值。
    #   漏传时实验包会在「hhea 应等于设备原生 (1048, -271, 0)，实际 (974, -216, 0)」
    #   上炸——产物对、验收错，等于白出一包。run 49252527869 就是这么失败的。
    build.verify_packaged_metrics(
        packed, _verify_src,
        keep_line_metrics=os.environ.get("DECOUPLE_TEST") == "true")

    before = TTFont(os.path.join("work", mother))
    after = TTFont(io.BytesIO(packed))
    cmap = before.getBestCmap()
    gb, ga = before["glyf"], after["glyf"]
    hb, ha = before["hmtx"], after["hmtx"]

    def cjk(cp): return 0x4E00 <= cp <= 0x9FFF or 0x3400 <= cp <= 0x4DBF

    # ★ 2026-11-24：这 5 个字的轮廓**故意**变了（删掉母版溅在字形外的碎块，
    #   见 tools/drop_stray_ring.py）。它们是已知的、逐一核实过的例外，
    #   必须在这里点名，不能把判据整体放松 —— 否则「不许改形状」就形同虚设。
    # ★ 2026-11-27 追加 15 个：drop_stray_ring 新增「分支二」判据（整条轮廓落在
    #   字身框外 + 尺寸 30–80 + 占比 ≤2%）后全库命中。主人指出「谚」左下角那颗；
    #   同判据扫出同类 14 个。其中 12 个删碎块后整体 bbox 不变（dx=dy=0，本断言
    #   不触发），㓰/锂/鶌 三个 yMin 会抬 8/31/5 单位而触发，故 15 个全部点名。
    # ★ 名单用**码位字面量**写，不写汉字字面：扩展 A 生僻字在编辑传输中两次
    #   丢失成空字符串（19 元素、断言在 U+4434 上炸三次）。码位是 ASCII 不会丢。
    STRAY_DROPPED = {chr(c) for c in (
        0x65E5, 0x8BBA, 0x653A, 0x4434, 0x9966,
        0x34F0, 0x3B35, 0x3BA3, 0x497B, 0x58AB,
        0x5DFD, 0x6300, 0x698B, 0x7468, 0x7506,
        0x8B1C, 0x8C1A, 0x94BE, 0x9502, 0x9D8C,
        # ★ 2026-12-05 分支三 8 个：c7c60c2 验收死在 U+34EA 点数 146→137。
        0x34EA, 0x4980, 0x74F4, 0x8BA9, 0x8C26,
        0x949B, 0x949C, 0x949F)}
    # ★ 2026-11-27 真因闭环（check-runs annotations 读到的 AssertionError）：
    #   上一版名单在编辑时漏掉 䐴  㮣  甆 五字（写成空字符串），于是
    #   run 45732170513 / 45733198357 / 45734332009 连续三次死在
    #   「U+4434 的点数从 230 变成 221，且不在已批准的碎块清理名单里」。
    #   空字符串进集合不报错、只让断言在真机字上炸 —— 与 DEVICE_PROVIDED_FONTS
    #   空集合是同一类事故（声明与内容不符）。此后名单改动必须跑下面的本地核对。
    assert len(STRAY_DROPPED) == 28 and "" not in STRAY_DROPPED, "碎块名单漏字或含空串"

    shifted = bad_adv = 0
    for cp, gname in cmap.items():
        if not cjk(cp):
            continue
        b, a = gb[gname], ga[gname]
        if b.numberOfContours <= 0:
            continue
        if chr(cp) in STRAY_DROPPED:
            continue
        dx = round(a.xMin - b.xMin)
        dy = round(a.yMin - b.yMin)
        if dx or dy:
            shifted += 1
        if hb[gname][0] != ha[gname][0]:
            bad_adv += 1
    assert shifted == 0, f"{shifted} 个汉字被平移了（汉字定位已停）"
    assert bad_adv == 0, f"{bad_adv} 个字的 advance 变了"

    cjk_glyphs = [cmap[cp] for cp in cmap if cjk(cp)]
    advs = {ha[g][0] for g in cjk_glyphs}
    assert advs == {1000}, f"汉字 advance 不再全是 1000：{sorted(advs)[:5]}"
    lsb_bad = sum(1 for g in cjk_glyphs
                  if ga[g].numberOfContours > 0 and ha[g][1] != ga[g].xMin)
    assert lsb_bad == 0, f"lsb ≠ xMin 的字 {lsb_bad} 个"

    fields = dict(l.split("=", 1) for l in prop.splitlines() if "=" in l)
    print("\n".join([
        "| 项 | 值 |", "| --- | --- |",
        f"| 包 | `{name}.zip` |",
        f"| 包 sha256 | `{hashlib.sha256(raw).hexdigest()}` |",
        f"| 包大小 | {len(raw):,} B |",
        f"| 版本 | `{fields.get('version')}`（versionCode {fields.get('versionCode')}） |",
        f"| 汉字字件 | `{_hits[0].rsplit('/', 1)[-1]}` {len(packed):,} B（汉字不平移） |",
        f"| 行距 | hhea {after['hhea'].ascent}/{after['hhea'].descent}、typo {after['OS/2'].sTypoAscender}/{after['OS/2'].sTypoDescender}（{'实验测试形态（decouple/inkcenter/linebox/bbox* 之一）' if os.environ.get('DECOUPLE_TEST') == 'true' else '设备原生'}）；usWin {after['OS/2'].usWinAscent}/{after['OS/2'].usWinDescent} |",
        f"| 汉字被平移 | {shifted}（必须 0） |",
        f"| advance / lsb | 全 1000 / lsb==xMin 0 例外 |",
        f"| 包内 /system/fonts 字件 | {len(fonts)} 个 |",
    ]))


if __name__ == "__main__":
    main()
