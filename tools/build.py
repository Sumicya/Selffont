#!/usr/bin/env python3
"""Selffont 打包器：主字体 + 补充字库 → Magisk / KernelSU 模块 zip；python3 tools/build.py --check 跑内建自检。

用法：python3 tools/build.py --check [--only NAME]；正式出包只允许 python3 tools/build.py --query-ci
版本五段 yy.m.d.当日号.总序号，号源是产物内容（去号 sha256；内容不变不出包，内容变化才涨第四段，
第五段总序号＝本次 GitHub Actions 的 GITHUB_RUN_NUMBER）；取不到数就抛，不编数。
打包器负责主字体改名、空白映射清理、指定符号的边界处理与设备行度量盖章；CI 另执行拉丁／西里尔侧距收缩、
GPOS kern 墨距修正及 5 个已核实游离碎块清理。正式包 hhea/typo/usWin 对齐 ColorOS 17 SysSans 设备基线
（hhea 1048/−271、typo 850/−150/200、usWin 1048/271），不是母版原生度量。
CJK 字形不平移，CJK advance 恒 1000；5 个游离碎块清理例外见验收名单。
内建自检（--check）已拆至 tools/build_checks.py：本文件只留打包生产代码，
--check 时经 run_checks 导入自检模块触发 @check 注册。
"""
import argparse
import hashlib
import io
import os
import re
import shutil
import stat
import sys
import traceback
import unicodedata
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from datetime import date, timedelta, timezone
from pathlib import Path, PurePosixPath
from urllib.parse import urlparse

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.recordingPen import RecordingPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont

CHECKS = []


def check(fn=None, *, register=True):
    def decorate(target):
        if register:
            CHECKS.append(target)
        return target
    return decorate(fn) if fn is not None else decorate



ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
if __name__ == "__main__":
    # 以脚本直跑时把自身登记为 build 模块：tools/build_checks.py 用
    # `from build import ...` 取本命名空间，避免「__main__」与「build」双份执行本文件。
    sys.modules.setdefault("build", sys.modules["__main__"])
# skia_paths 只被自检（tools/build_checks.py）使用，生产代码在 ci_version/skia_tools 那边各行其是，
# 故不在本文件 import：死码扫描按文件核对未使用 import，两边各取所需。

# ---------------------------------------------------------------- 默认来源（哈希只是提示）
# 母版取件走与 CI 同一套（build.yml 的 MOTHER_SHA256，ref 钉 97e9dd4），字节一致才算数。
PRIMARY_URL = ("https://github.com/max32002/maruko-gothic/raw/97e9dd4/"
               "CJK%20SC/MarukoGothicCJKsc-Regular.ttf")
# 与 .github/workflows/build.yml 的 MOTHER_SHA256 同源：母版就是主字体，不许两边钉出两个值。
MOTHER_SHA = "e3709389bce13fa75af28cc2370b6175520d97f74dfbf3894ca24838f47241b7"
PRIMARY_SHA256 = MOTHER_SHA
PRIMARY_NAME = "Selffont-MarukoGothicCJKsc.ttf"   # 默认源的安装名
# 退役字体名是产物成员名 denylist，打包收尾必须拒绝同名字件。
RETIRED_FONT = "WenYuan"
RENAME = "Selffont Rounded SC VF"                 # 安装副本内部家族名（与母版本名区分）
# 母版源度量（CI 钉死的 e3709389…，upm 1000）：仅用于来源校验、差异分析与历史对照，不是正式包输出值。
#   hhea 1160/−288｜typo 880/−120｜usWin 1160/288｜head bbox −549/1322（真墨迹）｜USE_TYPO_METRICS=0
# 正式包使用下方 STOCK_* 常量盖章，来源为 ColorOS 17 SysSans 设备实测；不再沿用母版原生行框。
# 2026-12-12 撤销沿革见 CHANGELOG 2026-12-11（八）；禁止恢复 LAYOUT/BOX 行距实验常量。
MOTHER_HHEA = (1160, -288)
MOTHER_TYPO = (880, -120)
MOTHER_WIN = (1160, 288)

# 设备原生基线（ColorOS 17 / OPPO，2026-12-13 实测自 cssobral2013/OxygenOS-ColorOS-System-Fonts）：
#   SysSans-Hans-Regular.ttf（中文正主）hhea 1048/−271、typo 850/−150、usWin 1048/271、fsSelection 0x40
#   SysSans-En-Regular.ttf（拉丁）      hhea 1048/−271、typo 850/−150、usWin 1048/271
#   OPSans-En-Regular.ttf（备用拉丁）   hhea 1048/−271、typo 850/−207、usWin 928/244
# 母版 ascent 1160 比原厂 1048 高 112 单位（0.112 em）：引擎把字画进更高的行框上沿，
# 基线因此整体下移，屏幕上就是「字从原高度往下掉一半」（@16px 约 1.8px，@48px 约 5.4px，
# 视觉上跨整数行距就显成半行）。这是 2026-12-13 真机根因；轮廓一个点没动。
# 判据：安装副本 hhea/typo/usWin 必须等于下面三组值（verify_packaged_metrics 断言）。
STOCK_HHEA = (1048, -271)
STOCK_TYPO = (850, -150, 200)  # 第三项是 sTypoLineGap：原厂 200，不是 0
STOCK_WIN = (1048, 271)

# 原厂墨迹框（head.yMin/yMax）。Skia 的 fTop/fBottom 就是它的反号（SkFontHost_FreeType.cpp:
#   metrics->fTop = -face->bbox.yMax/upem*scale；metrics->fBottom = -face->bbox.yMin/upem*scale），
# 所以 **行高 = (yMax - yMin) / upm**，跟 hhea 无关。原厂 1327 单位 = 1.327 em。
STOCK_BBOX = (-271, 1056)

# 母版被 12 个符号字形撑到 yMin/yMax = -549/1322（行高 1.871 em，比原厂大 54%）。
# 处理分两档，判据是「越界多少」，不是「是什么字」：
#
#  ① SQUEEZE_SYMBOLS —— 越界多但形状完好，**等比缩小**塞回字身（不变形、不删字）。
#     〱〲 是纵向迭字符（长得像拉长的「く」），墨迹 -540..1313，上下各越 269 单位；
#     等比缩到 0.704 即可落进 -271..1056，宽高同比例，形状一分不变。
#     ǗǙǛ 原厂也有（只越 4~7 单位），缩小即可，删掉它们是判断错误。
#
#  ② DROP_SYMBOLS —— 横向已经彻底坏掉，缩放救不回来，只能删：
#     〪〭〫〬 的墨迹在 x=-1002..-817，整格落在基线**左边**（负坐标），是坏数据不是设计，
#     原厂也没有这些码位。ʝ ˍ ￨ 属同类越界，一并处理。
SQUEEZE_SYMBOLS = (0x3031, 0x3032, 0x01D7, 0x01D9, 0x01DB)
DROP_SYMBOLS = (0x302A, 0x302B, 0x302C, 0x302D, 0x029D, 0x02CD, 0xFFE8)
# Maruko 母版 U+58AB（墫）轮廓实测严重残缺：保留字形数据，只移除 cmap 映射，
# 让 Android 按 zh-Hans/zh-Hant 回退到后续系统字体，不把坏轮廓交给应用渲染。
BAD_GLYPH_FALLBACK = frozenset({0x58AB})
# 缩放后必须落进这个带（原厂 bbox 内缩 11 单位，给栅格化留余量）
SQUEEZE_BAND = (-260, 1045)

# 拉丁／希腊／西里尔的 advance 按**字形自己的墨迹**算，不用母版硬塞的全角 1000。
# 母版把 424 个拉丁扩展字设成 1000（ā 占 a 的两倍宽），实测「自量」比「保持现状」
# 更贴近原厂：与原厂值之差中位 56 单位，而现状差 340 单位。
# 口径：advance = 墨迹右边界 + LATIN_SIDE；左边距一律不动（母版已是 74~84 的惯例）。
LATIN_SIDE = 34
LATIN_RANGES = (
    (0x0000, 0x024F),   # 基本拉丁 + 拉丁扩展-A/B
    (0x0370, 0x03FF),   # 希腊
    (0x0400, 0x052F),   # 西里尔 + 西里尔补充
    (0x1E00, 0x1EFF),   # 拉丁扩展附加
    (0x2C60, 0x2C7F),   # 拉丁扩展-C
    (0xA720, 0xA7FF),   # 拉丁扩展-D
)

# 组合符（Unicode 类 Mn/Me）的 advance 必须是 0，否则「か」+「゙」会渲染成「か ゙」——
# 每叠加一个音标就多空出一整格。母版 18 个组合符里 8 个是对的（U+0300 那一族 = 0），
# 这 10 个被误设成 1000（全角）：日语浊点 ゙゚、圈 ⃝⃞、希腊 ͅ、声调 〪〭〫〬 等。
# 只改 advance，轮廓一个点不动；与 SQUEEZE_SYMBOLS / DROP_SYMBOLS 是两件事。
ZERO_WIDTH_COMBINING = (
    0x0339, 0x0345, 0x20DD, 0x20DE,
    0x302A, 0x302B, 0x302C, 0x302D,
    0x3099, 0x309A,
)

BASE_URL = "https://github.com/Numbersf/MakeFontsGreatAgain/releases/download/1717180003/MFGA-SELFUSE-17.0.1.08-31-alpha2.1717180003.zip"
BASE_SHA256 = "620789eab7a6e47b96cfb333bb50f44ee526abe1e2ab2f572e54c30b16a3649b"

# MFGA 17.0.1 删除了不可再分发的 Symbola-13.otf。Google Fonts 的 Noto Music（OFL-1.1）
# 在 U+1D100..U+1D1FF 补回约 200 个原先仅由 Symbola 提供的可见音符字形。使用不可变 Git blob
NOTO_MUSIC_SOURCE = {
    "filename": "NotoMusic-Regular.ttf",
    "url": "https://api.github.com/repos/google/fonts/git/blobs/7f1d616dd5efee190bb631231cf5f35fa8b8ab95",
    "sha256": "aeb2998c380f5807cda77e1d94e4ac596429cb74d4fffb8da279d4f3144c0eae",
    "accept": "application/vnd.github.raw",
    "family": "Noto Music",
    "license_filename": "NotoMusic-OFL.txt",
    "license_url": "https://api.github.com/repos/google/fonts/git/blobs/b6cd8a88e3c1ed12552e242d6428fd6bd8f292b1",
    "license_sha256": "1679cb60544990b4c2445320c6d5298e4bb0c08ff00dbb5a526f3793fdaa1e6f",
    "license_accept": "application/vnd.github.raw",
    "license_marker": "SIL OPEN FONT LICENSE Version 1.1",
    "coverage_range": (0x1D100, 0x1D1FF),
    "minimum_outline_mappings": 200,
}
# 覆盖补齐走上游（MakeFontsGreatAgain）的路子：不自己画字，把公开字库按 Unicode 版本
# 分件投放，由 fonts.xml 补字区按顺序兜底。基底停在 Unicode 14 之前，
NEW_UNICODE_LICENSE = {
    "license_url": "https://api.github.com/repos/Numbersf/MakeFontsGreatAgain/git/blobs/2db76e6951b37fca03fbb33815e2076611b3ffe0",
    "license_filename": "NewUnicode-OFL.txt",
    "license_sha256": "0e54191f2800d4c915f27d693dcbeaff085523c07c5115809c85a743b8b0d459",
    "license_accept": "application/vnd.github.raw",
    "license_marker": "SIL OPEN FONT LICENSE",
}

