#!/system/bin/sh
# 卡开机对照实验：只改 font_fallback.xml 里「本包字件所在无名族」的位置。
#
# 2026-12-14 主人反馈：`python3 tools/exp_family_order.py ...` 在 Termux 里报
# can't open file —— 那条路要么得先拿到 .py，要么得等新包。所以做成**自包含的 .sh**：
# 本脚本把 Python 源码内嵌在下面，落盘到临时目录再跑，随模块包一起分发。
#
# 用法（在手机上，需要 python3；Termux 自带）：
#   sh /data/local/tmp/exp-family-order.sh <源zip> <输出zip>            # 只报告
#   sh /data/local/tmp/exp-family-order.sh <源zip> <输出zip> --to-end   # 造 B
#
# 例：
#   sh /data/local/tmp/exp-family-order.sh /sdcard/Download/build-xxx.zip /sdcard/Download/EXP-B.zip --to-end

command -v python3 >/dev/null 2>&1 || { echo "需要 python3（Termux: pkg install python）"; exit 2; }

# 落盘位置按可用性依次退：TMPDIR → /data/local/tmp → 脚本同目录 → 当前目录
_tmp=''
for _d in "${TMPDIR:-}" /data/local/tmp "${0%/*}" .; do
    [ -n "$_d" ] && [ -d "$_d" ] && [ -w "$_d" ] && { _tmp=$_d; break; }
done
[ -n "$_tmp" ] || { echo "找不到可写的临时目录"; exit 2; }
_py="$_tmp/.exp_family_order_$$.py"
cat > "$_py" <<'PYEOF'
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
PYEOF
python3 "$_py" "$@"
_rc=$?
rm -f "$_py"
exit $_rc
