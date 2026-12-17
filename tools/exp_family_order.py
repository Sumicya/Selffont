#!/usr/bin/env python3
"""实验：只改 font_fallback.xml 里「母版直通族」的位置，其余一个字节不动。

为什么要它（2026-12-13）
========================
真机曾在 ColorOS 16 上出现「把主字体前置进 NotoSansCJK 的 .ttc 族 → 开机卡第一屏」，
撤掉那三处前置就好了。但撤掉同时变了**三个**变量、一个都没分离验证：

  ① 族内顺序　② 族内条目数　③ supportedAxes 与 index/weight 的写法混用

主人原话：「卡开机只能确定是排序（这个我也是猜的）不能确定根因」。
所以这个脚本造的两份包**族集合完全相同**，唯一差异是「母版直通族」在文件里的位置：

  A（原样）  它抢在第一个 CJK 语言区族之前（现行做法）
  B（--to-end）同一份族集合，把它挪到文件最后

判读：刷 A 能开机、刷 B 卡开机 ⇒ 排序就是原因；反过来则排序不是原因。

安全
====
模块自带自动停用守卫（`module/post-fs-data.sh`，阈值 `SELFFONT_MAX_BOOT_FAIL=1`）：
卡住时系统约 81 秒自重启，落在 300 秒窗口内会被记为失败，第 2 次开机就写
`/data/adb/modules/<id>/disable`（KernelSU 官方机制）。恢复：删掉那个文件。

用法
====
  python3 tools/exp_family_order.py <源 zip> <输出 zip>            # 只报告，不改
  python3 tools/exp_family_order.py <源 zip> <输出 zip> --to-end   # 造 B
"""
from __future__ import annotations

import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

CONFIG = "font_fallback.xml"
PREFIX = "Selffont-"   # 安装名字件的前缀（build.PRIMARY_NAME 同源）


def family_fingerprint(root: ET.Element) -> list:
    """族集合指纹：排序后的多重集合。挪位置不许改变它。"""
    return sorted(
        (((f.get("lang") or ""), (f.get("name") or ""), (f.get("variant") or "")),
         tuple(sorted(((n.get("weight") or ""), (n.get("style") or ""),
                       (n.get("supportedAxes") or ""), (n.text or ""))
                      for n in f.findall("font"))))
        for f in root.findall("family"))


def passthrough_family(root: ET.Element) -> tuple[int, ET.Element]:
    """要挪的那个族：**不带 `lang`、单字体、字体是本包字件、且下标最小**的那一个。

    2026-12-13 在真机产物上逐族看过，实际形状是（**和夹具完全不同，记下来**）：

      族 0  `<family name="sans-serif">`   → Roboto-Regular.ttf（度量空壳）
      族 1  `<family>`（原为 supportedAxes=wght,ital 的可变 Roboto）→ **被换成本包字件**
      族 2  `<family name="sans-serif-condensed">` → Roboto
      族 3  `<family name="serif">` → **也被换成本包字件**

    `configure_fonts()` 会把这些「命名族/默认族/匿名族」里原本指向旧主字体的族整族替换，
    位置**原地不动**。所以「前置」的真实含义是：本包字件出现在族 1，
    紧跟 `sans-serif` 之后、远排在 `lang=zh-Hans` 等语言区族（下标 120+）之前。

    原来这条判据钉的是「lang 含 zh + 单字体」，那是夹具的形状；真机产物里
    那种族有 4 个且互相交错，挪其中任何一个都不构成干净对照——2026-12-13 当场发现。
    """
    # 本包字件的判据：安装名以 `Selffont-` 开头（`PRIMARY_NAME` 的前缀）。
    # 不能用「非 Roboto/Droid」——配置里还有几十个 Noto/MFGA/Unicode 补字件也是无名族单字体。
    candidates = [(i, f) for i, f in enumerate(root.findall("family"))
                  if not f.get("lang") and len(f.findall("font")) == 1
                  and (f.find("font").text or "").strip().startswith(PREFIX)]
    if not candidates:
        raise SystemExit("找不到无名族里的本包单字体族")
    own = (candidates[0][1].find("font").text or "").strip()
    return candidates[0][0], candidates[0][1], own


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    to_end = "--to-end" in sys.argv
    if len(args) < 2:
        raise SystemExit(__doc__)
    src, dst = Path(args[0]), Path(args[1])

    with zipfile.ZipFile(src) as archive:
        xml_bytes = archive.read(CONFIG)
        members = [(info.filename, archive.read(info.filename))
                   for info in archive.infolist() if info.filename != CONFIG]

    root = ET.fromstring(xml_bytes)
    original_fp = family_fingerprint(root)
    index, family, own_name = passthrough_family(root)
    total = len(root.findall("family"))

    if to_end:
        root.remove(family)
        root.append(family)
        ET.indent(root)
        xml_bytes = ET.tostring(root, encoding="utf-8", xml_declaration=True)
        after = ET.fromstring(xml_bytes)
        if family_fingerprint(after) != original_fp:
            raise SystemExit("挪位置改变了族集合——实验前提破了，拒绝出包")
        print(f"「{own_name}」所在的无名族 {index} → {total - 1}（共 {total} 族，族集合不变）")
    else:
        print(f"「{own_name}」所在的无名族在下标 {index}（共 {total} 族）；未改动，加 --to-end 才动")

    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as out:
        for name, data in members:
            item = zipfile.ZipInfo(name)
            item.create_system = 3
            item.external_attr = (0o755 if name.endswith(".sh") else 0o644) << 16
            item.compress_type = zipfile.ZIP_DEFLATED
            out.writestr(item, data)
        item = zipfile.ZipInfo(CONFIG)
        item.create_system = 3
        item.external_attr = 0o644 << 16
        item.compress_type = zipfile.ZIP_DEFLATED
        out.writestr(item, xml_bytes)

    with zipfile.ZipFile(dst) as check:
        if check.testzip():
            raise SystemExit("输出 zip 损坏")
        if check.namelist().count(CONFIG) != 1:
            raise SystemExit("输出 zip 里 font_fallback.xml 不止一份")
    print(f"写出 {dst}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