NEW_UNICODE_18 = {
    "filename": "Unicode18-new.ttf",
    "url": "https://api.github.com/repos/Numbersf/MakeFontsGreatAgain/git/blobs/4314ad3d17e7f4f4e8f242c3ca31521c24c0ec13",
    "sha256": "2d7e87acf5acd2dcff66ae12f6febc904b82f4c2ed3bab1ba7373a93904ccd81",
    "accept": "application/vnd.github.raw",
    "family": "New Unicode Replenish",
    "coverage_range": (0xA7E2, 0x1FAFA),
    "minimum_outline_mappings": 150,
    **NEW_UNICODE_LICENSE,
}
NEW_UNICODE_16 = {
    "filename": "Unicode16-new.ttf",
    "url": "https://api.github.com/repos/Numbersf/MakeFontsGreatAgain/git/blobs/94d3f2e430c6fc4a86aabd3b19499c48c913ac9e",
    "sha256": "c7d2de35aba8b3ac49e03e310f4250f393375b5d75a293e1448757e2519a8398",
    "accept": "application/vnd.github.raw",
    "family": "New Unicode Replenish",
    "coverage_range": (0x10000, 0x1FFFF),
    "minimum_outline_mappings": 1000,
    **NEW_UNICODE_LICENSE,
}
NEW_UNICODE_17 = {
    "filename": "Unicode17-new.ttf",
    "url": "https://api.github.com/repos/Numbersf/MakeFontsGreatAgain/git/blobs/e8779062e40dd911eee2998495164a4caaf29171",
    "sha256": "1b36637b45107d2cf550e36b58572d646b5ec0f35972a36e5f8077dc2dbf3cff",
    "accept": "application/vnd.github.raw",
    "family": "New Unicode Replenish",
    "coverage_range": (0x1095A, 0x1CEF0),
    "minimum_outline_mappings": 25,
    **NEW_UNICODE_LICENSE,
}
# 楔形文字标点（U+12470..U+12474）：MFGA 的补字区用 NotoSansPro.otf 提供。
NOTO_SANS_PRO_SOURCE = {
    "filename": "NotoSansPro.otf",
    "url": "https://api.github.com/repos/Numbersf/MakeFontsGreatAgain/git/blobs/a37c8e3bac787be941f7577127e3e6dbea1e19ef",
    "sha256": "729c16402587bf8f565230d3676d8508340f7e1ad0ecf7848a3fbdbb151b1e62",
    "accept": "application/vnd.github.raw",
    "family": "Noto Sans Pro",
    "coverage_range": (0x12470, 0x12474),
    "minimum_outline_mappings": 5,
    **NEW_UNICODE_LICENSE,
}
# 拉丁扩展与修饰符号的小缺口（U+208F、U+2E60..U+2E63、U+A7DD）：MFGA 补字区用 UnicodiaFunky。
UNICODIA_FUNKY_SOURCE = {
    "filename": "UnicodiaFunky.ttf",
    "url": "https://api.github.com/repos/Mercury13/unicodia/git/blobs/8b63b24c77cd4a0a1531b5c71d00ba2289da69bc",
    "sha256": "6ae19735dee1a7e64616de44a35e27e8329f80dff14171296173057e77bea18c",
    "accept": "application/vnd.github.raw",
    "family": "UnicodiaFunky",
    "coverage_range": (0x208F, 0xA7DD),
    "minimum_outline_mappings": 6,
    **NEW_UNICODE_LICENSE,
}
# 单色轮廓 emoji：文本风格，兼容面最广，先落它。
NOTO_EMOJI_SOURCE = {
    "filename": "NotoEmoji.ttf",
    "url": "https://api.github.com/repos/google/fonts/git/blobs/c2c26ab612a88a8610ff9cfbb89299bf2aea6c7a",
    "sha256": "de6c18832938afc99caf132b39d6a30a19bac7f2e812e28db2535b4608d27551",
    "accept": "application/vnd.github.raw",
    "family": "Noto Emoji",
    "license_filename": "NotoEmoji-OFL.txt",
    "license_url": "https://api.github.com/repos/google/fonts/git/blobs/d09d3d0e09169f6747754e6b25faf5ba5ef6402d",
    "license_sha256": "500bb1ccf43df7bbb522112f9133a52b16e1c35e809632f5d8609b179152de5b",
    "license_accept": "application/vnd.github.raw",
    "license_marker": "SIL OPEN FONT LICENSE Version 1.1",
    "coverage_range": (0x1FA90, 0x1FAF8),
    "minimum_outline_mappings": 80,
}
# 彩色 emoji（COLRv1）：补单色版没有的 U+1FA8E 起那批；老系统不支持 COLRv1 时自动落上一支。
NOTO_COLR_EMOJI_SOURCE = {
    "filename": "Noto-COLRv1.ttf",
    "url": "https://api.github.com/repos/googlefonts/noto-emoji/git/blobs/d1c82373d26e6949d81bbaefa4323f1e19f77262",
    "sha256": "b8e25ea68db82f9e4d0aee921f4420be2be39887bd5c893a2ad98710531f9d0c",
    "accept": "application/vnd.github.raw",
    "family": "Noto Color Emoji",
    "license_filename": "NotoColorEmoji-OFL.txt",
    "license_url": "https://api.github.com/repos/google/fonts/git/blobs/d09d3d0e09169f6747754e6b25faf5ba5ef6402d",
    "license_sha256": "500bb1ccf43df7bbb522112f9133a52b16e1c35e809632f5d8609b179152de5b",
    "license_accept": "application/vnd.github.raw",
    "license_marker": "SIL OPEN FONT LICENSE Version 1.1",
    "coverage_range": (0x1FA8E, 0x1FAF8),
    "minimum_outline_mappings": 10,
}
SUPPLEMENTAL_FONT_SOURCES = (NOTO_MUSIC_SOURCE, NEW_UNICODE_18, NEW_UNICODE_17,
                             NEW_UNICODE_16, NOTO_SANS_PRO_SOURCE, UNICODIA_FUNKY_SOURCE,
                             NOTO_EMOJI_SOURCE, NOTO_COLR_EMOJI_SOURCE)


# CJK 统一表意（Unicode 15.1）各区码位总数：基本区 + 扩展 A–H。
# 「全字符支持」这句招牌要能被核对，就得先把分母写死，不许每次口头估。
HAN_RANGES = (
    (0x3400, 0x4DBF),    # 扩展 A   6,592
    (0x4E00, 0x9FFF),    # 基本区  20,992
    (0xF900, 0xFAFF),    # 兼容表意（不计入总数，只算覆盖）
    (0x20000, 0x2A6DF),  # 扩展 B  42,720
    (0x2A700, 0x2B739),  # 扩展 C   4,154
    (0x2B740, 0x2B81D),  # 扩展 D     222
    (0x2B820, 0x2CEA1),  # 扩展 E   5,762
    (0x2CEB0, 0x2EBE0),  # 扩展 F   7,473
    (0x30000, 0x3134A),  # 扩展 G   4,939
    (0x31350, 0x323AF),  # 扩展 H   4,192
)
HAN_TOTAL = 97046       # 上面除「兼容表意」之外各区之和


def in_han_ranges(codepoint: int) -> bool:
    return any(low <= codepoint <= high for low, high in HAN_RANGES)


# ---------------------------------------------------------------- 配置数据
CARRIER = "Roboto-Regular.ttf"  # 输入 fonts.xml 的默认家族必须保留的度量空壳
PRIMARY_FAMILIES = {"sans-serif", "sans-serif-condensed", "serif"}
METRIC_FAMILIES = {"sans-serif", "sans-serif-condensed"}
# 主字体接管的命名家族只剩 serif：它本来放旧数字主字件（100.ttf…900.ttf），那些字件不打包，不换就
# 是一族指不到东西的引用。sans-serif / sans-serif-condensed 走 METRIC_FAMILIES 留度量空壳。
OLD_PRIMARY = {f"{weight}.ttf" for weight in range(100, 1000, 100)}  # 输入配置里的旧数字主字体
# 母版直通件进包时挂的语言区：母版是汉字字体，只认汉字场景（简/繁），
# 不认 ja / ko —— 假名、谚文不归它，日文里的汉字也该跟系统走主字体的字形。
PASSTHROUGH_LANG = "zh-Hans,zh-Hant"
# 母版来自 Maruko Gothic，改名发布不改许可义务：直通件进包就得带这份 OFL。
CJK_LICENSE = ROOT / "LICENSES" / "MarukoGothic-OFL.txt"
CJK_LICENSE_NAME = "MarukoGothic-OFL.txt"
CJK_AXES = "wght"                      # 直通母版是可变字体时写进 supportedAxes 的轴
CJK_LANGS = {"zh", "ja", "ko"}  # 语言区里主字体要接管的 BCP-47 主语言子标签
# 主人 2026-10-06 明确：不喜欢 MiSans。配置里连引用一起清掉，中文缺字不再落到它上面；
# 那些字继续往默认区的补充字库（天珩 / Unicode 新平面等）落，覆盖不靠厂商字体。
UNWANTED_FONTS = re.compile(r"misans", re.I)
# 火狐名单里谁排最前，按这个泛型在系统里本来是什么字体（fonts.xml 的命名家族）定：
# monospace=DroidSansMono.ttf / cursive=DancingScript-Regular.ttf / casual=ComingSoon.ttf
WEIGHTS = range(100, 1000, 100)
BLANK_CATEGORIES = {"Cc", "Cf", "Zs", "Zl", "Zp", "Mn"}  # 合法空白：空格/控制/非间距组合符
# 韩文填空符：U+115F 初声填空／U+1160 中声填空。这两码位的正确字形就是空白
# （占 jamo 槽位用），但 Unicode 类别是 Lo、不在 BLANK_CATEGORIES 里，于是
FILLER_CODEPOINTS = {0x115F, 0x1160, 0xFFA0}  # 2026-11-27 加半宽韩文填空（434 部分空白候选）
CLOCK = timezone(timedelta(hours=8))  # 版本号里的日期按 UTC+8（否则 CI 在 UTC 下会差一天）
FONT_SUFFIXES = (".ttf", ".otf", ".ttc")
PROJECT = "selffont"  # 产物名与 artifact 名的项目段：<项目名>-<版本>；自版模块就叫这个前缀
# 规范 2026-10-31 定的版本串：yy.m.d 两位年、月/日/序号一律不补零、序号 ≥1。
DATE_RE = r"\d{2}\.(1[0-2]|[1-9])\.(3[01]|[12][0-9]|[1-9])"
VERSION_RE = re.compile(rf"^{DATE_RE}\.([1-9]\d*)\.([1-9]\d*)$")       # 五段：日期.当日序号.总序号

def warn(message: str) -> None:
    print(f"WARNING: {message}", file=sys.stderr)


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


# ---------------------------------------------------------------- 来源（自由）

def fetch(url: str, destination: Path, expected: str | None = None,
          accept: str | None = None, strict: bool = False) -> Path:
    """下载到 destination（已存在就复用）；默认哈希漂移告警，固定许可资源可要求严格匹配。"""
    if destination.exists():
        print(f"[缓存] {destination}")
    else:
        destination.parent.mkdir(parents=True, exist_ok=True)
        print(f"[下载] {url}")
        headers = {"User-Agent": "Selffont-builder"}
        # CI 自检也会读取固定版本的 GitHub blob；使用只读 workflow token，避免匿名 API
        # 限额被并发构建耗尽。只向 api.github.com 发送凭据，绝不向任意来源转发。
        token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
        if token and urlparse(url).hostname == "api.github.com":
            headers["Authorization"] = f"Bearer {token}"
        if accept:
            headers["Accept"] = accept
        request = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(request, timeout=300) as response, destination.open("wb") as out:
            shutil.copyfileobj(response, out, 1 << 20)
    actual = digest(destination)
    if expected and actual != expected:
        message = f"来源 sha256 不匹配：期望 {expected}，实际 {actual}。"
        if strict:
            raise ValueError(message)
        warn(f"默认源内容已变：期望 sha256 {expected[:12]}…，实际 {actual[:12]}…。继续构建。")
    return destination


def source(spec: str | None, default_url: str, default_sha: str, destination: Path) -> Path:
    """来源自由：None 用默认 URL（带哈希提示），本地路径原样，URL 下载到缓存。"""
    if spec is None:
        return fetch(default_url, destination, default_sha)
    if spec.startswith(("http://", "https://")):
        return fetch(spec, destination)
    return Path(spec)


def basename(spec: str) -> str:
    return PurePosixPath(urlparse(spec).path).name


# ---------------------------------------------------------------- 现场读取字体

def font_axes(font: TTFont) -> dict:
    return {axis.axisTag: (axis.minValue, axis.defaultValue, axis.maxValue)
            for axis in font["fvar"].axes} if "fvar" in font else {}


def font_face(data: bytes) -> dict:
    """家族名与可变轴——全部现场读取，读到什么用什么。"""
    with TTFont(io.BytesIO(data), lazy=True) as font:
        return {"family": font["name"].getDebugName(1) or "", "axes": font_axes(font)}


def pinned_artifact(spec: str, destination: Path, expected: str, accept: str | None = None) -> Path:
    """读取固定哈希的外部资源；支持不可变 URL，也支持测试用的本地文件。"""
    if spec.startswith(("http://", "https://")):
        return fetch(spec, destination, expected, accept=accept, strict=True)
    path = Path(spec)
    if not path.is_file():
        raise FileNotFoundError(f"补充字体来源不存在：{path}")
    actual = digest(path)
    if actual != expected:
        raise ValueError(f"补充字体来源 sha256 不匹配：{path} 期望 {expected}，实际 {actual}。")
    return path


def load_supplemental_fonts(sources: tuple[dict, ...], cache: Path) -> list[dict]:
    """下载并验证许可明确的补充字体；只读源文件，不把二进制写进仓库。"""
    loaded, filenames = [], set()
    for spec in sources:
        filename = spec["filename"]
        license_filename = spec["license_filename"]
        if PurePosixPath(filename).name != filename or PurePosixPath(filename).suffix.lower() not in FONT_SUFFIXES:
            raise ValueError(f"补充字体文件名不安全：{filename!r}")
        if PurePosixPath(license_filename).name != license_filename:
            raise ValueError(f"补充字体许可证文件名不安全：{license_filename!r}")
        if filename in filenames:
            raise ValueError(f"补充字体文件名重复：{filename}")
        filenames.add(filename)

        font_path = pinned_artifact(spec["url"], cache / filename, spec["sha256"], spec.get("accept"))
        data = font_path.read_bytes()
        try:
            with TTFont(io.BytesIO(data), lazy=True) as font:
                family = font["name"].getDebugName(1) or ""
                cmap = font.getBestCmap() or {}
                glyphs = font.getGlyphSet()
                start, end = spec["coverage_range"]
                # 彩色字体（COLR/COLRv1/CBDT/sbix）的基字形通常没有轮廓，墨在图层或位图里，
                # 用 BoundsPen 数会把整支判成空。这类字件按「cmap 里有这个码位」计数。
                color = any(tag in font for tag in ("COLR", "CBDT", "sbix"))
                visible = set()
                for codepoint, glyph_name in cmap.items():
                    if not start <= codepoint <= end:
                        continue
                    if color:
                        visible.add(codepoint)
                        continue
                    pen = BoundsPen(glyphs)
                    glyphs[glyph_name].draw(pen)
                    if pen.bounds is not None:
                        visible.add(codepoint)
        except Exception as error:
            raise ValueError(f"补充字体无法解析：{filename}: {error}") from error
        if family != spec["family"]:
            raise ValueError(f"补充字体家族名漂移：{filename} 期望 {spec['family']!r}，实际 {family!r}")
        minimum = spec["minimum_outline_mappings"]
        if len(visible) < minimum:
            raise ValueError(f"补充字体覆盖不足：{filename} 在 U+{start:04X}..U+{end:04X} "
                             f"只有 {len(visible)} 个非空轮廓，至少需要 {minimum} 个")

        license_path = pinned_artifact(spec["license_url"], cache / license_filename,
                                       spec["license_sha256"], spec.get("license_accept"))
        license_data = license_path.read_bytes()
        marker = spec["license_marker"].encode("utf-8")
        if marker not in license_data:
            raise ValueError(f"补充字体许可证不符合预期：{license_filename} 缺少 {spec['license_marker']!r}")
        loaded.append({"filename": filename, "data": data, "sha256": spec["sha256"], "family": family,
                       "license_filename": license_filename, "license_data": license_data,
                       "outline_mappings": len(visible)})
    return loaded


