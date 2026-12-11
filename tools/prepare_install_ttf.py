#!/usr/bin/env python3
"""母版 → 与 Magisk 安装副本同一处理链的 TTF。

顺序钉死，与 `.github/workflows/build.yml` 一致：

  1. slim_mother --scale 0.60     拉丁／西里尔侧距
  2. fix_latin_kern --min-ink 34  已有 kern 对墨距
  3. drop_stray_ring              点名碎块，汉字不搬家
  4. --stamp 时再走 build.normalize_metrics
     （hhea＝typo＝883/−216，框高 1099；usWin＝1322/−549（2026-12-11 解耦）；head 真墨迹 bbox）

汉字轮廓不平移。Magisk 包由 `build.py --passthrough-mother` 自己盖度量，
所以出包那条 `--stamp` 关掉、把 stray 件交给打包器。热切换 APK 必须 `--stamp`，
否则编进去的仍是母版行框，和系统模块不是同一份字。
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"


def run(cmd: list[str]) -> None:
    print("+", " ".join(cmd), flush=True)
    subprocess.check_call(cmd)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mother", type=Path, required=True, help="母版原始 TTF")
    ap.add_argument("--out", type=Path, required=True, help="写出路径")
    ap.add_argument("--stamp", action="store_true",
                    help="盖 LAYOUT/BOX 度量（热切换必须开；Magisk 打包器自己盖则关）")
    ap.add_argument("--scale", type=float, default=0.60)
    ap.add_argument("--min-ink", type=int, default=34)
    args = ap.parse_args()
    mother = args.mother.resolve()
    out = args.out.resolve()
    if not mother.is_file():
        print(f"没有母版：{mother}", file=sys.stderr)
        return 2
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="selffont-prep-") as tmp:
        tmp_p = Path(tmp)
        latin = tmp_p / "latin.ttf"
        kern = tmp_p / "kern.ttf"
        stray = tmp_p / "stray.ttf"
        run([sys.executable, str(TOOLS / "slim_mother.py"),
             str(mother), "-o", str(latin), "--scale", str(args.scale)])
        run([sys.executable, str(TOOLS / "fix_latin_kern.py"),
             str(latin), "-o", str(kern), "--min-ink", str(args.min_ink)])
        run([sys.executable, str(TOOLS / "drop_stray_ring.py"),
             str(kern), "-o", str(stray)])
        data = stray.read_bytes()
        if args.stamp:
            sys.path.insert(0, str(ROOT))
            from build import normalize_metrics
            data = normalize_metrics(data)
        out.write_bytes(data)
    print(f"写出 {out}  {out.stat().st_size} B  stamp={args.stamp}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
