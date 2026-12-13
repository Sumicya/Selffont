#!/usr/bin/env python3
"""母版 → 与 Magisk 安装副本**逐字节同一套手术**的 TTF。

2026-12-13 重写：原来这里自己拼了一条链（侧距缩放 → 字偶距重写 → 去碎块），
和 `build.py --passthrough-mother` 那条**已经分叉**了——
热切换 APK 里的字不含 533 的越界符号缩放、534 的缩放不动点、535 的拉丁自量，
装上去等于把「字往下掉一半」「拉丁超宽」两个已修的 bug 又装回来。

现在**不自己拼链**：直接调 `build.py` 的同一批函数，顺序与打包器一字不差：

  1. fit_overshoot_symbols    撑大 head 墨迹框的符号收进字身（533／534）
  2. zero_combining_advance   组合符 advance 1000 → 0
  3. fit_latin_advance        拉丁／希腊／西里尔按墨迹自量字宽（535）
  4. stamp_stock_metrics      行度量盖成设备原生
  5. prune_blank_mappings     剪掉空壳映射（不然会吞掉回退，屏幕上直接没字）

**不再走侧距缩放与字偶距重写那两步**：它们把拉丁侧距乘 0.60、把字偶距推到墨隙 34，
而 `fit_latin_advance` 是按墨迹自己的右边界定宽——两套口径同时施加，结果是
「先缩到 0.6 倍、再按已缩小的墨迹定宽」，比 Magisk 装的那份窄一大截。
同一个 APK 里的字必须能和 `build-*` 包里的字对上，所以只保留一条链。

汉字轮廓不平移，一个点不动。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mother", type=Path, required=True, help="母版原始 TTF")
    ap.add_argument("--out", type=Path, required=True, help="写出路径")
    args = ap.parse_args()
    mother = args.mother.resolve()
    out = args.out.resolve()
    if not mother.is_file():
        print(f"没有母版：{mother}", file=sys.stderr)
        return 2
    out.parent.mkdir(parents=True, exist_ok=True)

    import build

    data = mother.read_bytes()
    data, fit = build.fit_overshoot_symbols(data)
    data, zeroed = build.zero_combining_advance(data)
    data, narrowed = build.fit_latin_advance(data)
    data = build.stamp_stock_metrics(data)
    data, pruned = build.prune_blank_mappings(data)

    out.write_bytes(data)
    print(f"越界符号缩小 {len(fit['squeezed'])} 个：" +
          " ".join(f"U+{cp:04X}" for cp in fit["squeezed"]))
    print(f"越界符号剔除 {len(fit['dropped'])} 个：" +
          " ".join(f"U+{cp:04X}" for cp in fit["dropped"]))
    print(f"组合符归零 {len(zeroed)} 个：" + " ".join(f"U+{cp:04X}" for cp in zeroed))
    print(f"拉丁自量字宽 {narrowed} 个")
    print(f"剪除空壳映射 {pruned} 个")
    print(f"写出 {out}  {out.stat().st_size} B")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