def layout_metrics(font: TTFont) -> dict:
    head, hhea, os2 = font["head"], font["hhea"], font["OS/2"]
    return {"unitsPerEm": head.unitsPerEm,
            "hhea": [hhea.ascent, hhea.descent, hhea.lineGap],
            "typo": [os2.sTypoAscender, os2.sTypoDescender, os2.sTypoLineGap],
            "win": [os2.usWinAscent, os2.usWinDescent],
            "useTypoMetrics": bool(os2.fsSelection & 0x80)}


def carrier_metrics(data: bytes) -> dict | None:
    """度量空壳：必须没有可见字形，否则它会把主字体的渲染抢走。"""
    try:
        with TTFont(io.BytesIO(data), lazy=True) as font:
            cmap = font.getBestCmap() or {}
            if any(glyph != ".notdef" and unicodedata.category(chr(codepoint)) not in BLANK_CATEGORIES
                   for codepoint, glyph in cmap.items()):
                return None
            return layout_metrics(font)
    except Exception:  # 不是字体、或结构损坏：按“没有空壳”处理，由调用方降级
        return None


def _simple_font(order, cmap, glyphs, ascent, descent, names, hmtx=None,
                 win_ascent=None, win_descent=None, typo=None):
    """FontBuilder 起一个只有骨架的字件。两张夹具只差字形、行高与名字表。

    `typo` 给 (sTypoAscender, |sTypoDescender|)；不给就按 hhea 同档写。
    """
    b = FontBuilder(1000, isTTF=True)
    b.setupGlyphOrder(order)
    b.setupCharacterMap(cmap)
    b.setupGlyf(glyphs)
    b.setupHorizontalMetrics(hmtx or dict.fromkeys(order, (500, 0)))
    b.setupHorizontalHeader(ascent=ascent, descent=-descent)
    b.setupNameTable(names)
    if typo is None:
        typo = (ascent, descent)
    b.setupOS2(sTypoAscender=typo[0], sTypoDescender=-typo[1],
               usWinAscent=ascent if win_ascent is None else win_ascent,
               usWinDescent=descent if win_descent is None else win_descent,
               usWeightClass=400)
    b.setupPost()
    out = io.BytesIO()
    b.save(out)
    return out.getvalue()


def make_carrier(visible=False, space_width=200):
    """度量空壳：只有 .notdef/space（可选 A），无可见字形。

    sans-serif 用这张表排行。空壳行度量钉设备原生（hhea 1048/−271、typo 850/−150、usWin 1048/271），
    与当前安装目标同一刻度；不填轮廓，只把行度量钉成同一套。
    """
    order = [".notdef", "space"] + (["A"] if visible else [])
    hmtx = {**dict.fromkeys(order, (500, 0)), "space": (int(space_width), 0)}
    return _simple_font(
        order, {32: "space", **({65: "A"} if visible else {})},
        {name: TTGlyphPen(None).glyph() for name in order}, STOCK_HHEA[0], -STOCK_HHEA[1],
        {"familyName": "Carrier", "styleName": "Regular", "uniqueFontIdentifier": "Carrier",
         "fullName": "Carrier", "psName": "Carrier"},
        hmtx=hmtx, win_ascent=STOCK_WIN[0], win_descent=STOCK_WIN[1],
        typo=(STOCK_TYPO[0], -STOCK_TYPO[1]))


def base_zip(path, fonts, licenses=True):
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in fonts.items():
            archive.writestr("system/fonts/" + name, data)
        if licenses:
            archive.writestr("LICENSES.md", "base attribution\n")


def legacy_rows(faces: list[tuple[str, list[dict]]]) -> bytes:
    """Skia 那份配置要插入的字件行（`<font ...>`，缩进四格，一行一条）。

    Android 框架读 `font_fallback.xml`，Flutter / WebView / 部分厂商小组件走 Skia，
    而 Skia 把配置路径写死成 `/system/etc/fonts.xml`（`google/skia`
    `src/ports/SkFontMgr_android_parser.cpp`：`LMP_SYSTEM_FONTS_FILE` 在第 51 行）。

    **只出一条 400**：Skia 的 `matchStyleCSS3` 打分，主字体只有 400 一档时，
    w100–w900 的全部请求都会选中它（逐字复算见 `tools/skia_paths.py` 与
    `runtime_scripts` 的断言）。旧版按 18 档阶梯逐档出一条，命中率一模一样，
    多出来的 17 行只是让设备那份配置变长。

    **不能整份替换**：设备那份里有 OPPO Sans 等 OEM 字件，整份盖掉等于把它们删掉。
    所以只出「要插的行」，由 `skia.sh` 插进**设备自己那份**文件的族首。
    """
    return "".join(f'    <font weight="400" style="normal">{name}</font>\n' for name, _ in faces).encode("utf-8")


def weight_ladder(axes: dict) -> list[dict]:
    """字重阶梯：走 wght/ital 轴（越界只出范围内的档，不拒绝）。

    没有 wght 轴＝静态字体，只有 400 一档、没有可声明的轴：返回单档空轴阶梯，配置写
    `<font weight="400" style="normal">`。这是 2026-11-16 主人令「主字体交给母版」之后才允许的
    ——母版就是静态字体，不给这条路，默认源根本写不进配置。
    可变字体仍按轴展开；有轴但既不是 wght 也不是 wght,ital 的，primary_node 仍会拒绝
    （AOSP 校验器只认这两种枚举）。
    """
    if "wght" not in axes:
        return [{"weight": 400, "italic": False, "axes": []}]
    low, _, high = axes["wght"]
    weights = [weight for weight in WEIGHTS if low <= weight <= high] or [min(max(400, low), high)]
    ital = axes.get("ital")
    styles = [False, True] if ital and ital[0] <= 1 <= ital[2] else [False]
    return [{"weight": weight, "italic": italic,
             "axes": ([("wght", weight)] if "wght" in axes else []) + ([("ital", 1)] if italic else [])}
            for italic in styles for weight in weights]


def save_plain(font: TTFont) -> bytes:
    """不改任何度量直接存（recalcBBoxes／recalcTimestamp 关）。"""
    font.recalcBBoxes = False
    font.recalcTimestamp = False
    out = io.BytesIO()
    font.save(out)
    return out.getvalue()


def glyph_signature(data: bytes) -> dict:
    """打包不得改动的全部内容：轮廓、cmap 归属、家族名、可变轴。"""
    with TTFont(io.BytesIO(data), recalcBBoxes=False, recalcTimestamp=False) as font:
        if "glyf" in font:
            glyf = font["glyf"]
            outlines = {name: glyf[name].compile(glyf) for name in font.getGlyphOrder()}
        else:  # CFF：画笔重放（只比默认实例轮廓）
            glyphs = font.getGlyphSet()
            outlines = {}
            for name in font.getGlyphOrder():
                pen = RecordingPen()
                glyphs[name].draw(pen)
                outlines[name] = repr(pen.value).encode()
        return {"outlines": outlines, "cmap": font.getBestCmap(),
                "family": font["name"].getDebugName(1), "axes": font_axes(font)}


def verify_packaged_metrics(packed: bytes, src_path, keep_line_metrics: bool = False) -> None:
    """验收算式单源：安装副本的行度量必须**与打包时的盖章策略一致**。

    两条口径，由 `keep_line_metrics` 切换——它必须和 `stamp_stock_metrics` 的同名参数
    取同一个值，否则验收会在正确的产物上炸：

    ① `keep_line_metrics=False`（默认、所有正式包）：hhea/typo/usWin **全部**等于设备原生
       基线（1048/−271、850/−150/200、1048/271）。2026-12-13 真机根因：母版 hhea
       1160/−288 比 ColorOS 原厂 SysSans-Hans 的 1048/−271 高 112 单位，引擎按更高的
       行框上沿摆基线 → 基线整体下移。

    ② `keep_line_metrics=True`（仅 decouple/inkcenter/linebox/bbox* 实验包）：
       **hhea 与 sTypo* 保持变体自带的值**（这是实验自变量），只把 usWin 盖成设备原生。
       2026-12-14 的教训：这条断言当时漏了开关，linebox 实验包 hhea 已经是 974/−216
       （正是想要的），验收却死钉 1048/−271，CI 直接判失败 ——
       `AssertionError: hhea 应等于设备原生 (1048, -271, 0)，实际 (974, -216, 0)`。
       修复生效了，却因为验收说不认识它而拿不到包。

    两条口径都不许碰：轮廓、hmtx、cmap、head、fsSelection。
    """
    _p = TTFont(io.BytesIO(packed))
    _s = TTFont(str(src_path))
    _hhea = (_p["hhea"].ascent, _p["hhea"].descent, _p["hhea"].lineGap)
    _typo = (_p["OS/2"].sTypoAscender, _p["OS/2"].sTypoDescender, _p["OS/2"].sTypoLineGap)
    if keep_line_metrics:
        # 实验包：行距是自变量，包内必须等于**变体源件**的值，一个单位都不许漂。
        _want_hhea = (_s["hhea"].ascent, _s["hhea"].descent, _s["hhea"].lineGap)
        _want_typo = (_s["OS/2"].sTypoAscender, _s["OS/2"].sTypoDescender,
                      _s["OS/2"].sTypoLineGap)
        assert _hhea == _want_hhea, (
            f"实验包 hhea 应保持变体自带 {_want_hhea}，实际 {_hhea}"
            f"——打包器又把它盖回设备原生了（keep_line_metrics 没接上？）")
        assert _typo == _want_typo, (
            f"实验包 typo 应保持变体自带 {_want_typo}，实际 {_typo}")
    else:
        assert _hhea == (STOCK_HHEA[0], STOCK_HHEA[1], 0), (
            f"hhea 应等于设备原生 ({STOCK_HHEA[0]}, {STOCK_HHEA[1]}, 0)，"
            f"实际 {_hhea}")
        assert _typo == STOCK_TYPO, (
            f"typo 应等于设备原生 {STOCK_TYPO}，实际 {_typo}")
    assert (_p["OS/2"].usWinAscent, _p["OS/2"].usWinDescent) == STOCK_WIN, \
        f"usWin 应等于设备原生 {STOCK_WIN}，实际 " \
        f"({_p['OS/2'].usWinAscent}, {_p['OS/2'].usWinDescent})"
    # ★ head bbox 就是 Skia 的 fTop/fBottom（取反号），**必须**收缩到原厂量级：
    #   母版被 12 个废弃符号撑到 −549/1322（行高 1.871 em），原厂 1.327 em。
    #   剔除后实测 −258/1057（1315）。这里钉「行高落在原厂 ±64 单位内」。
    _stock_height = STOCK_BBOX[1] - STOCK_BBOX[0]
    _packed_height = _p["head"].yMax - _p["head"].yMin
    assert abs(_packed_height - _stock_height) <= 64, (
        f"head 行高应回到原厂量级（{_stock_height}±64），实际 {_packed_height}"
        f"（{_p['head'].yMin}/{_p['head'].yMax}）——越界符号没剔干净？")
    assert _p["head"].yMax <= STOCK_BBOX[1] + 8, \
        f"head.yMax {_p['head'].yMax} 超过原厂 {STOCK_BBOX[1]}+8：还有字形撑着上界"
    assert _p["OS/2"].fsSelection == _s["OS/2"].fsSelection, \
        "USE_TYPO_METRICS 不许被打包器开关"


@check(register=False)
def assert_metrics_did_not_touch_outlines(before: bytes, after: bytes) -> None:
    """盖行度量只许动那两张表：轮廓、hmtx、cmap、家族名必须逐项相同。

    hmtx 单独由 `assert_advance_only_latin` 管：字宽本来就是「拉丁自量」那一项的产物，
    不能再要求「一律不动」，只能要求「非拉丁区一个都不动」。
    """
    _a, _b = glyph_signature(before), glyph_signature(after)
    for key in ("outlines", "axes", "family"):
        assert _a[key] == _b[key], f"盖行度量动了 {key}——那是轮廓/轴/名字，不许碰"
    assert_advance_only_latin(before, after)
    _fa, _fb = TTFont(io.BytesIO(before), lazy=True), TTFont(io.BytesIO(after), lazy=True)
    assert _fa.getBestCmap() == _fb.getBestCmap(), "盖行度量动了 cmap"


@check(register=False)
def assert_advance_only_latin(before: bytes, after: bytes) -> None:
    """字宽只许在拉丁／希腊／西里尔区变；汉字、假名、CJK 标点、全角区必须逐字相同。

    允许改 advance 的只有两处，其它码位一个都不许动：
      ① `fit_latin_advance`：拉丁／希腊／西里尔按墨迹自量（母版把 424 个硬塞成全角 1000）；
      ② `zero_combining_advance`：`ZERO_WIDTH_COMBINING` 那 10 个组合符归零（它们本来就
         不占位宽，母版误设成 1000）。这两个白名单必须分开——组合符全在拉丁/希腊/CJK 三区之外。
    """
    _a, _b = TTFont(io.BytesIO(before), lazy=True), TTFont(io.BytesIO(after), lazy=True)
    _ca, _cb = _a.getBestCmap() or {}, _b.getBestCmap() or {}
    for cp, name in _ca.items():
        if name not in _b.getGlyphOrder():
            continue
        _adv_a = _a["hmtx"][name][0]
        _adv_b = _b["hmtx"][name][0]
        if _adv_a == _adv_b:
            continue
        _ok = (any(lo <= cp <= hi for lo, hi in LATIN_RANGES)
               or (cp in ZERO_WIDTH_COMBINING and _adv_b == 0))
        assert _ok, \
            f"U+{cp:04X}（{chr(cp)!r}）不在拉丁/希腊/西里尔区，字宽却从 {_adv_a} 变成 {_adv_b}"


@check(register=False)
def assert_glyphs_preserved(original: bytes, packaged: bytes) -> None:
    before, after = glyph_signature(original), glyph_signature(packaged)
    changed = [key for key in before if before[key] != after[key]]
    if changed:
        raise ValueError(f"打包改变了 {', '.join(changed)}")


def prune_blank_mappings(data: bytes) -> tuple[bytes, int]:
    """剪除映射到空白字形的码位（非空白类码位）：字形缺失却声称覆盖，会吞掉回退。

    空白类码位是合法空白，保留；字形一律不删，只剪映射。
    """
    font = TTFont(io.BytesIO(data))
    glyphs = font.getGlyphSet()
    pruned: set[int] = set()
    for table in font["cmap"].tables:
        kept = {}
        for codepoint, glyph_name in table.cmap.items():
            pen = BoundsPen(glyphs)
            try:
                glyphs[glyph_name].draw(pen)
            except Exception:  # 画不出来的字形不是空壳，不动它
                kept[codepoint] = glyph_name
                continue
            if (pen.bounds is None and codepoint not in FILLER_CODEPOINTS
                    and unicodedata.category(chr(codepoint)) not in BLANK_CATEGORIES):
                pruned.add(codepoint)
            else:
                kept[codepoint] = glyph_name
        table.cmap = kept
    return save_plain(font), len(pruned)


def prune_bad_glyph_mappings(data: bytes) -> tuple[bytes, list[int]]:
    """剪除已确认轮廓损坏的码位映射；保留 glyph 与其余 cmap，交给系统字体回退。"""
    font = TTFont(io.BytesIO(data))
    removed: set[int] = set()
    for table in font["cmap"].tables:
        kept = {}
        for codepoint, glyph_name in table.cmap.items():
            if codepoint in BAD_GLYPH_FALLBACK:
                removed.add(codepoint)
            else:
                kept[codepoint] = glyph_name
        table.cmap = kept
    if not removed:
        return data, []
    return save_plain(font), sorted(removed)


def fit_overshoot_symbols(data: bytes) -> tuple[bytes, dict]:
    """把撑大 head 墨迹框的符号收进字身——「行框被撑高」的真根因修复。

    Skia 的行框 `fTop`/`fBottom` 取 `head.yMin`/`head.yMax` 的反号（不是 hhea）。
    母版 bbox 是 −549/1322（行高 1.871 em），原厂 SysSans-Hans 是 −271/1056（1.327 em）
    ——行框高 54%，排版器按它摆基线，整段文字就掉到原位下面。

    两档处理（判据是越界多少，不是字号大小）：
      · `SQUEEZE_SYMBOLS`：形状完好，**等比缩小**落进 `SQUEEZE_BAND`。不改字形比例。
        典型 `〱〲`（纵向迭字符，长得像拉长的「く」）−540..1313，缩到 0.704 即可。
      · `DROP_SYMBOLS`：横向已坏（`〪〭〫〬` 墨迹在 x=−1002..−817，整格在基线左边），
        缩放无法救，删映射 + 轮廓置空。原厂亦无这些码位。

    返回 `(新字节, {"squeezed": [...], "dropped": [...]})`。其余字形一个点不动。
    """
    font = TTFont(io.BytesIO(data), recalcBBoxes=False, recalcTimestamp=False)
    cmap = font.getBestCmap() or {}
    report: dict[str, list[int]] = {"squeezed": [], "dropped": []}

    # ① 等比缩小 —— 只在「越出原厂 bbox」时触发，把字形整份映射进 SQUEEZE_BAND
    squeezed = False
    for cp in SQUEEZE_SYMBOLS:
        name = cmap.get(cp)
        if name is None:
            continue
        bounds = _glyph_bounds(font, name)
        if bounds is None:
            continue
        _, y0, _, y1 = bounds
        lo, hi = SQUEEZE_BAND
        if y0 >= lo and y1 <= hi:
            continue                      # 本来就在带内，一点不动
        span = y1 - y0
        if span <= 0:
            continue
        # 等比系数：让对象「按需」缩进带内
        scale = min((hi - lo) / span, 1.0)
        # ★ 水平方向以**字格中心**为不动点，不是墨迹中心：墨迹居中于字身时缩小不会平移，
        #   否则等比缩完会整体左移（〱 实测左移 81 单位，看起来像「偏左的小尖角」）。
        adv = font["hmtx"][name][0]
        cx = adv / 2
        _scale_glyph(font, name, scale, cx, (lo + hi) / 2)
        report["squeezed"].append(cp)
        squeezed = True

    # ② 删除
    dropped_names = set()
    for cp in DROP_SYMBOLS:
        name = cmap.get(cp)
        if name is None:
            continue
        _blank_glyph(font, name)
        dropped_names.add(name)
        report["dropped"].append(cp)
    if dropped_names:
        for table in font["cmap"].tables:
            if table.isUnicode():
                table.cmap = {cp: g for cp, g in table.cmap.items()
                              if cp not in DROP_SYMBOLS}

    if not squeezed and not dropped_names:
        return data, report

    _recalc_head_bbox(font)
    font.recalcBBoxes = False
    font.recalcTimestamp = False
    out = io.BytesIO()
    font.save(out)
    return out.getvalue(), report


def _glyph_bounds(font, name: str):
    """字形的墨迹/控制点包围盒。

    ★ 直接从 glyf 的坐标数组读，不走 `font.getGlyphSet()`：在 `recalcBBoxes=False` 的
    TTFont 上 GlyphSet 可能持有缓存（实测同一个字形读出的 x 范围与 glyf 里存的差 93 单位），
    拿它当判据会验到错的东西。`glyf` 里的坐标才是最终写进文件的字节。
    """
    if "glyf" in font:
        glyf = font["glyf"]
        glyph = glyf[name]
        if not hasattr(glyph, "numberOfContours"):
            glyph.expand(glyf)
        if glyph.numberOfContours == 0:
            return None
        coords, _ends, _flags = glyph.getCoordinates(glyf)
        if not coords:
            return None
        xs = [c[0] for c in coords]
        ys = [c[1] for c in coords]
        return (min(xs), min(ys), max(xs), max(ys))
    from fontTools.pens.boundsPen import BoundsPen
    gs = font.getGlyphSet()
    pen = BoundsPen(gs)
    try:
        gs[name].draw(pen)
    except Exception:
        return None
    return pen.bounds


def _scale_glyph(font, name: str, scale: float, cx: float, target_mid: float) -> None:
    """等比缩放到 target_mid 高度：横向以 cx 为不动点，纵向把字形中心放到 target_mid。

    直接改 glyf 的坐标数组：TransformPen 在复合字形/二次曲线上会有精度与指令表问题，
    而这里只需要一个刚体变换，改坐标最稳。横向**不平移**（cx 传字格中心），
    这样缩小后字形在格内的相对位置不变——否则会整体左移。
    """
    glyf = font["glyf"]
    glyph = glyf[name]
    if glyph.numberOfContours == 0:
        return
    glyph.expand(glyf)                      # 确保坐标/标志已读入
    # 纵向：把字形中心映射到 target_mid；横向：只用不动点 cx（不平移）。
    y0 = min(c[1] for c in glyph.getCoordinates(glyf)[0])
    y1 = max(c[1] for c in glyph.getCoordinates(glyf)[0])
    dy = target_mid - (y0 + y1) / 2
    coords, end_pts, flags = glyph.getCoordinates(glyf)
    for i in range(len(coords)):
        x, y = coords[i]
        coords[i] = (cx + (x - cx) * scale,
                     target_mid + (y - (y0 + y1) / 2) * scale + dy * 0)
    from fontTools.ttLib.tables._g_l_y_f import GlyphCoordinates
    glyph.coordinates = GlyphCoordinates(coords)
    glyph.endPtsOfContours = list(end_pts)
    glyph.flags = flags
    glyph.numberOfContours = len(list(end_pts))
    glyph.recalcBounds(glyf)


def _blank_glyph(font, name: str) -> None:
    """把字形轮廓清空（保留 advance 与映射删除由调用方负责）。"""
    if "glyf" not in font:
        return
    glyph = font["glyf"][name]
    glyph.numberOfContours = 0
    glyph.coordinates = None
    glyph.endPtsOfContours = []
    glyph.flags = None
    glyph.xMin = glyph.yMin = glyph.xMax = glyph.yMax = 0
    if hasattr(glyph, "program"):
        from fontTools.ttLib.tables import ttProgram
        glyph.program = ttProgram.Program()
        glyph.program.fromBytecode(b"")


def _recalc_head_bbox(font) -> None:
    """重算 head bbox —— Skia 的 fTop/fBottom 就是它的反号，不重算等于白改。"""
    font.recalcBBoxes = True
    font.recalcTimestamp = False
    if "glyf" in font:
        glyf = font["glyf"]
        for name in font.getGlyphOrder():
            glyf[name].recalcBounds(glyf)
        xs0, ys0, xs1, ys1 = [], [], [], []
        for name in font.getGlyphOrder():
            g = glyf[name]
            if g.numberOfContours == 0:
                continue
            xs0.append(g.xMin); ys0.append(g.yMin)
            xs1.append(g.xMax); ys1.append(g.yMax)
        if xs0:
            font["head"].xMin, font["head"].yMin = min(xs0), min(ys0)
            font["head"].xMax, font["head"].yMax = max(xs1), max(ys1)


def fit_latin_advance(data: bytes) -> tuple[bytes, int]:
    """拉丁／希腊／西里尔的 advance 按字形自己的墨迹算——「超宽」的正解。

    母版把 **424 个**拉丁扩展字硬塞成全角 1000（`ā` 占 `a` 的两倍宽），打出来左右各空一大块。
    实测「自量」比「保持现状」更贴近原厂：与原厂值之差**中位 56 单位**，而现状是 **340 单位**。

    口径：`advance = 墨迹右边界 + LATIN_SIDE`，**左边距（lsb）一律不动**——
    母版的左边距本来就是 74~84 的固定惯例，改它会让引擎按新值平移轮廓。
    实测 699 个字里 0 个会因此溢出、0 个会异常变宽；英文行宽变化 −1~−2%。

    汉字、假名、CJK 标点、全角区段**一个都不碰**（那些本来就该是全角）。
    """
    font = TTFont(io.BytesIO(data), recalcBBoxes=False, recalcTimestamp=False)
    cmap = font.getBestCmap() or {}
    hmtx = font["hmtx"]
    changed = 0
    for cp, name in cmap.items():
        if not any(lo <= cp <= hi for lo, hi in LATIN_RANGES):
            continue
        bounds = _glyph_bounds(font, name)
        if bounds is None:
            continue                      # 空白字形（空格等）保持原宽
        _x0, _y0, x1, _y1 = bounds
        adv_old, lsb = hmtx[name]
        adv_new = int(round(x1 + LATIN_SIDE))
        # 兜底：不许比墨迹本身还窄，也不许窄到负数
        adv_new = max(adv_new, int(round(bounds[2] - bounds[0])) + LATIN_SIDE)
        if adv_new == adv_old:
            continue
        hmtx[name] = (adv_new, lsb)
        changed += 1
    if not changed:
        return data, 0
    font.recalcBBoxes = False
    font.recalcTimestamp = False
    out = io.BytesIO()
    font.save(out)
    return out.getvalue(), changed


def zero_combining_advance(data: bytes) -> tuple[bytes, list[int]]:
    """把误设成全角（1000）的组合符 advance 改回 0——「超宽」的另一半。

    Unicode 类 Mn（非间距标记）/ Me（包围标记）**不占位宽**：`か` + `゙`(U+3099) 应当叠成
    「が」。母版把这 10 个设成 advance=1000，于是叠加时凭空多出一整格，表现就是「字被推开」
    「音节断开」。同库的 U+0300 一族本来就是 0，所以这不是设计取舍，是漏改。

    **只改 hmtx 的 advance，lsb 与轮廓一律不动**（改 lsb 会让引擎按新值平移轮廓）。
    """
    font = TTFont(io.BytesIO(data), recalcBBoxes=False, recalcTimestamp=False)
    cmap = font.getBestCmap() or {}
    hmtx = font["hmtx"]
    fixed: list[int] = []
    for cp in ZERO_WIDTH_COMBINING:
        name = cmap.get(cp)
        if name is None:
            continue
        adv, lsb = hmtx[name]
        if adv == 0:
            continue
        hmtx[name] = (0, lsb)
        fixed.append(cp)
    if not fixed:
        return data, []
    font.recalcBBoxes = False
    font.recalcTimestamp = False
    out = io.BytesIO()
    font.save(out)
    return out.getvalue(), fixed


def stamp_stock_metrics(data: bytes, keep_line_metrics: bool = False) -> bytes:
    """把行度量改成设备原生基线（ColorOS 的 SysSans 那一组）。

    只动 hhea.ascent/descent/lineGap 与 OS/2 的 sTypo*／usWin*：轮廓、hmtx、cmap 一律不碰。

    `keep_line_metrics=True` 时**不动 hhea 与 sTypo***，只盖 usWin：
    实验变体（decouple_metrics.py 产出的 decouple／inkcenter／linebox）必须走这条路——
    2026-12-14 的教训：linebox 变体把 hhea 写成 974/−216，却在这里被无条盖回 1048/−271，
    产物与 562 逐字节同形，真机读数「没有变化」，等于白做一次。

    注意分工：**行框高度由 head.yMin/yMax 决定**（Skia 的 fTop/fBottom 取它的反号），
    这里改的 hhea 只决定 `fAscent`/`fDescent` 与基线在行框里的落点。两者都要对，
    缺一项都会让文字偏离原位——2026-12-13 第一版只改 hhea，结果 fTop−fAscent 从 162
    拉大到 274，反而更糟；真根因是 head bbox 被 12 个废弃符号撑大，见
    `fit_overshoot_symbols`。
    """
    font = TTFont(io.BytesIO(data), recalcBBoxes=False, recalcTimestamp=False)
    hhea, os2 = font["hhea"], font["OS/2"]
    if keep_line_metrics:
        os2.usWinAscent, os2.usWinDescent = STOCK_WIN[0], STOCK_WIN[1]
        font.recalcBBoxes = False
        font.recalcTimestamp = False
        out = io.BytesIO()
        font.save(out)
        return out.getvalue()
    hhea.ascent, hhea.descent, hhea.lineGap = STOCK_HHEA[0], STOCK_HHEA[1], 0
    os2.sTypoAscender, os2.sTypoDescender = STOCK_TYPO[0], STOCK_TYPO[1]
    # sTypoLineGap 原厂是 200，不是 0。2026-12-13 真机 539 仍然偏下，逐项比对才发现这一项被
    # 写成常量 0 —— 「fsSelection bit7 没开时引擎不读 typo」这条只是**部分引擎**成立，
    # Android 的 OPPO 定制里 Minikin 的 FontMetrics 仍会把 sTypoLineGap 计入行距。
    # 既然原厂是 200，就照原厂写 200；这是「照抄设备原生值」，不是换算。
    os2.sTypoLineGap = STOCK_TYPO[2]
    os2.usWinAscent, os2.usWinDescent = STOCK_WIN[0], STOCK_WIN[1]
    font.recalcBBoxes = False
    font.recalcTimestamp = False
    out = io.BytesIO()
    font.save(out)
    return out.getvalue()


def rename_font(data: bytes, family: str) -> bytes:
    """OFL 保留名合规：修改过的安装副本整体改名（legacy/typographic 双模型都写）。"""
    font = TTFont(io.BytesIO(data))
    name, os2 = font["name"], font["OS/2"]
    style = "Bold" if os2.fsSelection & 0x20 else "Regular"
    legacy_family = family if style == "Regular" else f"{family} {style}"
    full = f"{legacy_family} {style}"
    postscript = family.replace(" ", "-") + ("" if style == "Regular" else f"-{style}")
    for record in list(name.names):
        if record.nameID in (1, 3, 4, 6, 16, 17):
            name.removeNames(record.nameID, record.platformID, record.platEncID, record.langID)
    for platform, encoding, language in ((3, 1, 0x409), (1, 0, 0)):
        name.setName(legacy_family, 1, platform, encoding, language)
        name.setName(style, 2, platform, encoding, language)
        name.setName(full, 4, platform, encoding, language)
        name.setName(postscript, 6, platform, encoding, language)
        name.setName(f"{family}; metric-normalized, see OFL.txt; {full}", 3, platform, encoding, language)
    return save_plain(font)


# ---------------------------------------------------------------- fonts.xml 生成

def supported_axes(ladder: list[dict]) -> str | None:
    """可变字体的 supportedAxes 值（Android 15+ 只认 wght / wght,ital）；静态字体返回 None。

    带这个属性的字件由系统在运行时按请求的字重/斜体现场实例化——一条顶掉整条静态阶梯。
    """
    tags = {tag for entry in ladder for tag, _ in entry["axes"]}
    if tags == {"wght", "ital"}:
        return "wght,ital"
    return "wght" if tags == {"wght"} else None


def primary_node(font_name: str, ladder: list[dict]) -> ET.Element:
    """主字体在配置里的唯一写法。

    可变字体：一条 `supportedAxes` 字件（Android 15+ 运行时按 wght/ital 实例化），一条顶掉整条阶梯。
    静态字体（阶梯只有一档、axes 为空）：写 `weight`/`style`。**不能给静态字体写 supportedAxes**
    ——AOSP 会按可变字体去读 fvar 表，读到没有就整族失效（真机就是卡第一屏）。
    有轴但轴不是 wght / wght,ital：拒绝（校验器只认这两种枚举）。
    """
    axes = supported_axes(ladder)
    if axes:
        node = ET.Element("font", supportedAxes=axes)
    elif len(ladder) == 1 and not ladder[0]["axes"]:
        node = ET.Element("font", weight=str(ladder[0]["weight"]),
                          style="italic" if ladder[0]["italic"] else "normal")
    else:
        raise ValueError("主字体的轴既不是 wght 也不是 wght,ital：AOSP 只认这两种枚举")
    node.text = font_name
    return node


def replace_fonts(family: ET.Element, font_name: str, ladder: list[dict]) -> None:
    """一条 supportedAxes 字件顶掉整条阶梯（新语法，weight/style 可省）；family 的属性原样保留。"""
    for child in list(family):
        if child.tag == "font":
            family.remove(child)
    family.append(primary_node(font_name, ladder))


def swap_fonts(family: ET.Element, font_name: str, ladder: list[dict],
               keep_languages: frozenset[str] = frozenset()) -> None:
    """CJK 语言区：删掉旧主字体与度量空壳；清空了的族换成主字体单字件，还有别的字件的族一个不动。

    真机观察（ColorOS 16，26.10.7.4.98）：把主字体（supportedAxes）前置进 NotoSansCJK 的 .ttc 族、
    Hentaigana 族时开机卡第一屏；撤掉这三处前置后能开机。

    ★ 2026-12-13 主人纠正，这一条**必须照实写**：这是「撤掉后就好了」的**相关性**，不是根因。
      撤掉那三处同时变了三个变量，一个都没分离验证：
        ① 族内**顺序**（前置 → 不前置）
        ② 族内**条目数**（多一条 supportedAxes 字件）
        ③ **写法混用**（supportedAxes 与 index/weight 同族）
      主人自己也说「排序这个我也是猜的」。所以下面「不许混」是**当前保守取法**，不是已证因果。

    源码侧能查到的是（aosp-mirror/platform_frameworks_base，`FontFamily.java`）：
      `analyzeAndResolveVariableType()` 在 `fonts.size() == 1` 时调
      `FontFileUtil.getSupportedAxes(buffer, ttcIndex)`；后者在 `TTC_TAG` 分支里按
      `ttcIndex` 取 `0x0C + 4*index` 处的 face 偏移，找不到 `fvar` 就返回空集。
      ⇒ 混族时那个「用 supportedAxes 声明的字件」**是否真读到 fvar**、
      以及 `.ttc` 的 index 语义会不会串到别的 face 上，**是可疑点但不是已证因**。
    要证它，得造一个只改排序、条目数与写法都不变的对照包去真机试。
    不丢覆盖：单字件族在文件里排在 Noto 同语言族之前，同语言缺字仍先落主字体。

    `keep_languages`：这一族带的语言里有本包**一个码位都没有**的那种（现在只有 ko，母版
    谚文 0 个）。这种族整族换成主字体＝那门语言全落豆腐，所以不换。
    判据在调用侧从字体 cmap 现读，不写死。

    ★ 2026-11-07 纠正（罚篇二十四）：上面那句「不换」原来写成了 `return`，即整族原样不动。
    后果实测：ko 族里的九档静态 `100.ttf…900.ttf` 一个不落地留下，而 `bundled` 是按配置里
    出现过的名字索取字件的，于是九个静态档整份进包 —— 156.57 MB 里 125.67 MB 出自这里。
    「保留语言」与「保留旧静态字件」本是两件事，被我写成了一件：

      · 要保留的是**语言回退**：设备自带 NotoSansCJK（ttc）本来就在包里之外，删不掉；
      · 要清掉的是**本包自己引用的旧数字静态档**：那九个名字指向的字件体积巨大、本包一个
        谚文码位都没有，纯属白带。

    所以改成：仍然清掉 OLD_PRIMARY 与空壳，但**不再补主字体字件**。族若因此变空，整族删掉
    ——空族在 Minikin 里就是一族空指针，留着只会拖慢逐族打分；而该语言的回退由设备同语言的
    其它族（Noto ttc）按 lang 分继续承担，等于回到「本包不管这门语言」的状态。
    """
    if any(part.split("-")[0].strip().lower() in keep_languages
           for part in (family.get("lang") or "").split(",") if part.strip()):
        for node in list(family.findall("font")):
            if (node.text or "").strip() in OLD_PRIMARY | {CARRIER}:
                family.remove(node)
        return
    for node in list(family.findall("font")):
        if (node.text or "").strip() in OLD_PRIMARY | {CARRIER}:
            family.remove(node)
    if not family.findall("font"):
        family.append(primary_node(font_name, ladder))


def is_cjk_locale(tag: str | None) -> bool:
    """lang 属性里有中日韩标签就算 CJK 语言区（zh / zh-Hans / zh-Hant,zh-Bopo / ja / ko…）。

    依据 AOSP font_fallback.xml 头注：除默认家族、命名家族外还有 locale fallback family，
    缺字时按「完整 BCP-47 标签（含 script）→ 仅语言 → 顺序」匹配，语言区优先于默认区顺序。
    非 CJK 的语言区（und-Arab 之类）与 emoji 区一律不碰。
    """
    # `und-Nkoo`（N'Ko 文）的主语言子标签是 `und`，但旧写法拿整个 tag 做子串比较，
    # `"und-Nkoo" in {"zh","ja","ko"}` 恒假、而拆出来之前 `"ko" in "und-Nkoo"` 恒真——
    return any(part.strip().split("-")[0].lower() in CJK_LANGS
               for part in (tag or "").split(",") if part.strip())


def configure_fonts(template: bytes, font_name: str, ladder: list[dict],
                    cjk: bool = False, cjk_name: str | None = None,
                    cjk_family: str | None = None, cjk_is_variable: bool = True,
                    keep_languages: frozenset[str] = frozenset()) -> bytes:
    """主字体接管全部主家族、CJK 语言区与默认区；空壳留在度量家族；匿名字形回退紧随默认家族。

    输出统一是新语法（supportedAxes,Android 15+ 运行时实例化）：安装脚本只投放 font_fallback*.xml,
    库存 fonts.xml 不再替换，所以没有 legacy 展开的第二份。

    缺字回退分两个区（AOSP font_fallback.xml 头注）：语言区（带 lang/variant 的 locale fallback
    family）按「完整 BCP-47 标签 → 仅语言」优先匹配，默认区才按文件顺序。所以 CJK 语言区不能整族
    删掉：原来只放旧主字体 / MiSans 的族换成主字体单字件；带 Noto CJK 等其他字件的族不动
    （不往里混主字体，真机会卡开机），它们排在单字件族之后，同语言缺字仍先落主字体。
    """
    parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
    root = ET.fromstring(template, parser=parser)
    if root.tag != "familyset":
        raise ValueError("输入 fonts.xml 必须是 familyset")
    default = root.find("family[@name='sans-serif']")
    if default is None or {(node.text or "").strip() for node in default.findall("font")} != {CARRIER}:
        raise ValueError(f"输入 fonts.xml 的默认家族必须保留 {CARRIER} 度量空壳")
    for family in list(root.findall("family")):  # 不要的厂商字体：整条引用清掉（含 postScriptName 那类属性）
        for node in list(family.findall("font")):
            if UNWANTED_FONTS.search((node.text or "").strip()):
                family.remove(node)
    for node in list(root):  # 标注它的那条注释也删，免得产物里留一句指不到东西的说明
        if callable(node.tag) and UNWANTED_FONTS.search(node.text or ""):
            root.remove(node)
    for family in list(root.findall("family")):
        name = family.get("name")
        lang, variant = family.get("lang"), family.get("variant")
        locale = bool(lang or variant)
        files = {(node.text or "").strip() for node in family.findall("font")}
        if not name and not locale and files and files <= OLD_PRIMARY | {CARRIER}:
            root.remove(family)  # 默认区的旧主字体匿名家族：由紧随默认家族的新匿名家族顶替
        elif name in METRIC_FAMILIES and files == {CARRIER}:
            # 度量家族：只留一个 weight=400 的空壳当行度量，**不许占满 100..900**。
            #
            # 2026-12-10 修「全局无合成粗体」：原样保留设备那九档时，每档都指向空壳
            # （`<axis tag="wght" stylevalue="100..900"/>`）。请求 700 时会匹配到
            # weight=700 那个 node → Minikin 认为「这一族已经有 700」→ fakeBold 不触发
            # （条件 requested > matched + 100 不成立）→ 空壳没字形只好逐字回退，
            # 而 fakeBold 已定成 False，回退的字件也跟着不加粗。全系统就都没粗体了。
            # 收成一档 400：请求 700 时族里没有 700 → 差值 300 > 100 → 正常合成粗体。
            # 空壳本来就没有字形，它唯一的职责是给这一族提供行度量，一档足够。
            for child in list(family):
                if child.tag == "font":
                    family.remove(child)
            node = ET.SubElement(family, "font", weight="400", style="normal")
            node.text = CARRIER
            continue
        elif locale and is_cjk_locale(lang) and not variant:
            swap_fonts(family, font_name, ladder, keep_languages)  # CJK 语言区：清空的族换主字体单字件，混有其他字件的族不动
            # 保留语言（keep_languages）的族清完旧数字静态档后可能一个 font 都不剩。
            # 空族留着只会让 Minikin 多打分一轮，且容易让人以为「这门语言归本包管」。
            if not family.findall("font"):
                root.remove(family)
        elif name in PRIMARY_FAMILIES or files & OLD_PRIMARY:
            replace_fonts(family, font_name, ladder)  # 语言区只换字件，lang/variant 属性原样保留
    # 母版直通族：单独一个 family，**带 zh 语言标签**，排在所有 CJK 语言区族之前。
    # 它是可变字体，字件节点必须带 supportedAxes；混写静态字件会让 ColorOS 卡第一屏，
    index = list(root).index(default) + 1
    if cjk:
        cjk_locale_at = [i for i, family in enumerate(root)
                         if is_cjk_locale(family.get("lang")) and not family.get("variant")]
        if cjk_locale_at:
            index = min([index, *cjk_locale_at])  # 抢在第一个 CJK 语言区族之前：同分时顺序取胜
        own = ET.Element("family")
        own.set("lang", PASSTHROUGH_LANG)
        #   造出 `<family lang="zh-Hans,zh-Hant" name="Maruko Gothic CJKsc">` 这种混合节点。
        #   原厂 fonts.xml 全部 192 个 <family> 里，同时含 name 与 lang 的是 **0 个**：
        if cjk_is_variable:
            # 可变字件：写 supportedAxes，不写 weight（运行时按 wght 实例化）。
            node = ET.SubElement(own, "font", style="normal", supportedAxes=CJK_AXES)
        else:
            # 静态母版：写 weight，不能写 supportedAxes（那是可变字体才有的）
            node = ET.SubElement(own, "font", style="normal", weight="400")
        node.text = cjk_name
        root.insert(index, own)
        index += 1
    fallback = ET.Element("family")
    replace_fonts(fallback, font_name, ladder)
    root.insert(index, fallback)
    for family in list(root.findall("family")):  # 清完不要的字体后空掉的家族：空节点没有意义，删
        if not family.findall("font"):
            root.remove(family)
    # 输出文件的根节点只能是不带属性的 <familyset>（AOSP font_fallback.xml 头注：
    # 「No attributes are allowed to familyset node」，官方生成器也不写任何属性）；
    root.attrib.pop("version", None)
    ET.indent(root)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


# ---------------------------------------------------------------- 版本盖戳

def default_output(prop: str) -> Path:
    """产物名跟版本走：selffont-<五段版本>.zip；非五段版本不允许出包。"""
    stamped = re.search(r"^version=(.+)$", prop, flags=re.M)
    core = stamped.group(1) if stamped else ""
    if not VERSION_RE.fullmatch(core):
        raise ValueError(f"产物名需要五段规范版本号，实际 version={core!r}："
                         "先 --query-ci 取数，或显式传 --date/--day/--build")
    return ROOT / "build" / f"{PROJECT}-{core}.zip"


def version_core(date: str, build: str, day: str) -> str:
    """五段版本号核心：yy.m.d.当日序号.总序号。"""
    return f"{date}.{day}.{build}"


def check_date(value: str) -> str:
    if not re.fullmatch(DATE_RE, value):
        raise ValueError(f"日期必须是 YY.M.D（两位年，月/日不补零，例 26.11.1），收到 {value!r}")
    return value


def stamp_version(prop: str, build: str | None, day: str | None = None, date: str | None = None) -> str:
    """盖戳：version = yy.m.d.当日序号.总序号，versionCode = 总序号。

    总序号、当日序号和日期都必填；缺任一项就停止，不生成四段或非发行版本。
    CI 的第五段来自本次 GITHUB_RUN_NUMBER；第四段由去号产物内容是否变化决定。
    """
    missing = [label for label, value in (("总序号", build), ("当日序号", day), ("日期", date)) if not value]
    if missing:
        raise ValueError(f"版本号缺少{'、'.join(missing)}：用 --query-ci 现场取数，"
                         "或显式传 --build/--day/--date（五段均不可豁免）")
    check_number(build, "总序号", 1)
    check_number(day, "当日序号", 1)
    check_date(date)
    prop = re.sub(r"^version=.*$", f"version={version_core(date, build, day)}", prop, flags=re.M)
    return re.sub(r"^versionCode=.*$", f"versionCode={build}", prop, flags=re.M)


# 取号只有一份实现：`tools/ci_version.py`（纯标准库，selfrounds 那条工作流没有
# fontTools 也能直接跑）。这里只导入，不复制——两处各写一遍，迟早会算出差一个数。
TOOLS = ROOT / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))     # 本文件里 2 处各写一遍 `import sys as _sys` 的地方收成一处

import ci_version as _ci_version          # 取号只有一份实现（tools/ci_version.py），这里只导入不复制
check_number = _ci_version.check_number
content_sha256 = _ci_version.content_sha256
decide_version = _ci_version.decide_version
parse_artifact_version = _ci_version.parse_artifact_version
query_ci_version = _ci_version.query_ci_version
restamp_module_prop = _ci_version.restamp_module_prop


# ---------------------------------------------------------------- 基础包（只取字体资源）

def font_members(archive: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    members, seen = [], set()
    for entry in archive.infolist():
        path = PurePosixPath(entry.filename)
        if path.is_absolute() or ".." in path.parts or "\\" in entry.filename:
            raise ValueError(f"基础包含不安全路径：{entry.filename}")
        if entry.filename in seen:
            raise ValueError(f"基础包含重复成员：{entry.filename}")
        seen.add(entry.filename)
        if path.parent != PurePosixPath("system/fonts") or path.suffix.lower() not in FONT_SUFFIXES:
            continue
        if stat.S_ISLNK(entry.external_attr >> 16):
            raise ValueError("基础包字体不允许符号链接")
        members.append(entry)
    return members


# ---------------------------------------------------------------- 组装

class NoContentChange(Exception):
    """去号产物内容与最新有效产物一致；CI 应跳过最终出包和上传。"""


def build(base: str | None = None, font: str | None = None, output: Path | None = None,
          build_num: str | None = None, day: str | None = None, date: str | None = None,
          query: bool = False,
          supplemental_font_sources: tuple[dict, ...] | None = None,
          passthrough_mother: str | None = None,
          module_id: str | None = None, fixture: bool = False) -> list[str]:
    """base/font 是本地路径或 URL（None 用默认源）；返回警告列表。

    supplementals=None 使用仓库固定的 OFL 来源；显式空 tuple 仅供离线自检夹具使用。
    """
    if not query and not fixture:
        raise ValueError("正式产物必须通过 --query-ci 取号；禁止手工传入或补写版本序号")
    cache = ROOT / "build/cache"
    build_num = build_num or os.environ.get("SELFFONT_BUILD") or None
    day = day or os.environ.get("SELFFONT_DAY") or None
    date = date or os.environ.get("SELFFONT_DATE") or None
    warnings: list[str] = []
    base_prop = (ROOT / "module/module.prop").read_text(encoding="utf-8")
    query_target: Path | None = None
    if query:
        if build_num or day or date:
            raise ValueError("版本号只认一个来源：--query-ci 与 --build/--day/--date 不能混用")
        # 版本规则 号源＝产物内容：先出**不带号**的包（module.prop 保持非发行默认），去号哈希
        # 定下号再回写 module.prop——含号整包不当号源。取数失败直接抛：不编数、不出包。
        prop = base_prop
        query_target = Path(output) if output else None
        output = ROOT / "build" / ".neutral-assembly.zip"
    else:
        prop = stamp_version(base_prop, build_num, day=day, date=date)
        output = Path(output) if output else default_output(prop)
    if module_id:
        prop = re.sub(r"^id=.*$", lambda _m: f"id={module_id}", prop, flags=re.M)
    if base is None:
        #   不传 --base 时**不再 fetch 它**。CI 的出包步骤不传 --base，一旦字体缓存里
        #   没有 base.zip（或 SHA 不符），就会去下载这个永久不可用的 URL 并 TLS EOF
        derived = cache / "derived-base.zip"
        base_zip(derived, {CARRIER: make_carrier()})
        base_path = derived
        warnings.append("基包为现场自造（只含度量空壳与归属文本）：BASE_URL 已永久弃用，不下载。")
    else:
        base_path = source(base, BASE_URL, BASE_SHA256, cache / "base.zip")
    if output.resolve() == Path(base_path).resolve():
        raise ValueError("输出不能覆盖输入")

    # 母版直通且没显式给 --font：主字体就是母版本人，不再去默认源下一份一模一样的字节。
    # 安装名仍用 PRIMARY_NAME（Selffont-…），不沿用母版原名：设备 /system/fonts 里可能本来就有
    # 2026-12-13 真机复现出来的坑：`--font X --passthrough-mother X`（同一个文件）时
    # primary_is_mother 为 False，于是 X 被写进包两遍（19,976,088 与 19,976,172 字节，
    # 差 84 —— 一份过了 prune 一份没过），解包时同名冲突。判据不能只看「font 是不是 None」，
    # 还要看「两份指向的是不是同一份字节」。
    _same_source = False
    if font and passthrough_mother and str(font) == str(passthrough_mother):
        _same_source = True
    else:
        try:
            if font and passthrough_mother:
                _same_source = Path(font).read_bytes() == Path(passthrough_mother).read_bytes()
        except OSError:
            _same_source = False
    primary_is_mother = (font is None or _same_source) and bool(passthrough_mother)
    if primary_is_mother:
        primary = Path(passthrough_mother).read_bytes()
        name = PRIMARY_NAME
    else:
        name = PRIMARY_NAME if font is None else basename(font)
        if PurePosixPath(name).suffix.lower() not in FONT_SUFFIXES:
            raise ValueError(f"主字体必须是 {', '.join(FONT_SUFFIXES)}:{font}")
        primary = Path(source(font, PRIMARY_URL, PRIMARY_SHA256, cache / name)).read_bytes()
    face = font_face(primary)
    ladder = weight_ladder(face["axes"])
    supplemental_sources = (SUPPLEMENTAL_FONT_SOURCES if supplemental_font_sources is None
                            else supplemental_font_sources)
    supplementals = load_supplemental_fonts(supplemental_sources, cache)

    with zipfile.ZipFile(base_path) as archive:
        members = font_members(archive)
        #   那意味着每一次构建都依赖别人的发布包。实测（本篇罚篇二十三）：
        carrier = carrier_metrics(make_carrier())
        if carrier is None:
            raise ValueError("自造度量空壳不可用（含可见字形或结构损坏）")
        assert carrier["hhea"] == [STOCK_HHEA[0], STOCK_HHEA[1], 0], \
            f"空壳 hhea 必须等于设备原生：{carrier['hhea']}"
        assert carrier["win"] == [STOCK_WIN[0], STOCK_WIN[1]], \
            f"空壳 usWin 必须等于设备原生：{carrier['win']}"
        _presign = glyph_signature(primary)
        packaged = rename_font(primary, RENAME)   # 只改家族名（OFL）；轮廓不动
        packaged, _fit = fit_overshoot_symbols(packaged)  # 真根因：撑大 head 墨迹框的越界符号
        packaged, _zeroed = zero_combining_advance(packaged)  # 组合符 advance 1000 → 0
        packaged, _narrowed = fit_latin_advance(packaged)     # 拉丁/希腊/西里尔按自家墨迹定宽
        # 实验变体（CI 的 *_test 开关）已经把行度量写成待测值，不许在这里盖回设备原生。
        # 2026-12-14 两次事故：先只改了 --passthrough-mother 分支里的 cjk_font，
        # 而**真正进包的是这里的 packaged**，产物仍是 1048/−271，真机读数「没有变化」。
        _keep_line = os.environ.get("DECOUPLE_TEST") == "true"
        packaged = stamp_stock_metrics(packaged, keep_line_metrics=_keep_line)  # 行度量 → 设备原生（实验路径不盖）
        if _fit["squeezed"]:
            warnings.append(
                "越界符号等比缩小 " + " ".join(f"U+{cp:04X}" for cp in _fit["squeezed"])
                + "（收进字身，形状不变）")
        if _fit["dropped"]:
            warnings.append(
                "剔除坏符号 " + " ".join(f"U+{cp:04X}" for cp in _fit["dropped"])
                + "（横向墨迹在负坐标，原厂亦无这些码位）")
        if _narrowed:
            warnings.append(
                f"{_narrowed} 个拉丁/希腊/西里尔字按墨迹自量字宽（母版把 424 个硬塞成全角 1000）")
        if _zeroed:
            warnings.append(
                "组合符 advance 归零 " + " ".join(f"U+{cp:04X}" for cp in _zeroed)
                + "（Mn/Me 不占位宽；母版误设成全角 1000）")
        packaged, pruned = prune_blank_mappings(packaged)
        packaged, _bad_glyphs = prune_bad_glyph_mappings(packaged)
        _postsign = glyph_signature(packaged)
        # 唯一允许改动的轮廓：越界符号（fit_overshoot_symbols 的缩放/剔除）。其余逐点相同。
        _src_cmap = TTFont(io.BytesIO(primary), lazy=True).getBestCmap() or {}
        _allowed = {_src_cmap[cp] for cp in SQUEEZE_SYMBOLS + DROP_SYMBOLS if cp in _src_cmap}
        _touched = {_p for _p in _postsign["outlines"]
                    if _p in _presign["outlines"] and _presign["outlines"][_p] != _postsign["outlines"][_p]}
        assert _touched <= _allowed, \
            f"除越界符号外不许改轮廓，实际动了 {sorted(_touched - _allowed)[:5]}"
        assert _presign["axes"] == _postsign["axes"], "改名或剪空白映射不许动轴／字宽"
        if pruned:
            warnings.append(f"剪除空壳映射 {pruned} 个（上游声称覆盖但字形空白），这些字落到回退链。")
        if _bad_glyphs:
            warnings.append("移除损坏字形映射 " + " ".join(f"U+{cp:04X}" for cp in _bad_glyphs)
                            + "，交由设备系统字体回退。")

        # build_vf 会逐字 pop 掉传进来的字典（三万字全按 Python 对象摊开要 500 MB 以上），
        # 所以字数要先记下来。
        passthrough_name = None
        if passthrough_mother:
            mother_path = Path(passthrough_mother)
            if not mother_path.is_file():
                raise ValueError(f"母版直通要给一个本地文件：{passthrough_mother}")
            cjk_font, _ = fit_overshoot_symbols(mother_path.read_bytes())
            cjk_font, _ = zero_combining_advance(cjk_font)
            cjk_font, _ = fit_latin_advance(cjk_font)
            # 实验变体（CI 的 * _test 开关）已经自带测得好的行度量，不许被盖回设备原生：
            # 盖章一步只在非实验路径执行。判据来自 build.yml 导出的 DECOUPLE_TEST。
            _keep = os.environ.get("DECOUPLE_TEST") == "true"
            cjk_font = stamp_stock_metrics(cjk_font, keep_line_metrics=_keep)
            passthrough_name = mother_path.name
            with TTFont(io.BytesIO(cjk_font), lazy=True) as _m:
                glyph_count = len(_m.getGlyphOrder())
            _raw_mother = cjk_font
            _presign = glyph_signature(_raw_mother)
            cjk_font, _mp = prune_blank_mappings(cjk_font)
            cjk_font, _cjk_bad_glyphs = prune_bad_glyph_mappings(cjk_font)
            _postsign = glyph_signature(cjk_font)
            assert _presign["outlines"] == _postsign["outlines"] \
                and _presign["axes"] == _postsign["axes"] and _presign["family"] == _postsign["family"], \
                "剪空白映射不许动轮廓／轴／家族名"
            warnings.append(
                (f"汉字母版进包：实验变体自带行度量（hhea／typo 不盖章，usWin → {STOCK_WIN[0]}/{STOCK_WIN[1]}），"
                 f"轮廓未动，剪除空壳映射 {_mp} 个，移除损坏映射 {_cjk_bad_glyphs}"
                 if _keep else
                 f"汉字母版进包：行度量已改为设备原生（hhea {STOCK_HHEA[0]}/{STOCK_HHEA[1]}、"
                 f"typo {STOCK_TYPO[0]}/{STOCK_TYPO[1]}、usWin {STOCK_WIN[0]}/{STOCK_WIN[1]}），"
                 f"轮廓未动，剪除空壳映射 {_mp} 个，移除损坏映射 {_cjk_bad_glyphs}"))
            prop = re.sub(r"^name=.*$", lambda _m: "name=Selffont", prop, flags=re.M)
            prop = re.sub(
                r"^description=.*$",
                lambda _m: "description=系统字体。汉字来自 Maruko Gothic 圆体母版；墫交由系统字体回退。其余轮廓未改。没有真字重，粗体由系统合成。未测试设备自担风险。",
                prop, flags=re.M)
        else:
            # 自研汉字管线已于 2026-11-22 下线：不直通就只有主字体进包。
            glyph_count = 0
            cjk_font = b""
        # 框架读 font_fallback.xml（新语法）；Skia 读库存 fonts.xml（另一份，本模块也换）。
        template = (ROOT / "fonts.xml").read_bytes()
        cjk_file = passthrough_name
        if primary_is_mother:
            # 主字体（改名后的副本）与直通件是同一份字节：再写一遍只会多 20 MB 和一条重名引用。
            cjk_font, cjk_file = b"", None
        cjk_family = None
        cjk_is_variable = True
        if cjk_file:
            # 字件写法由**字件自己**决定，不看有没有族名：有 fvar 才是可变字体。
            with TTFont(io.BytesIO(cjk_font), lazy=True) as _probe:
                cjk_is_variable = "fvar" in _probe
                if passthrough_name:
                    cjk_family = (_probe["name"].getDebugName(16)
                                  or _probe["name"].getDebugName(1) or "Maruko Gothic")
        # 本包「一个码位都没有」的 CJK 语言：它的语言族不许被整族换成主字体。
        # 现状只有 ko（母版谚文 0/11,184）；判据从进包字节现读，不写死语言名。
        with TTFont(io.BytesIO(cjk_font or packaged), lazy=True) as _cjk_probe:
            _cmap = set(_cjk_probe.getBestCmap())
        _absent = {name_: rng for name_, rng in
                   (("ko", (0xAC00, 0xD7A3)), ("ja", (0x3040, 0x30FF)))}
        keep_languages = frozenset(
            name_ for name_, (lo, hi) in _absent.items()
            if not any(lo <= cp <= hi for cp in _cmap))
        xml = configure_fonts(template, name, ladder, cjk=bool(cjk_file),
                              cjk_name=cjk_file, cjk_family=cjk_family,
                              cjk_is_variable=cjk_is_variable,
                              keep_languages=keep_languages)

        # Skia 只认 /system/etc/fonts.xml：Flutter / WebView / 厂商小组件走这条路。
        # 只出插入行，由安装脚本插进设备自己那份（整份替换会丢掉 OPPO Sans 等 OEM 字件）。
        cjk_ladder = weight_ladder({"wght": (300, 400, 500)})
        faces = ([(cjk_file, cjk_ladder)] if cjk_file else []) + [(name, ladder)]
        legacy = legacy_rows(faces)
        xml_root = ET.fromstring(xml)
        references = [(node.text or "").strip() for node in xml_root.iter("font")]
        referenced = set(references)
        member_by_file = {PurePosixPath(member.filename).name: member for member in members}
        extra_names = {extra["filename"] for extra in supplementals}
        for extra in supplementals:
            filename = extra["filename"]
            if references.count(filename) != 1:
                raise ValueError(f"补充字体必须在 fonts.xml 中恰好引用一次：{filename}")
            member = member_by_file.get(filename)
            if member and hashlib.sha256(archive.read(member)).hexdigest() != extra["sha256"]:
                # 基础包自带同名文件但版本不同（实测 MFGA 基础包里的 NotoSansPro.otf 与本仓固定的
                # 那份不是同一版）。以本仓固定、带许可与覆盖区间声明的那份为准：同名字件一律只用
                warnings.append(f"基础包自带同名但内容不同的 {filename}，改打包本仓固定的那份。")
        # 自造空壳由 write_module 单独写入（见 carrier 参数），基包里那份同名文件不再带 ——
        # 否则 zip 里会出现两个 `system/fonts/Roboto-Regular.ttf`，解包时要人确认覆盖。
        bundled = [member for member in members if PurePosixPath(member.filename).name in referenced
                   and PurePosixPath(member.filename).name not in extra_names
                   and PurePosixPath(member.filename).name != CARRIER]

        # 默认族 sans-serif 的每一个字件必须真打进包。这一族是 system_server 开机就要用的，
        # 进安全模式）。宁可打包失败，也不要出一个引用了空名字的配置。
        default_family = xml_root.find("family[@name='sans-serif']")
        packaged_names = ({PurePosixPath(m.filename).name for m in bundled} | extra_names
                          | {name, cjk_file} - {None})
        # 覆盖清单：配置引用了 139 个名字，包里只带得走设备也认得的那些。清单落进模块，
        # 是为了让「覆盖不全」变成一份可读的名单——缺的是哪个名字、由谁提供，一目了然，
        device_supplied = sorted(name_ for name_ in referenced - packaged_names if name_)
        #   于是「因为不敢动所以原样不动」的引用连同其体积一起进包（实测多出一百多兆）。
        #   现在：每个被引用的名字，要么在包里，要么在 DEVICE_PROVIDED_FONTS 这个显式声明里。
        if fixture:
            # 夹具的假设备是手写的，没有真实设备名单可比；它验的是机制本身（下面那条 check 打靶）。
            pass
        else:
            assert_refs_closed(xml.decode("utf-8"),
                               {PurePosixPath(m.filename).name for m in bundled}
                               | extra_names | {name, cjk_file} - {None})
        #   权威判据是**CMap 并集**（包里所有字件的 cmap 合起来覆盖多少码位），不是「引用了多少名字」。
        #   以前 coverage.txt 只列名字，看的人会误以为「234 个由设备自带」= 覆盖全了；
        unicodes: set[int] = set()
        for blob in [packaged, cjk_font or b""] + [item["data"] for item in supplementals]:
            if not blob:
                continue
            try:
                with TTFont(io.BytesIO(blob), lazy=True) as _probe:
                    unicodes |= set(_probe.getBestCmap())
            except Exception as error:                       # 读不了要说出来，不许静默算成零覆盖
                warnings.append(f"覆盖统计：有字件读不出 cmap（{error}），该字件的码位未计入。")
        han_have = {cp for cp in unicodes if in_han_ranges(cp)}
        coverage = (
            "Selffont 覆盖清单（构建期生成）\n\n"
            f"打包的字件 {len(packaged_names)} 个：\n"
            + "".join(f"  {item}\n" for item in sorted(packaged_names))
            + f"\n【全字符覆盖】本包所有字件的 cmap 并集 {len(unicodes):,} 个码位，"
              f"其中汉字区（基本区 + 扩展 A–H）{len(han_have):,} / {HAN_TOTAL:,}，"
              f"缺 {HAN_TOTAL - len(han_have):,}（{100 * (HAN_TOTAL - len(han_have)) / HAN_TOTAL:.1f}%）。\n"
              "  汉字全集按 Unicode CJK 统一表意各区求和：基本区 20,992 + 扩展A 6,592 + B 42,720 + "
              "C 4,154 + D 222 + E 5,762 + F 7,473 + G 4,939 + H 4,192。\n"
              "  缺的那部分**不是本包的字形**，屏幕上由设备自带字件画（或落豆腐）。\n"
            + f"\n配置引用、但本包不带、由设备 /system/fonts 提供的名字 {len(device_supplied)} 个：\n"
            + "".join(f"  {item}\n" for item in device_supplied)
            + "\n说明：Android 的字体解析器遇到找不到的字件会跳过那一条，字符继续走回退链。\n"
              "第二组名字如果设备上也没有，那些字符就不是本包的字形——这是覆盖缺口唯一的来源，\n"
              "不是漏打包。要补齐，把对应字件放进基础包或增列补充字库。\n"
        )

        #   所以它必须被写进产物，否则 sans-serif 族会指向一个包内不存在的名字 —— 那正是
        #   「引用了就必须有」这条不变量要挡的东西。空壳自造后体积代价可以忽略。
        carrier_bytes = make_carrier()
        if default_family is not None and \
                CARRIER in {(node.text or "").strip() for node in default_family.findall("font")}:
            packaged_names = packaged_names | {CARRIER}
            warnings.append(f"度量空壳 {CARRIER} 由本构建自造（{len(carrier_bytes)} 字节）")

        if default_family is not None:
            missing_carrier = sorted({(node.text or "").strip()
                                      for node in default_family.findall("font")} - packaged_names)
            if missing_carrier:
                raise ValueError(f"默认族 sans-serif 引用了不打包的字件 {missing_carrier}："
                                 "这一族开机就要用，不能靠设备自带")

        output.parent.mkdir(parents=True, exist_ok=True)
        write_module(output, archive, bundled, name, packaged, xml, prop, supplementals,
                     cjk_font, legacy, cjk_file=cjk_file, coverage=coverage,
                     primary_license=primary_is_mother or PRIMARY_SHA256 == MOTHER_SHA,
                     strict_emoji=supplemental_font_sources is None,
                     carrier=b"")

    if query:
        # 版本规则：去号内容未变时不生成新包；内容变化时第四段递增，第五段取本次 GITHUB_RUN_NUMBER。
        digest = content_sha256(output)
        date, day, build_num, unchanged = query_ci_version(digest)
        if unchanged:
            output.unlink(missing_ok=True)
            raise NoContentChange(f"去号内容 sha256 {digest} 与最新有效产物一致；按规范跳过出包和上传")
        prop = stamp_version(prop, build_num, day=day, date=date)
        restamp_module_prop(output, prop)
        if content_sha256(output) != digest:
            raise ValueError("写号后去号哈希变了：号源不再是产物内容，停在这里不出包")
        target = query_target or default_output(prop)
        target.parent.mkdir(parents=True, exist_ok=True)
        output.replace(target)
        output = target
        print(f"取号（版本规则 号源＝产物内容）：去号 sha256 {digest} → version={version_core(date, build_num, day)}")

    #   改前：24 项自检里没有任何一项关于产物字节数，日志里那行也没人读，
    #   也没有「多少算多」的参照 ⇒ 包一路涨到 156.57 MB 而没有任何东西会响。
    with zipfile.ZipFile(output) as produced:
        entries = [(i.filename, i.file_size) for i in produced.infolist()]
    print(size_report(entries))
    total_bytes = output.stat().st_size
    if total_bytes > SIZE_LIMIT:
        biggest = sorted(entries, key=lambda e: -e[1])[:3]
        raise ValueError(
            f"产物 {total_bytes:,} 字节超过上限 {SIZE_LIMIT:,}（{SIZE_LIMIT / 1048576:.0f} MB）："
            f"最大的三个成员 {[(n, f'{s:,}') for n, s in biggest]}")

    version = next(line.split("=", 1)[1] for line in prop.splitlines() if line.startswith("version="))
    print(f"构建完成：{output}  版本 {version}"
          + ("（自检夹具，非发行版：日期/序号由测试固定传参）" if fixture else ""))
    print(f"  主字体 {face['family']!r} → {RENAME}（{name},{len(ladder)} 档）")
    print(f"  补充字库 {len(bundled)} 个基础字体 + {len(supplementals)} 个固定许可外部字体；"
          f"配置共引用 {len(device_supplied) + len(packaged_names)} 个名字，"
          f"其中 {len(device_supplied)} 个由设备自带（明细见包内 coverage.txt）")
    if cjk_font:
        print(f"  汉字母版 {glyph_count} 字 / {len(cjk_font) / 1e6:.1f} MB")
    for message in warnings:
        warn(message)
    return warnings


def write_module(output: Path, archive: zipfile.ZipFile, bundled: list[zipfile.ZipInfo],
                 name: str, packaged: bytes, xml: bytes, prop: str,
                 supplementals: list[dict], cjk_font: bytes = b"", legacy: bytes = b"",
                 cjk_file: str | None = None, coverage: str = "",
                 primary_license: bool = False, strict_emoji: bool = True,
                 carrier: bytes = b"") -> None:
    """写模块 zip：被配置引用的基础包字体 + 固定许可外部字体 + 主字体 + 原生 KSU 模块布局。

    两份配置走两条路：`font_fallback.xml` 是新语法，安装脚本投放到所有
    `font_fallback*.xml` / `fonts_base.xml` / `fonts_ule.xml`（Android 框架读）；
    `fonts-insert.xml` 只是几条 `<font>` 行，安装脚本把它们插进设备**自己那份**
    `/system/etc/fonts.xml`（Skia 读：Flutter / WebView / 厂商小组件）。插而不换，
    是因为设备那份里有 OPPO Sans 等 OEM 字件，整份替换会把它们删掉。
    """
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as destination:
        for member in bundled:
            destination.writestr(member.filename, archive.read(member))
        # 同名字件只有一份，且固定用补充字体这一份（bundled 已在调用侧排掉同名的基础包副本）。
        # 许可文本同样只写一次：多个补充字体共用同一份 OFL（实测三个来源都叫 NewUnicode-OFL.txt），
        written_licenses: dict[str, bytes] = {}
        for supplemental in supplementals:
            destination.writestr(f"system/fonts/{supplemental['filename']}", supplemental["data"])
            license_name = supplemental["license_filename"]
            if license_name in written_licenses:
                if written_licenses[license_name] != supplemental["license_data"]:
                    raise ValueError(f"同名许可文本内容不同：{license_name}")
                continue
            written_licenses[license_name] = supplemental["license_data"]
            destination.writestr(f"licenses/{license_name}", supplemental["license_data"])
        for overlay_name, overlay_data in color_emoji_overlays(supplementals):
            destination.writestr(f"system/fonts/{overlay_name}", overlay_data)
        destination.writestr(f"system/fonts/{name}", packaged)
        # 自造度量空壳随包走。配置的 sans-serif 族引用它，必须在包里。
        if carrier:
            destination.writestr(f"system/fonts/{CARRIER}", carrier)
        if cjk_font:
            destination.writestr(f"system/fonts/{cjk_file}", cjk_font)
        # 主字体取自母版时同样要带母版的 OFL：改名发布不改许可义务。
        # （早先这里只在 cjk_font 有内容时写，母版直通那条路就成了「发了改造版却不带许可」。）
        if cjk_font or primary_license:
            destination.writestr(f"licenses/{CJK_LICENSE_NAME}", CJK_LICENSE.read_bytes())
        #   配置引了本模块并不打包的 emoji 字件名。发行版必判；夹具的补充字体源是空的，
        #   拿它判只会误杀，故夹具跳过（该函数的正误由 emoji_config_refs 那项单独打）。
        if strict_emoji:
            _ours = {name} | {s_["filename"] for s_ in supplementals}
            if cjk_file:
                _ours.add(cjk_file)
            assert_emoji_refs(xml.decode("utf-8"), _ours)
        destination.writestr("font_fallback.xml", xml)
        destination.writestr("fonts-insert.xml", legacy)
        if coverage:
            destination.writestr("coverage.txt", coverage.encode("utf-8"))
        destination.writestr("module.prop", prop)
        for path in sorted((ROOT / "module").rglob("*")):
            if path.is_file() and path.name != "module.prop":
                destination.write(path, path.relative_to(ROOT / "module").as_posix())
        # 真机判据脚本全部随包走。2026-12-13 真机反馈 `cp .../tools/sf-fonts.sh` 报
        # No such file or directory：那时打包只收 `module/`，`tools/` 整个目录不进包，
        # 文档却让人去手机上拿。主人令「进吧」——全部 `.sh` 一起进，10 个脚本合计约 104 KB。
        # 只收 `.sh`：`.py` 是仓库侧工具（要 .venv、fontTools），手机上跑不了。
        for _probe_src in sorted((ROOT / "tools").glob("*.sh")):
            destination.writestr(f"tools/{_probe_src.name}", _probe_src.read_bytes())
        # 真机上要跑、而且只用标准库的 `.py` 也随包走。
        # 2026-12-13 主人按文档在 Termux 里跑 exp_family_order.py，报
        # `can't open file '/data/data/com.termux/files/home/tools/exp_family_order.py'`
        # ——tools/ 里的 .py 此前一个都不进包，文档却让人在手机上运行。
        # 入包条件写死一份清单：只收**纯标准库**的，依赖 fontTools 的仍留在仓库。
        for _probe_py in ("exp_family_order.py", "sanitize_log.py"):
            _src = ROOT / "tools" / _probe_py
            if _src.is_file():
                destination.writestr(f"tools/{_probe_py}", _src.read_bytes())
        destination.write(ROOT / "LICENSES.md", "LICENSES.md")
        if "LICENSES.md" in archive.namelist():  # 基础包归属说明，只取文本不取代码
            destination.writestr("licenses/MFGA-base-LICENSES.md", archive.read("LICENSES.md"))
        for item in destination.infolist():  # 文件属性以中央目录为准，不能带上私有 umask
            item.create_system = 3
            item.external_attr = (stat.S_IFREG | (0o755 if item.filename.endswith(".sh") else 0o644)) << 16
    with zipfile.ZipFile(output) as final:
        if final.testzip():
            raise ValueError("输出 zip 损坏")
        # 重名成员一律拒包。2026-12-13 真机复现：`--font X --passthrough-mother X` 时
        # X 被写两遍（19,976,088 与 19,976,172 字节，差 84 —— 一份过了 prune 一份没过），
        # 真机解包要人确认覆盖。这道闸放在**出包收尾**，所有路径都过它。
        _names = final.namelist()
        _retired = sorted(n for n in _names if RETIRED_FONT.casefold() in n.casefold())
        if _retired:
            raise ValueError(f"退役字体仍在产物成员中：{_retired[:3]}")
        _dup = sorted({n for n in _names if _names.count(n) > 1})
        if _dup:
            raise ValueError(f"包里有重名成员（解包会冲突）：{_dup[:3]}")


# ---------------------------------------------------------------- 投放配置里的 emoji 字件引用
#   设备就必须真的找得到那份文件；否则 Skia 加载失败、整族跳过 ⇒ 屏幕上整片豆腐。
DEVICE_EMOJI_FONTS = frozenset({
    "NotoColorEmoji.ttf",        # ColorOS/Android 自带彩色 emoji
    "NotoColorEmojiFlags.ttf",   # 同上，旗帜子集
    "NotoColorEmojiLegacy.ttf",  # 同上，老格式兜底
    "NotoColorEmoji1.ttf",
})


def color_emoji_overlays(supplementals: list[dict]) -> list[tuple[str, bytes]]:
    """浏览器只找 NotoColorEmoji.ttf。把 COLR 那份再写这个名字盖掉设备旧文件。"""
    target = NOTO_COLR_EMOJI_SOURCE["filename"]
    return [("NotoColorEmoji.ttf", item["data"])
            for item in supplementals if item["filename"] == target]


def emoji_refs_missing(xml_text: str, module_fonts) -> list[str]:
    """返回配置里引用、但既不在本模块打包清单、也不是设备自带名的 emoji 字件。"""
    allowed = set(module_fonts) | DEVICE_EMOJI_FONTS
    return sorted({m for m in re.findall(r"([A-Za-z0-9_.-]+\.(?:ttf|otf|ttc))", xml_text)
                   if ("Emoji" in m or "COLRv1" in m) and m not in allowed})


def assert_emoji_refs(xml_text: str, module_fonts) -> None:
    missing = emoji_refs_missing(xml_text, module_fonts)
    if missing:
        raise ValueError("投放的配置引用了本模块没打包、设备也没有的 emoji 字件"
                         "（覆盖掉设备那份之后会整片豆腐）：" + "、".join(missing))


# ---------------------------------------------------------------- 体积与引用闭合（2026-11-26 新增）

# 设备自带的字件名：引用这些名字不算「指不到东西」，因为它们不靠本模块提供。
# 这份名单是**声明**，不是读数：写进来的每一个名字都意味着「我断言这台设备上有它」。
DEVICE_PROVIDED_FONTS: frozenset[str] = frozenset({
    # 空壳/度量类：设备系统字体里一定有，且我们不打包它们的可见字形。
    #   data/fonts 里始终存在），ColorOS 17 真机 /system/fonts 下亦有。本包把它当度量空壳
    "Roboto-Regular.ttf",
})
# 语言区族（阿拉伯、天城、泰米尔…)引用的 Noto 系列：这些名字由 AOSP/ColorOS 系统字体提供，
# 我们既不打包也不该打包（打包会让包大数倍且与设备重复）。判据是「名字以 Noto 开头且落在
DEVICE_FALLBACK_PATTERN = re.compile(
    r"^(Noto[A-Za-z0-9]|DroidSansMono|CutiveMono|ComingSoon|DancingScript|CarroisGothicSC"
    r"|MiSansL3|MFGA|ZUno|Unicode1[678]"
    # 以下各组来自 2026-11-26 真机配置的实际引用：它们是设备/上游提供的符号与扩展区字件，
    # 我们既不打包也不该打包（打包会让包大数倍且与设备重复）。
    r"|ArchaicCuneiformNumerals|BraillePatterns|RobotoFlex|SatisarSharada"
    r"|SourceSansPro-|TH-Tshyn|TempSeal|Tibetan-|Unknown-symbol-supplement"
    r"|ZDigit-|PlangothicP[0-9]|P[0-9]+-Regular|Private-UseTest)"
)
# 体积上限：必要体积的一点五倍。必要体积 = 主字体 + 补充字库 + 配置脚本，实测约 30.9 MB。
# 这是**决定**不是读数（读数可被复算推翻，决定只能被重新决定），改它要写理由。
SIZE_LIMIT = int(46 * 1024 * 1024)


def size_report(entries: list[tuple[str, int]]) -> str:
    """体积构成的前五名，一行一条。构建输出里必须始终出现，不需要人去别处找。"""
    total = sum(n for _, n in entries)
    top = sorted(entries, key=lambda e: -e[1])[:5]
    lines = [f"体积构成：{len(entries)} 个成员、{total:,} 字节"]
    lines += [f"  {n:>12,}  {name}" for name, n in top]
    return "\n".join(lines)


def assert_refs_closed(xml_text: str, packaged: set[str]) -> None:
    """投放的配置引用的每个字件名，要么在包里，要么在 DEVICE_PROVIDED_FONTS 里。

    ★ 2026-11-26：这一条是本轮体积归因的直接产物。改前的判据只有一个方向
    「配置引用了就带」，缺了反向约束，于是把「因为不敢动所以原样不动」的引用连同
    它们的全部体积一起打进包（实测那一类多出一百多兆）。这条断言把「引用了就必须有」
    变成机器可查的不变量：不满足就构建失败，而不是静默出一个指不到东西的配置。
    """
    refs = {(node.text or "").strip() for node in ET.fromstring(xml_text).iter("font")}
    refs = {r for r in refs if r.endswith(FONT_SUFFIXES)}
    dangling = sorted(r for r in refs - packaged - DEVICE_PROVIDED_FONTS
                      if not DEVICE_FALLBACK_PATTERN.match(r))
    if dangling:
        raise ValueError(
            f"配置引用了 {len(dangling)} 个既不进包、也不在设备名单里的字件"
            f"（真机上这些字符会落空）：{dangling[:12]}")


def run_checks(only: str | None = None) -> None:
    import build_checks  # noqa: F401  导入即经 @check 把全部检查项登记进 CHECKS
    failed = 0
    selected = [fn for fn in CHECKS if only is None or fn.__name__ == only]
    if only is None:
        selected.sort(key=lambda fn: fn.__name__ == "dead_code")
    if only is not None and not selected:
        print(f"没有叫 {only} 的检查项；现有：{', '.join(fn.__name__ for fn in CHECKS)}")
        sys.exit(2)
    for fn in selected:
        try:
            fn()
            print(f"PASS {fn.__name__}")
        except Exception as error:  # noqa: BLE001
            failed += 1
            traceback.print_exc()
            print(f"FAIL {fn.__name__}: {error}")
    if failed:
        print(f"{failed} 个检查失败")
        sys.exit(1)
    print(f"{len(selected)} 项全部通过")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="跑内建自检：不下载、不打包")
    # 只跑指定的检查项。变异测试要一条一条验，全量一次 25 秒，五次就两分钟起步。
    parser.add_argument("--only", metavar="名字", help="只跑这一项检查（配合 --check）")
    parser.add_argument("--passthrough-mother", metavar="TTF",
                        help="母版直通：把这份 TTF 原样放进包（不改任何轮廓），只用于量基准")
    parser.add_argument("--module-id", metavar="ID",
                        help="改写模块 id（默认跟 module.prop，现行是 selffont；不要再写成 selffont-bench）")
    parser.add_argument("--base", help="基础包 ZIP：本地路径或 URL（默认下载并缓存）")
    parser.add_argument("--font", metavar="PATH|URL", help="主字体：本地文件或 URL（默认用内置来源）")
    parser.add_argument("--output", type=Path,
                        help="产物路径（默认跟版本走：build/selffont-<五段版本>.zip）")
    parser.add_argument("--query-ci", action="store_true",
                        help="用 gh api 比较最新有效产物的去号内容：未变化则跳过出包；变化时第四段递增、第五段取本次 GITHUB_RUN_NUMBER。"
                             "取不到号或哈希就报错停止，不编数；"
                             "不与 --build/--day/--date 混用")
    args = parser.parse_args()
    if args.check:
        run_checks(args.only)
        return 0
    try:
        build(base=args.base, font=args.font, output=args.output, query=args.query_ci,
              passthrough_mother=args.passthrough_mother, module_id=args.module_id)
    except NoContentChange as error:
        print(f"NO_CHANGE: {error}")
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
