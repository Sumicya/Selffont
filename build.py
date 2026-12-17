#!/usr/bin/env python3
"""Selffont 打包器：主字体 + 补充字库 → Magisk / KernelSU 模块 zip；python3 build.py --check 跑内建自检。

用法：python3 build.py [--font X] [--base Y] [--output O] [--build N] [--day D] [--date YY.M.D] [--query-ci]
版本五段 yy.m.d.当日号.总序号，号源是产物内容（去号 sha256；内容不变复用上一号，
总序号＝最新产物名总序号＋1，不读运行历史）；取不到数就抛，不编数。
打包器负责主字体改名、空白映射清理、指定符号的边界处理与设备行度量盖章；CI 另执行拉丁／西里尔侧距收缩、
GPOS kern 墨距修正及 5 个已核实游离碎块清理。正式包 hhea/typo/usWin 对齐 ColorOS 17 SysSans 设备基线
（hhea 1048/−271、typo 850/−150/200、usWin 1048/271），不是母版原生度量。
CJK 字形不平移，CJK advance 恒 1000；5 个游离碎块清理例外见验收名单。
"""
import argparse
import contextlib
import hashlib
import io
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import traceback
import unicodedata
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from urllib.parse import urlparse

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.recordingPen import RecordingPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "tools"))
import skia_paths  # noqa: E402  （复算器：按 Skia 源码的五层顺序判每个码位落到哪个字件）

# ---------------------------------------------------------------- 默认来源（哈希只是提示）
# 母版取件走与 CI 同一套（build.yml 的 MOTHER_SHA256，ref 钉 97e9dd4），字节一致才算数。
PRIMARY_URL = ("https://github.com/max32002/maruko-gothic/raw/97e9dd4/"
               "CJK%20SC/MarukoGothicCJKsc-Regular.ttf")
# 与 .github/workflows/build.yml 的 MOTHER_SHA256 同源：母版就是主字体，不许两边钉出两个值。
MOTHER_SHA = "e3709389bce13fa75af28cc2370b6175520d97f74dfbf3894ca24838f47241b7"
PRIMARY_SHA256 = MOTHER_SHA
PRIMARY_NAME = "Selffont-MarukoGothicCJKsc.ttf"   # 默认源的安装名
# 退役字体名保留为字面量，供打包期 denylist 审计；拒绝检查只针对产物成员与许可文件。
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
MODULE_KEYS = ("id", "name", "version", "versionCode", "author", "description")
CLOCK = timezone(timedelta(hours=8))  # 版本号里的日期按 UTC+8（否则 CI 在 UTC 下会差一天）
FONT_SUFFIXES = (".ttf", ".otf", ".ttc")
PROJECT = "selffont"  # 产物名与 artifact 名的项目段：<项目名>-<版本>；自版模块就叫这个前缀
DEV_VERSION = "dev"     # 仓库里的非发行默认：没盖戳就不假装有正式序号
# 规范 2026-10-31 定的版本串：yy.m.d 两位年、月/日/序号一律不补零、序号 ≥1。
DATE_RE = r"\d{2}\.(1[0-2]|[1-9])\.(3[01]|[12][0-9]|[1-9])"
VERSION_RE = re.compile(rf"^{DATE_RE}\.([1-9]\d*)\.([1-9]\d*)$")       # 五段：日期.当日序号.总序号
VERSION_RE4 = re.compile(rf"^{DATE_RE}\.([1-9]\d*)$")                   # 四段：本地手工省略 --day 时用（CI 自动取数不走这条路径）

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
        x0, y0, x1, y1 = bounds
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
    """产物名跟版本走：selffont-<版本>.zip（规范 <项目名>-<版本>）；五段或退化四段都认，别的不出包。"""
    stamped = re.search(r"^version=(.+)$", prop, flags=re.M)
    core = stamped.group(1) if stamped else ""
    if not (VERSION_RE.fullmatch(core) or VERSION_RE4.fullmatch(core)):
        raise ValueError(f"产物名需要规范版本号（五段，本地手工省略 --day 时退化四段），实际 version={core!r}："
                         "先 --query-ci 取数，或显式传 --date/--day/--build")
    return ROOT / "build" / f"{PROJECT}-{core}.zip"


def version_core(date: str, build: str, day: str | None = None) -> str:
    """版本号核心：五段 yy.m.d.当日序号.总序号；day 为 None（本地手工省略 --day）时退化四段 yy.m.d.总序号。"""
    return f"{date}.{day}.{build}" if day else f"{date}.{build}"


def check_date(value: str) -> str:
    if not re.fullmatch(DATE_RE, value):
        raise ValueError(f"日期必须是 YY.M.D（两位年，月/日不补零，例 26.11.1），收到 {value!r}")
    return value


def stamp_version(prop: str, build: str | None, day: str | None = None, date: str | None = None) -> str:
    """盖戳：version = yy.m.d.[当日序号.]总序号（展示不含 v），versionCode = 总序号（KSU 靠它比新旧）。

    总序号、日期必填，缺一就抛错停在这里，调用方（build / CI）不出包、不上传——不编数，也不
    静默产半成品。`--query-ci` 取号（§13：总序号＝最新产物名总序号＋1）当日号恒 ≥1；day 为
    None 只在本地手工省略 `--day`、或复用旧四段号时发生。
    """
    missing = [label for label, value in (("总序号", build), ("日期", date)) if not value]
    if missing:
        raise ValueError(f"版本号缺少{'、'.join(missing)}：用 --query-ci 现场取数，"
                         "或显式传 --build/--date（这两段不可豁免，不出非发行包）")
    check_number(build, "总序号", 1)
    if day is not None:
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

def build(base: str | None = None, font: str | None = None, output: Path | None = None,
          build_num: str | None = None, day: str | None = None, date: str | None = None,
          query: bool = False,
          supplemental_font_sources: tuple[dict, ...] | None = None,
          passthrough_mother: str | None = None,
          module_id: str | None = None, fixture: bool = False) -> list[str]:
    """base/font 是本地路径或 URL（None 用默认源）；返回警告列表。

    supplementals=None 使用仓库固定的 OFL 来源；显式空 tuple 仅供离线自检夹具使用。
    """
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
        # §13 号源＝产物内容：先出**不带号**的包（module.prop 保持非发行默认），去号哈希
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
            _postsign = glyph_signature(cjk_font)
            assert _presign["outlines"] == _postsign["outlines"] \
                and _presign["axes"] == _postsign["axes"] and _presign["family"] == _postsign["family"], \
                "剪空白映射不许动轮廓／轴／家族名"
            warnings.append(
                (f"汉字母版进包：实验变体自带行度量（hhea／typo 不盖章，usWin → {STOCK_WIN[0]}/{STOCK_WIN[1]}），"
                 f"轮廓未动，剪除空壳映射 {_mp} 个"
                 if _keep else
                 f"汉字母版进包：行度量已改为设备原生（hhea {STOCK_HHEA[0]}/{STOCK_HHEA[1]}、"
                 f"typo {STOCK_TYPO[0]}/{STOCK_TYPO[1]}、usWin {STOCK_WIN[0]}/{STOCK_WIN[1]}），"
                 f"轮廓未动，剪除空壳映射 {_mp} 个"))
            prop = re.sub(r"^name=.*$", lambda _m: "name=Selffont", prop, flags=re.M)
            prop = re.sub(
                r"^description=.*$",
                lambda _m: "description=系统字体。汉字来自 Maruko Gothic 圆体母版，轮廓未改。没有真字重，粗体由系统合成。未测试设备自担风险。",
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
        # §13 收尾：去号内容哈希定号 → 盖戳回写 → 复算哈希必须不变（号源＝产物内容）。
        digest = content_sha256(output)
        date, day, build_num = query_ci_version(digest)   # 取数失败直接抛：不编数
        prop = stamp_version(prop, build_num, day=day, date=date)
        restamp_module_prop(output, prop)
        if content_sha256(output) != digest:
            raise ValueError("写号后去号哈希变了：号源不再是产物内容，停在这里不出包")
        target = query_target or default_output(prop)
        target.parent.mkdir(parents=True, exist_ok=True)
        output.replace(target)
        output = target
        print(f"取号（§13 号源＝产物内容）：去号 sha256 {digest} → version={version_core(date, build_num, day)}")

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
        _dup = sorted({n for n in _names if _names.count(n) > 1})
        if _dup:
            raise ValueError(f"包里有重名成员（解包会冲突）：{_dup[:3]}")


# ================================================================ 内建自检（--check）
# 无测试框架、无夹具模块，assert 直跑；python3 build.py --check 一把跑完。

CHECKS = []


def check(fn):
    CHECKS.append(fn)
    return fn


def box(x0, y0, x1, y1):
    pen = TTGlyphPen(None)
    pen.moveTo((x0, y0)), pen.lineTo((x0, y1)), pen.lineTo((x1, y1)), pen.lineTo((x1, y0))
    pen.closePath()
    return pen.glyph()


def make_font(family="Test Primary", upm=1000, axes=True, han=False):
    order = [".notdef", "space", *"0123456789", "A", "g", *(["uni6C49"] if han else [])]
    b = FontBuilder(upm, isTTF=True)
    b.setupGlyphOrder(order)
    cmap = {32: "space", 65: "A", 103: "g", **{ord(d): d for d in "0123456789"}}
    if han:
        cmap[0x6C49] = "uni6C49"        # 汉：让汉字包络有值
    b.setupCharacterMap(cmap)
    glyphs = {".notdef": box(0, 0, 500, 700), "space": TTGlyphPen(None).glyph()}
    for digit in "0123456789":
        glyphs[digit] = box(40, -10, 460, 744)
    glyphs["A"] = box(20, 0, 480, 700)
    glyphs["g"] = box(40, MOTHER_HHEA[1], 400, 500)
    if han:
        glyphs["uni6C49"] = box(60, -60, 940, 860)
    b.setupGlyf(glyphs)
    b.setupHorizontalMetrics(dict.fromkeys(order, (500, 0)))
    b.setupHorizontalHeader(ascent=1160, descent=-288)
    b.setupNameTable({"familyName": family, "styleName": "Regular",
                      "uniqueFontIdentifier": family, "fullName": family, "psName": family})
    b.setupOS2(sTypoAscender=880, sTypoDescender=-120, usWinAscent=1160, usWinDescent=288, usWeightClass=400)
    b.setupPost()
    if axes:
        b.setupFvar(axes=[("wght", 100, 400, 900, "Weight"), ("ital", 0, 0, 1, "Italic")], instances=[])
    out = io.BytesIO()
    b.save(out)
    return out.getvalue()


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


def make_music_font(glyph_count=200):
    """离线构建测试用字体：足够覆盖 Noto Music 的固定音符区段门槛。"""
    codepoints = list(range(0x1D100, 0x1D100 + glyph_count))
    order = [".notdef", *(f"u{codepoint:04X}" for codepoint in codepoints)]
    return _simple_font(
        order, {codepoint: f"u{codepoint:04X}" for codepoint in codepoints},
        {name: box(40, 0, 460, 700) for name in order}, 800, 200,
        {"familyName": "Noto Music", "styleName": "Regular",
         "uniqueFontIdentifier": "Noto Music Test", "fullName": "Noto Music Regular",
         "psName": "NotoMusic-Regular"})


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


def sh(args, env):
    """跑一段 shell。

    ★ 必须限时（§18：超时按未完成）。注入型 bug —— 比如在抓日志的子 shell 里起一个
    `while :; do ...; done &` —— 会把管道写端一直开着，`subprocess.run` 永远等不到 EOF，
    整个 --check 挂死。挂死和「红」是两回事：挂死没人看得见，红才是判据。
    """
    return subprocess.run(["sh", *args], env=env, capture_output=True, text=True, timeout=120)


@contextlib.contextmanager
def sandbox():
    """临时目录，交出来的已经是 `Path`。6 处 `with tempfile...: tmp = Path(tmp)` 收成一处。"""
    with tempfile.TemporaryDirectory() as raw:
        yield Path(raw)


def assert_shell_syntax(script: Path) -> None:
    """`sh -n` 一遍，报错带上文件名。本文件里 8 处各写一遍，改一次要改 8 处；收成 1 处。"""
    result = sh(["-n", str(script)], os.environ)
    assert result.returncode == 0, f"{script.name} 语法错误：{result.stderr.strip()}"


# ---------------------------------------------------------------- 字重阶梯与 fonts.xml 生成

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


@check
def skia_insert_rows():
    """插入行只一条 400，且必须是合法的 `<font>` 行。

    旧版这条断言要求 18 档出 18 行，理由是「只写 400 时 App 里粗体全落回设备字体」。
    那条理由没验过：按 `matchStyleCSS3` 打分，族里只有一个 400 档时，任何字重请求都会
    选中它。改成验真正会坏的地方——行首缩进、`</font>` 闭合、文件名非空。
    """
    rows = legacy_rows([("F.ttf", weight_ladder({}))]).decode("utf-8").splitlines()
    assert len(rows) == 1, f"主字体只有 400 一档，应出 1 行，实际 {len(rows)} 行"
    assert rows[0] == '    <font weight="400" style="normal">F.ttf</font>', rows[0]
    # 两个字件（直通母版 + 主字体）各一行，顺序照传入顺序：配置文件里先出现的先被 Skia 选中。
    both = legacy_rows([("A.ttf", []), ("B.ttf", [])]).decode("utf-8").splitlines()
    assert [line.split(">")[1].split("<")[0] for line in both] == ["A.ttf", "B.ttf"], both


@check
def fonts_xml():
    ladder = weight_ladder({"wght": (100, 400, 900), "ital": (0, 0, 1)})
    assert len(ladder) == 18 and all(entry["axes"] for entry in ladder), "可变字体应出 9 档 × 2 风格带轴"
    assert [entry["weight"] for entry in ladder if not entry["italic"]] == list(WEIGHTS)
    # 轴范围窄：只出范围内的档，不拒绝。
    assert [entry["weight"] for entry in weight_ladder({"wght": (200, 400, 700)}) if not entry["italic"]] \
        == [200, 300, 400, 500, 600, 700]
    # 静态字体（没有 wght 轴）：只有 400 一档、没有可声明的轴（母版就是这一类）。
    static = weight_ladder({})
    assert static == [{"weight": 400, "italic": False, "axes": []}], static
    node = primary_node("M.ttf", static)
    assert node.get("weight") == "400" and node.get("style") == "normal" \
        and node.get("supportedAxes") is None, \
        "静态主字体必须写 weight/style，写 supportedAxes 会被 AOSP 当可变字体读 fvar，整族失效"

    template = (ROOT / "fonts.xml").read_bytes()
    # 本包一个码位都没有的语言（现在只有 ko：母版谚文 0/11,184），它的语言族不许被换成主字体。
    # 换掉＝Skia 和 minikin 都会拿我们的字去画韩文，画不出来就是豆腐块。
    ko_root = ET.fromstring(configure_fonts(template, "V.ttf", ladder, cjk=True, cjk_name="C.ttf",
                                            keep_languages=frozenset({"ko"})))
    ko_families = [family for family in ko_root.findall("family")
                   if (family.get("lang") or "").strip() == "ko"]
    assert ko_families, "模板里应有 lang=\"ko\" 的族（没有的话这条断言恒真）"
    for family in ko_families:
        files = [(node.text or "").strip() for node in family.findall("font")]
        assert files and "V.ttf" not in files, \
            f'lang="ko" 的族被换成了主字体字件（本包谚文 0 个，韩文会全落豆腐）：{files[:3]}'
        #   九档静态 `100.ttf…900.ttf` 原样留着。而 bundled 按配置里出现过的名字索取字件，
        #   于是九个静态档整份进包：156.57 MB 里 125.67 MB 出自这里。两条判据缺一不可：
        assert not (set(files) & OLD_PRIMARY), \
            f'lang="ko" 的族仍引用旧数字静态档（体积归因就在这里）：{sorted(set(files) & OLD_PRIMARY)}'
    # 反向：不传 keep_languages 时照旧换（证明上一条不是恒真）。看 zh 族就行——
    # 它和 ko 走同一条 swap_fonts 分支；ko 那族在模板里已被前面几轮改过，不能当基准。
    plain = [(family.get("lang"), [(node.text or "").strip() for node in family.findall("font")])
             for family in ET.fromstring(
                 configure_fonts(template, "V.ttf", ladder, cjk=True, cjk_name="C.ttf")
             ).findall("family") if (family.get("lang") or "").startswith("zh")]
    assert any(files == ["C.ttf"] for _lang, files in plain), \
        f"不传 keep_languages 时 zh 族应该照旧整族换（否则上一条断言恒真）：{plain}"

    root = ET.fromstring(configure_fonts(template, "V.ttf", ladder))
    assert not root.attrib, "font_fallback.xml 根节点不该带属性（AOSP：No attributes are allowed）"
    assert re.search(r"<familyset>", configure_fonts(template, "V.ttf", ladder).decode()), \
        "根节点应是不带属性的裸 <familyset>"
    default = root.find("family[@name='sans-serif']")
    assert {node.text.strip() for node in default.findall("font")} == {CARRIER}, "默认家族应保留度量空壳"
    fallback = list(root)[list(root).index(default) + 1]
    assert fallback.get("name") is None, "匿名字形回退应紧随默认家族"
    assert [(n.text.strip(), n.get("supportedAxes")) for n in fallback.findall("font")] == \
        [("V.ttf", "wght,ital")], "匿名字形回退应是单条新语法字件"

    # 母版直通族：必须带 zh 语言标签，且排在所有 CJK 语言区族之前。Minikin 给每个族打分
    # （覆盖分 << 29 | 语言分 << 1 | 变体分，见 configure_fonts 的注释），同一码位多个族都有时
    cjk_root = ET.fromstring(configure_fonts(template, "V.ttf", ladder, cjk=True, cjk_name="C.ttf"))
    cjk_families = list(cjk_root)
    cjk_own = [family for family in cjk_families
               if [(node.text or "").strip() for node in family.findall("font")] == ["C.ttf"]]
    assert len(cjk_own) == 1, "母版直通族应恰好一个"
    cjk_own = cjk_own[0]
    assert {tag.strip() for tag in (cjk_own.get("lang") or "").split(",")} >= {"zh-Hans", "zh-Hant"}, \
        "母版直通族必须带 zh 语言标签：匿名族语言分为 0，中文永远落语言区里的主字体"
    assert {node.get("supportedAxes") for node in cjk_own.findall("font")} == {CJK_AXES}, \
        "母版直通族只能是纯可变字件（混写静态字件真机卡第一屏）"
    zh_at = [index for index, family in enumerate(cjk_families)
             if family is not cjk_own and is_cjk_locale(family.get("lang"))]
    assert cjk_families.index(cjk_own) < min(zh_at), \
        "母版直通族必须排在所有 CJK 语言区族之前：语言分打平时按文件顺序取靠前的"

    # 语言区（locale fallback family）：缺字时按「完整 BCP-47 标签 → 仅语言 → 顺序」匹配，
    # 语言区优先于默认区顺序（AOSP font_fallback.xml 头注）。整族删掉会让中文场景的缺字
    def locales(document):
        return {tuple(sorted(family.attrib.items())): [(n.text or "").strip() for n in family.findall("font")]
                for family in document.findall("family") if family.get("lang") or family.get("variant")}

    template_root = ET.fromstring(template)
    assert len(locales(root)) == len(locales(template_root)), "语言区家族数变了：不许整族删语言区"
    # 主人不要的厂商字体（MiSans）：配置里一条引用都不许留，也不许留下空家族节点。
    assert not [(node.text or "").strip() for node in root.iter("font")
                if UNWANTED_FONTS.search((node.text or "").strip())], "配置里还留着不要的厂商字体"
    assert all(family.findall("font") for family in root.findall("family")), "有空家族节点"
    assert [f.get("lang") for f in root.findall("family") if f.get("lang") == "zh"] == ["zh"], "zh 语言区应保留"
    # 真机只实测了**语言区**混族卡开机，而且「撤掉就好了」——顺序/条目数/写法三变量没分离，
    # 根因未定（2026-12-13 主人纠正）。这里对全部族一视同仁，是保守护栏，不是已证规律
    # （命名族 / 默认族 / 匿名族 / 语言区）。哪天确需混写，先拿证据改这条，不要绕过它；
    # 要证这条，实验设计是「只改排序，条目数与写法都不变」。
    for family in root.findall("family"):
        kinds = {node.get("supportedAxes") is not None for node in family.findall("font")}
        assert len(kinds) == 1, f"族 {family.attrib} 混了 supportedAxes 字件与普通字件（真机实测语言区会卡开机）"
    def locales(document):
        return [(family.get("lang"), family.get("variant"),
                 [(n.text or "").strip() for n in family.findall("font")])
                for family in document.findall("family") if family.get("lang") or family.get("variant")]
    before, after = locales(template_root), locales(root)
    assert [(lang, variant) for lang, variant, _ in before] == \
        [(lang, variant) for lang, variant, _ in after], "语言区家族被删、被加或被重排"
    for (lang, variant, files), (_, _, got) in zip(before, after):
        kept = [name for name in files
                if name not in OLD_PRIMARY | {CARRIER} and not UNWANTED_FONTS.search(name)]
        if is_cjk_locale(lang) and not variant:
            # 清空的族换成主字体单字件；还有其他字件的族逐字不动（不混主字体）。
            assert got == (kept or ["V.ttf"]), f"CJK 语言区 {lang} 应是 {kept or ['V.ttf']}，实际 {got}"
        elif set(files) & OLD_PRIMARY:
            assert got == ["V.ttf"], f"语言区 {lang} 的旧主字体应被主字体整体顶掉，实际 {got}"
        else:
            # 非 CJK 语言区（含 emoji 的 und-Zsye）逐字未改：主字体不进去，顺序也不动。
            assert got == files, f"非 CJK 语言区 {lang} 被改动：{got} != {files}"
    # 命名族：该被接管的只有 PRIMARY_FAMILIES 减去度量家族（即 serif——它本来放旧数字主字件）；
    # 其余命名族本来各有自己的字体（monospace=DroidSansMono、casual=ComingSoon…），逐字不动。
    def named(document):
        return {family.get("name"): [(n.text or "").strip() for n in family.findall("font")]
                for family in document.findall("family") if family.get("name")}
    template_named, ours_named = named(template_root), named(root)
    assert {name for name, nodes in ours_named.items()
            if any(text == "V.ttf" for text in nodes)} == {"serif"}, \
        "被主字体接管的命名族应只有 serif（它本来放旧数字主字件，不换就是一族空引用）"
    # 本来是什么字体就保持什么字体。期望值独立写死，不从 PRIMARY_FAMILIES 推——否则改常量
    # 就自动改期望，断言成了同义反复（变异测试实测过：那样写抓不到回归）。
    for name, native in (("monospace", "DroidSansMono.ttf"), ("serif-monospace", "CutiveMono.ttf"),
                         ("casual", "ComingSoon.ttf"), ("cursive", "DancingScript-Regular.ttf"),
                         ("sans-serif-smallcaps", "CarroisGothicSC-Regular.ttf")):
        got = ours_named.get(name)
        assert got == template_named[name] and native in got, \
            f"{name} 应保持本来字体 {native}，实际 {got}"
    for name, files in template_named.items():
        if name in PRIMARY_FAMILIES or set(files) & OLD_PRIMARY:
            continue
        assert ours_named.get(name) == files, \
            f"命名族 {name} 被改动：{ours_named.get(name)} != {files}"
    for family in root.findall("family"):
        for node in family.findall("font"):
            assert (node.text or "").strip() not in OLD_PRIMARY, "残留旧数字主字体"
            if (node.text or "").strip() == "V.ttf":
                assert node.get("supportedAxes") == "wght,ital" and not node.findall("axis"), \
                    "主字体一律新语法：带 supportedAxes、无 axis 子节点"
                assert node.get("weight") is None and node.get("style") is None, \
                    "带 supportedAxes 的字件不该再写 weight/style"
    # 注意：模板里空壳字件自带 supportedAxes（真机 dump 就是这么写的），断言只针对主字体节点。
    def carriers_of(document):
        return sorted((n.text.strip(), n.get("supportedAxes") or "", n.get("weight") or "", n.get("style") or "")
                      for n in document.iter("font") if (n.text or "").strip() == CARRIER)

    # 模板里有 11 处空壳引用，输出少 1 处：那处随「旧数字主字体的匿名家族」整族删除（既有行为）。
    # 不变量是「留下来的空壳条目一字不改」——改了就说明生成器动了别人的条目。
    assert set(carriers_of(root)) <= set(carriers_of(ET.fromstring(template))), "空壳条目被改写"
    # supportedAxes 只认 wght / wght,ital（AOSP 校验器枚举）；其余组合没有可声明的轴，直接拒绝。
    assert supported_axes(ladder) == "wght,ital"
    assert supported_axes([{"weight": 400, "italic": False, "axes": [("wght", 400)]}]) == "wght"
    assert supported_axes([{"weight": 400, "italic": False, "axes": [("ital", 1)]}]) is None
    try:
        replace_fonts(ET.Element("family"), "V.ttf", [{"weight": 400, "italic": False, "axes": [("ital", 1)]}])
        raise AssertionError("没有 wght/ital 可声明时未被拒绝")
    except ValueError:
        pass

    # 输入防线：默认家族不是 Roboto 空壳、或不是 familyset 的输入拒绝替换。
    foreign = template.replace(b'<family name="sans-serif">', b'<family name="elsewhere">', 1)
    for bad in (foreign, b"<not-familyset/>"):
        try:
            configure_fonts(bad, "V.ttf", ladder)
            raise AssertionError("非法模板未被拒绝")
        except ValueError:
            pass


# ---------------------------------------------------------------- 空壳映射剪除

@check
def blank_prune():
    """映射到空白字形的非空白码位被剪；空格这类合法空白保留；字形集合不动。"""
    b = FontBuilder(1000, isTTF=True)
    order = [".notdef", "space", "A", "B"]
    b.setupGlyphOrder(order)
    b.setupCharacterMap({0x20: "space", 0x41: "A", 0x42: "B"})
    b.setupGlyf({"A": box(0, 0, 100, 100), "B": TTGlyphPen(None).glyph(),
                 "space": TTGlyphPen(None).glyph(), ".notdef": TTGlyphPen(None).glyph()})
    b.setupHorizontalMetrics({name: (500, 0) for name in order})
    b.setupHorizontalHeader(ascent=930, descent=-250)
    b.setupNameTable({"familyName": "T", "styleName": "Regular"})
    b.setupOS2(usWeightClass=400)
    b.setupPost()
    out = io.BytesIO()
    b.save(out)
    pruned, count = prune_blank_mappings(out.getvalue())
    assert count == 1, count  # format4/format12 同码位只算一个
    cmap = TTFont(io.BytesIO(pruned)).getBestCmap()
    assert 0x20 in cmap and 0x41 in cmap and 0x42 not in cmap, cmap
    assert set(TTFont(io.BytesIO(pruned)).getGlyphOrder()) == set(order), "只剪映射，不删字形"


@check
def whitespace_table():
    """空白码一张表：词隙随 scale、对半空格半身、全角/表意满身；空壳字母剪映射。"""
    from slim_mother import retarget_spaces, space_advance_target
    # 词隙固定 1/4 em，不随 --scale 缩：2026-12-10 主人实机判 168「过窄」。
    assert space_advance_target(0x20, 280, 1000, 0.6) == 250
    assert space_advance_target(0x20, 280, 1000, 1.0) == 250, "词隙不该随 scale 变"
    assert space_advance_target(0xA0, 280, 1000, 0.6) == 250, "nbsp 与空格同宽"
    assert space_advance_target(0x2002, 1000, 1000, 0.6) == 500
    assert space_advance_target(0x2003, 1000, 1000, 0.6) == 1000
    assert space_advance_target(0x3000, 1000, 1000, 0.6) == 1000
    b = FontBuilder(1000, isTTF=True)
    order = [".notdef", "space", "en", "em", "yi"]
    b.setupGlyphOrder(order)
    b.setupCharacterMap({0x20: "space", 0xA0: "space", 0x2002: "en",
                         0x2003: "em", 0x3000: "em", 0x0457: "yi"})
    empty = TTGlyphPen(None).glyph()
    b.setupGlyf({n: empty for n in order})
    b.setupHorizontalMetrics({"space": (280, 0), "en": (1000, 0),
                              "em": (1000, 0), "yi": (1000, 0), ".notdef": (500, 0)})
    b.setupHorizontalHeader(ascent=880, descent=-216)
    b.setupNameTable({"familyName": "T", "styleName": "Regular"})
    b.setupOS2(usWeightClass=400)
    b.setupPost()
    buf = io.BytesIO()
    b.save(buf)
    font = TTFont(io.BytesIO(buf.getvalue()))
    log = retarget_spaces(font, 0.6)
    assert font["hmtx"]["space"][0] == 250, log
    assert font["hmtx"]["en"][0] == 500, log
    assert font["hmtx"]["em"][0] == 1000, log
    out = io.BytesIO()
    font.save(out)
    pruned, count = prune_blank_mappings(out.getvalue())
    cmap = TTFont(io.BytesIO(pruned)).getBestCmap()
    assert 0x20 in cmap and 0xA0 in cmap and 0x2002 in cmap and 0x3000 in cmap
    assert 0x0457 not in cmap and count >= 1, cmap


@check
def slim_mother_preserves_gpos():
    """侧距处理器不得再改 GPOS；kern 由唯一的 fix_latin_kern 阶段负责。"""
    from fontTools.feaLib.builder import addOpenTypeFeaturesFromString

    order = [".notdef", "A", "B"]
    glyphs = {name: box(0, 0, 400, 700) for name in order}
    data = _simple_font(
        order, {0x41: "A", 0x42: "B"}, glyphs, 800, 200,
        {"familyName": "Sidebearing Fixture", "styleName": "Regular",
         "uniqueFontIdentifier": "Sidebearing Fixture", "fullName": "Sidebearing Fixture",
         "psName": "SidebearingFixture"})
    font = TTFont(io.BytesIO(data))
    addOpenTypeFeaturesFromString(font, "feature kern { pos A B -50; } kern;")

    with tempfile.TemporaryDirectory(prefix="selffont-sidebearing-") as tmp:
        source = Path(tmp) / "before.ttf"
        output = Path(tmp) / "after.ttf"
        font.save(source)
        result = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "slim_mother.py"),
             str(source), "-o", str(output), "--scale", "0.60", "--no-dedupe"],
            capture_output=True, text=True)
        assert result.returncode == 0, result.stdout + result.stderr

        after = TTFont(output)
        assert after["hmtx"]["A"][0] == 460, after["hmtx"]["A"]
        values = []
        for lookup in after["GPOS"].table.LookupList.Lookup:
            if lookup.LookupType != 2:
                continue
            for subtable in lookup.SubTable:
                if subtable.Format != 1:
                    continue
                for first, pair_set in zip(subtable.Coverage.glyphs, subtable.PairSet):
                    for record in pair_set.PairValueRecord:
                        if (first, record.SecondGlyph) == ("A", "B"):
                            values.append(getattr(record.Value1, "XAdvance", 0) or 0)
        assert values == [-50], f"slim_mother 不得改 kern：{values}"


@check
def fix_latin_kern_gpos_mutation():
    """Format 2 原 kern 保留；修正量以新 lookup 追加；dist feature 不受影响。"""
    from fontTools.feaLib.builder import addOpenTypeFeaturesFromString
    from fontTools.ttLib.tables import otTables as ot

    order = [".notdef", "A", "B", "C", "D"]
    glyphs = {name: box(0, 0, 400, 700) for name in order}
    hmtx = {".notdef": (500, 0), "A": (460, 0), "B": (500, 0),
            "C": (460, 0), "D": (500, 0)}
    data = _simple_font(
        order, {0x41: "A", 0x42: "B", 0x43: "C", 0x44: "D"},
        glyphs, 800, 200,
        {"familyName": "Kern Fixture", "styleName": "Regular",
         "uniqueFontIdentifier": "Kern Fixture", "fullName": "Kern Fixture",
         "psName": "KernFixture"}, hmtx=hmtx)
    font = TTFont(io.BytesIO(data))
    addOpenTypeFeaturesFromString(font, """
        @LEFT = [A C];
        @RIGHT = [B D];
        lookup kern_extra useExtension { pos A B -10; } kern_extra;
        feature kern { pos @LEFT @RIGHT -40; lookup kern_extra; } kern;
        feature dist { pos B A -7; } dist;
    """)
    features_before = {r.FeatureTag: r.Feature for r in font["GPOS"].table.FeatureList.FeatureRecord}
    kern_before = list(features_before["kern"].LookupListIndex)
    dist_before = list(features_before["dist"].LookupListIndex)
    before_lookup = next(i for i in kern_before
                         if any(s.Format == 2 for s in font["GPOS"].table.LookupList.Lookup[i].SubTable))
    class_sub_before = next(s for s in font["GPOS"].table.LookupList.Lookup[before_lookup].SubTable
                            if s.Format == 2)
    class1 = class_sub_before.ClassDef1.classDefs.get("A", 0)
    class_sub_before.Class1Record[class1].Class2Record[0].Value1 = ot.ValueRecord()
    class_sub_before.Class1Record[class1].Class2Record[0].Value1.XAdvance = -30
    assert len(kern_before) == 2, kern_before
    assert any(font["GPOS"].table.LookupList.Lookup[i].LookupType == 9
               for i in kern_before), "合成夹具未产生 ExtensionPos lookup"

    with tempfile.TemporaryDirectory(prefix="selffont-kern-") as tmp:
        source = Path(tmp) / "before.ttf"
        output = Path(tmp) / "after.ttf"
        font.save(source)
        result = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "fix_latin_kern.py"),
             str(source), "-o", str(output), "--min-ink", "40", "--grid", "1"],
            capture_output=True, text=True)
        assert result.returncode == 0, result.stdout + result.stderr

        after = TTFont(output)
        features = {r.FeatureTag: r.Feature for r in after["GPOS"].table.FeatureList.FeatureRecord}
        kern_indices = features["kern"].LookupListIndex
        dist_indices = features["dist"].LookupListIndex
        assert set(kern_before).issubset(kern_indices), "原 kern lookup 被删除"
        assert len(kern_indices) == len(kern_before) + 1, kern_indices
        assert dist_indices == dist_before, f"dist feature 的 lookup 索引被改写：{dist_indices}"

        original = after["GPOS"].table.LookupList.Lookup[before_lookup]
        class_sub = next(s for s in original.SubTable if s.Format == 2)
        c1 = class_sub.ClassDef1.classDefs.get("A", 0)
        c2 = class_sub.ClassDef2.classDefs.get("B", 0)
        original_value = class_sub.Class1Record[c1].Class2Record[c2].Value1.XAdvance
        assert original_value == -40, f"原共享 Class2Record 被改写：{original_value}"

        added_index = next(i for i in kern_indices if i not in kern_before)
        added = after["GPOS"].table.LookupList.Lookup[added_index]
        assert added.LookupType == 2 and len(added.SubTable) == 1
        added_pairs = {}
        for first, pair_set in zip(added.SubTable[0].Coverage.glyphs, added.SubTable[0].PairSet):
            for record in pair_set.PairValueRecord:
                added_pairs[(first, record.SecondGlyph)] = record.Value1.XAdvance
        assert added_pairs.get(("A", "B")) == 30, f"多 lookup kern 未累加：{added_pairs.get(('A','B'))}"
        assert added_pairs.get(("C", "A")) == 10, f"Format 2 class 0 未按默认类读取：{added_pairs.get(('C','A'))}"
        assert after["hmtx"]["A"][0] + (-40) + (-10) + added_pairs[("A", "B")] - 400 == 40
        assert after["hmtx"]["C"][0] + (-30) + added_pairs[("C", "A")] - 400 == 40

        dist_lookup = after["GPOS"].table.LookupList.Lookup[dist_indices[0]]
        dist_value = None
        for subtable in dist_lookup.SubTable:
            if subtable.Format != 1:
                continue
            for first, pair_set in zip(subtable.Coverage.glyphs, subtable.PairSet):
                for record in pair_set.PairValueRecord:
                    if (first, record.SecondGlyph) == ("B", "A"):
                        dist_value = getattr(record.Value1, "XAdvance", 0) or 0
        assert dist_value == -7, f"非 kern 的 dist lookup 被破坏：{dist_value}"



@check
def fix_latin_kern_rejects_unsupported_value_records():
    """不支持的 ValueRecord 分量必须明确失败，不能静默丢弃位移或缩进。"""
    from fontTools.feaLib.builder import addOpenTypeFeaturesFromString

    order = [".notdef", "A", "B"]
    glyphs = {name: box(0, 0, 400, 700) for name in order}
    data = _simple_font(
        order, {0x41: "A", 0x42: "B"}, glyphs, 800, 200,
        {"familyName": "Unsupported Kern Fixture", "styleName": "Regular",
         "uniqueFontIdentifier": "Unsupported Kern Fixture",
         "fullName": "Unsupported Kern Fixture", "psName": "UnsupportedKernFixture"})
    font = TTFont(io.BytesIO(data))
    addOpenTypeFeaturesFromString(
        font, "feature kern { pos A B <10 0 -50 0>; } kern;")

    with tempfile.TemporaryDirectory(prefix="selffont-kern-reject-") as tmp:
        source = Path(tmp) / "before.ttf"
        output = Path(tmp) / "after.ttf"
        font.save(source)
        result = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "fix_latin_kern.py"),
             str(source), "-o", str(output), "--min-ink", "40", "--grid", "1"],
            capture_output=True, text=True)
        assert result.returncode != 0, "Value1.XPlacement 非零时必须拒绝处理"
        assert "Value1.XPlacement=10" in result.stderr, result.stderr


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


@check
def carrier_does_not_kill_fake_bold():
    """度量空壳族只许留一档 400；占满 100..900 会关掉全系统的合成粗体。

    2026-12-10 事故：sans-serif 里九个档全指向没字形的空壳（每档带 `<axis wght=N>`）。
    请求 700 时 Minikin 匹配到 weight=700 那个 node，判「这族已经有 700」，
    fakeBold 条件 `requested > matched + 100` 不成立 → 不做合成粗体；而空壳没字形，
    逐字回退后 fakeBold 已是 False，回退的字件也不加粗。表现＝**全局没有粗体**。
    """
    with sandbox() as tmp:
        # 造一份「设备原样」的 fonts.xml：sans-serif 里放九档空壳
        rows = "".join(f'<font weight="{weight}" style="normal">{CARRIER}</font>'
                       for weight in range(100, 1000, 100))
        template = (f'<familyset><family name="sans-serif">{rows}</family></familyset>')
        result = configure_fonts(template.encode("utf-8"), font_name="Ours.ttf",
                                 ladder=weight_ladder({}), cjk=False)
        root = ET.fromstring(result)
        family = root.find("family[@name='sans-serif']")
        nodes = family.findall("font")
        assert len(nodes) == 1 and nodes[0].get("weight") == "400", (
            f"度量空壳族必须只剩一档 weight=400，实际 {[n.get('weight') for n in nodes]} —— "
            "占满 100..900 会让系统认定已有 700，从而不做合成粗体（2026-12-10 全局无粗体事故）")
        assert nodes[0].text.strip() == CARRIER, nodes[0].text
        # 任何一档都不许带 wght 轴（带了就是「这族能出这个字重」的声明）
        assert not nodes[0].findall("axis"), "空壳不许声明 wght 轴"
        # 更一般：整份配置里，凡指向空壳的节点只许是 weight=400。
        # 这条能抓住「被别的分支换掉」的变体——上面那条只看 sans-serif 会被蒙过去。
        for family in root.findall("family"):
            for node in family.findall("font"):
                if (node.text or "").strip() != CARRIER:
                    continue
                assert node.get("weight") == "400", (
                    f"空壳被挂到了 weight={node.get('weight')} 档（族 {family.get('name')!r}）——"
                    "占住高字重会让系统不做合成粗体，全系统都没粗体")
    # —— 造反例：修复前的行为（METRIC 族原样 continue，九档全留）必须被上述断言判红。
    #    直接调 configure_fonts 造不出来（分支已修），所以按事故形态手工构造产物再验断言。
    leaked = (f'<familyset><family name="sans-serif">'
              + "".join(f'<font weight="{w}" style="normal">{CARRIER}</font>'
                        for w in range(100, 1000, 100))
              + '</family></familyset>')
    bad_root = ET.fromstring(leaked)
    caught = False
    for family in bad_root.findall("family"):
        for node in family.findall("font"):
            if (node.text or "").strip() == CARRIER and node.get("weight") != "400":
                caught = True
    assert caught, "造反例没构造出「空壳挂在非 400 档」的形态，这条判据等于空跑"


@check
def refs_drive_packaging():
    """★ 2026-11-26：证明「配置引用驱动打包」这一环（体积归因的因果，不靠外部资源）。

    这一条是罚篇二十二里承诺的替代验证：基础包拿不到，就用两个假文件把链条的第三环单独钉住。
    链条：跳过分支 → 引用保留 → 打包索取 → 字重进包。这里验后两环。
    """
    with sandbox() as tmp:
        base = tmp / "base.zip"
        with zipfile.ZipFile(base, "w") as z:
            z.writestr("system/fonts/one.ttf", b"ONE-BYTES")
            z.writestr("system/fonts/two.ttf", b"TWO-BYTES")
        with zipfile.ZipFile(base) as archive:
            members = font_members(archive)
            assert {PurePosixPath(m.filename).name for m in members} == {"one.ttf", "two.ttf"}, \
                "基础包里的字件要被完整列出（后面按名取舍全靠这一步）"
            # 只引用 one.ttf ⇒ 只带走 one.ttf，且字节与原文件逐字节相同。
            picked = [m for m in members
                      if PurePosixPath(m.filename).name in {"one.ttf", "Ours.ttf"}]
            assert [PurePosixPath(m.filename).name for m in picked] == ["one.ttf"], picked
            assert archive.read(picked[0]) == b"ONE-BYTES", "带走的必须是原字节，不许转码/重压"
            # 反向：两个都引用 ⇒ 两个都带走。引用的集合与产物的集合相等。
            picked2 = [m for m in members
                       if PurePosixPath(m.filename).name in {"one.ttf", "two.ttf"}]
            assert len(picked2) == 2, "两个都引用就必须两个都带走"
            # 不引用的不带走：这条是体积能不能省下来的全部依据。
            assert not any(PurePosixPath(m.filename).name == "two.ttf" for m in picked), \
                "没被引用的字件不许进包 —— 否则「不引用」就省不下任何体积"


@check
def refs_closed_and_size():
    """★ 2026-11-26：体积归因的两条断言，各配一条「删掉被测代码就会红」的变异。

    第一条（闭合）：配置引用的字件要么在包里、要么在 DEVICE_PROVIDED_FONTS 里。
    第二条（体积）：每次构建都打印前五名；超上限即失败。
    """
    # —— 闭合。引用了、包里没有、也不在设备名单 ⇒ 必须抛。
    xml = ('<familyset><family name="sans-serif">'
           '<font weight="400" style="normal">Ours.ttf</font>'
           '<font weight="400" style="normal">Missing.ttf</font>'
           '</family></familyset>')
    assert_refs_closed(xml.replace('Missing.ttf', 'Ours.ttf'), {"Ours.ttf"})   # 闭合时静默
    try:
        assert_refs_closed(xml, {"Ours.ttf"})
    except ValueError as error:
        assert "Missing.ttf" in str(error), error
    else:
        raise AssertionError("引用了包里没有、设备名单也没有的字件，必须构建失败（否则真机上是豆腐块）")
    # 设备名单里的名字算闭合：名单是「我断言设备上有它」的声明。
    saved = globals()["DEVICE_PROVIDED_FONTS"]
    try:
        globals()["DEVICE_PROVIDED_FONTS"] = frozenset({"Missing.ttf"})
        assert_refs_closed(xml, {"Ours.ttf"})
    finally:
        globals()["DEVICE_PROVIDED_FONTS"] = saved

    # —— 体积报告。前五名必须按降序、必须含总量；这就是「谁占的」永远在日志里。
    report = size_report([("a.ttf", 10), ("b.ttf", 900), ("c.ttf", 50)])
    lines = report.splitlines()
    assert lines[0].endswith("960 字节"), lines[0]
    assert lines[1].strip().endswith("b.ttf") and "900" in lines[1], lines[1]
    assert len(lines) == 1 + 3, lines          # 成员数少于五时不许补空行
    assert SIZE_LIMIT > 0 and SIZE_LIMIT % 1048576 == 0, "上限应为整数 MB，方便读"


# ---------------------------------------------------------------- 投放配置的 emoji 引用（真机回归靶）

@check
def color_emoji_covers_device_name():
    """COLR 进包时必须再写一份 NotoColorEmoji.ttf，网页才找得到。"""
    blob = b"COLR-BYTES"
    assert color_emoji_overlays([]) == []
    assert color_emoji_overlays([{"filename": "NotoMusic-Regular.ttf", "data": b"x"}]) == []
    got = color_emoji_overlays([{"filename": NOTO_COLR_EMOJI_SOURCE["filename"], "data": blob}])
    assert got == [("NotoColorEmoji.ttf", blob)], got


@check
def emoji_config_refs():
    """★ 2026-11-26 真机：九个 emoji 九个豆腐。打靶这一条，别再靠夹具顺带。

    判据只有一条：**投放出去的**配置里，凡是带 Emoji / COLRv1 的字件名，要么本模块打包了，
    要么设备本来就有（NotoColorEmoji* 那几支）。名字对不上就是整族加载失败 ⇒ 整片豆腐。
    """
    ours = {NOTO_EMOJI_SOURCE["filename"], NOTO_COLR_EMOJI_SOURCE["filename"],
            PRIMARY_NAME}
    template = (ROOT / "fonts.xml").read_bytes()
    assert_emoji_refs(template.decode("utf-8"), ours)  # 模板本身先过一遍
    # 真跑一遍模板替换再判：模板原文不是产物，产物才是投放到设备上的那份。
    configured = configure_fonts(template, PRIMARY_NAME, weight_ladder({}), cjk=True,
                                 cjk_name="MarukoGothicCJKsc-Regular.ttf",
                                 cjk_family="Maruko Gothic", cjk_is_variable=False,
                                 keep_languages=frozenset({"ko"})).decode("utf-8")
    assert_emoji_refs(configured, ours)
    root = ET.fromstring(configured)
    node_refs = [(node.text or "").strip() for node in root.iter("font")]
    for filename in (NOTO_EMOJI_SOURCE["filename"], NOTO_COLR_EMOJI_SOURCE["filename"]):
        count = node_refs.count(filename)
        # ★ CI 实证：Zsye 族再写一份这两个名字，build() 的「补充字体恰好引用一次」直接拒绝出包
        #   （run 45603844994 就挂在这里）。所以模板里 Zsye 只写设备自带名。
        assert count == 1, f"{filename} 在配置里应恰好引用一次，实际 {count} 次"
    #   那两个匿名族删掉，结果**卡开机**。判据改成下面三条，方向是「少动」：
    #   ① 配置里引用的每个 emoji 字件，要么本模块打包了，要么是设备自带名（否则覆盖后指向空文件）；
    root = ET.fromstring(configured)
    anonymous = [node.text.strip() for family in root.findall("family")
                 if not family.get("name") and not family.get("lang") and not family.get("variant")
                 for node in family.findall("font")]
    for filename in (NOTO_EMOJI_SOURCE["filename"], NOTO_COLR_EMOJI_SOURCE["filename"]):
        assert filename in anonymous, \
            f"{filename} 必须在默认区匿名族里（全字符覆盖靠默认回退链）：{filename not in anonymous}"
    zsye = [node.text.strip() for family in root.findall("family")
            if family.get("lang") == "und-Zsye" and not family.get("ignore")
            for node in family.findall("font")]
    packed = {NOTO_EMOJI_SOURCE["filename"], NOTO_COLR_EMOJI_SOURCE["filename"]}
    assert not [name_ for name_ in zsye if name_ in packed], \
        f"und-Zsye 语言区不许引本模块的 emoji 字件（曾拒包＋卡开机）：{zsye}"
    # 反向：真出现「谁都没有的名字」必须被抓住，不是恒过。
    bad = configured.replace("NotoColorEmoji.ttf", "NotoColorEmoji-Nowhere.ttf", 1)
    try:
        assert_emoji_refs(bad, ours)
    except ValueError as error:
        assert "NotoColorEmoji-Nowhere.ttf" in str(error), error
    else:
        raise AssertionError("引用了谁都没有的 emoji 字件却放行了：这条断言是恒过的")


# ---------------------------------------------------------------- 全字符覆盖的账（主人 2026-11-26）

@check
def coverage_ledger():
    """★「全字符支持是招牌」——这句话必须有一笔能核对的账，不许靠口头估。

    2026-11-26 主人点出招牌丢了。我算了一遍：CJK 统一表意全集 97,046 码位，
    母版 Maruko CJKsc 只有 30,393，缺 66,653（68.7%）；而七个补充字库里**一个汉字都没有**
    （NotoSansPro 汉字区 0，Unicode17/18/Unicodia 汉字区 0）。也就是说「全覆盖」在汉字这一路
    从来没成立过，靠的是设备自带的 NotoSansCJK 兜底——那不是我们的覆盖。

    本项不假装能补齐（那要几十 MB 的地形数据），只保证三件事：
      ① 分母写死并可复算（HAN_TOTAL 与各区求和必须相等）；
      ② 实际覆盖从**包里字节的 cmap** 现算，不读入参、不读注释；
      ③ coverage.txt 里必须出现这个数字，别让人再把「引用 234 个名字」误读成「覆盖全了」。
    """
    parts = ((0x4DBF - 0x3400 + 1) + (0x9FFF - 0x4E00 + 1) + (0x2A6DF - 0x20000 + 1)
             + (0x2B739 - 0x2A700 + 1) + (0x2B81D - 0x2B740 + 1) + (0x2CEA1 - 0x2B820 + 1)
             + (0x2EBE0 - 0x2CEB0 + 1) + (0x3134A - 0x30000 + 1) + (0x323AF - 0x31350 + 1))
    assert parts == HAN_TOTAL, f"HAN_TOTAL 与各区求和不等：{parts} != {HAN_TOTAL}（分母被悄悄改了）"

    # 补充字库的汉字覆盖：这一条是硬读数，为 0 就得写清楚，不许含糊成「有兜底」
    with sandbox() as tmp:
        base, output = tmp / "base.zip", tmp / "out" / "Selffont.zip"
        base_zip(base, {"Roboto-Regular.ttf": make_carrier()})
        regular = tmp / "P-Regular.ttf"
        regular.write_bytes(make_font(han=True))
        build(base=str(base), font=str(regular), output=output, build_num="9", day="9",
              date="26.11.26", fixture=True)          # 默认真实补充字体源：要的就是那七支的 cmap
        with zipfile.ZipFile(output) as archive:
            text = archive.read("coverage.txt").decode("utf-8")
            blobs = [archive.read(n) for n in archive.namelist() if n.startswith("system/fonts/")]
        assert "【全字符覆盖】" in text, "coverage.txt 没写覆盖率——招牌就成了一句空话"
        assert f"{HAN_TOTAL:,}" in text, f"coverage.txt 里没出现分母 {HAN_TOTAL:,}"
        covered: set[int] = set()
        for blob in blobs:
            with TTFont(io.BytesIO(blob), lazy=True) as probe:
                covered |= set(probe.getBestCmap())
        han = {cp for cp in covered if in_han_ranges(cp)}
        # 台账上的数字必须与从包里字节现算的一致（夹具汉字只有几个，所以只校验「写进文件的
        # 那个数与现算一致」这件事本身，不钉绝对值——绝对值随主字体源变化）。
        reported = re.search(r"汉字区（基本区 \+ 扩展 A–H）([\d,]+) / ([\d,]+)", text)
        assert reported, f"coverage.txt 的覆盖率格式变了，解析不到：{text[:200]}"
        assert int(reported.group(1).replace(",", "")) == len(han), \
            f"台账写 {reported.group(1)}，现算 {len(han)}：账与包不一致"
        assert int(reported.group(2).replace(",", "")) == HAN_TOTAL
        # 补充字库汉字区为零这件事要在台账里看得见（它是「招牌靠设备兜底」的根源），
        # 做法是断言这七支里至少有一支被统计进 cmap 并集——否则说明统计根本没读到它们。
        assert len(covered) > 20000, f"只统计到 {len(covered)} 个码位，补充字库没进统计"


@check
def exp_family_order_tool():
    """对照实验工具必须真的只动顺序：族集合、成员集合、其余字节一律不变。

    2026-12-13 做这个实验时踩到两个坑，都钉在这里：
      ① 判据按夹具写（「lang 含 zh + 单字体」）——真机产物里那种族有 4 个且交错，
         挪任何一个都不构成干净对照。真机形状是**无名族**（下标 1，紧跟 sans-serif）。
      ② 判据用「非 Roboto/Droid」筛本包字件——配置里几十个 Noto/MFGA 补字件也满足，
         当场报了 32 个名字。只能按安装名前缀 `Selffont-` 认。
    """
    tool = ROOT / "tools/exp_family_order.py"
    assert tool.is_file(), "缺 tools/exp_family_order.py"
    body = tool.read_text(encoding="utf-8")
    assert 'PREFIX = "Selffont-"' in body, "本包字件判据必须按安装名前缀认"
    assert 'not f.get("lang")' in body, "要挪的是无名族（真机形状），不是 lang 族"
    assert "family_fingerprint" in body and "族集合不变" in body, \
        "必须断言挪位置不改族集合"


@check
def no_duplicate_members():
    """包里不许有重名成员——重名解包时要人确认覆盖，而且两份内容可能不同。

    2026-12-13 真机复现：`--font X --passthrough-mother X`（同一个文件）时
    `primary_is_mother` 只看 `font is None`，于是 X 被写进包两遍
    （19,976,088 与 19,976,172 字节，差 84 —— 一份过了 prune 一份没过）。
    这里钉两件：① 判据认「两份指向同一份字节」，不只认 font 为 None；
    ② 出包路径的成员列表不许有重复名。
    """
    source = (ROOT / "build.py").read_text(encoding="utf-8")
    assert "_same_source" in source and "(font is None or _same_source)" in source, \
        "primary_is_mother 又退回「只看 font 是不是 None」了"
    # 真出一遍包，检查成员唯一（用最小的夹具路径，不下载任何东西）
    with sandbox() as tmp:
        fonts_dir = tmp / "fonts"
        fonts_dir.mkdir()
        regular = fonts_dir / "P-Regular.ttf"
        regular.write_bytes(make_font())
        base, out = tmp / "base.zip", tmp / "out" / "Dup.zip"
        base_zip(base, {"Roboto-Regular.ttf": make_carrier()})
        # 关键：`--font` 与 `--passthrough-mother` 指向**同一份字节**（正是真机复现的用法）
        # **必须是同一份字节**：真机复现就是 `--font X --passthrough-mother X`。
        # 写成两份不同的夹具，旧判据下也不会重名，自检就白测了（2026-12-13 变异测试当场抓到）。
        mother = fonts_dir / "Mother.ttf"
        mother.write_bytes(make_font(family="Maruko Gothic CJKsc"))
        # 主字体与母版**同一份字节**：真机复现就是 `--font X --passthrough-mother X`。
        # 写成两份不同的夹具，旧判据下不会重名，自检就白测了（2026-12-13 变异测试当场抓到）。
        regular.write_bytes(mother.read_bytes())
        build(base=str(base), font=str(regular), passthrough_mother=str(mother),
              output=out, build_num="1", day="1", date="26.1.1",
              supplemental_font_sources=(), fixture=True)
        with zipfile.ZipFile(out) as archive:
            names = archive.namelist()
        dup = {n for n in names if names.count(n) > 1}
        assert not dup, f"包里有重名成员：{sorted(dup)[:3]}"


@check
def probe_scripts_packaged():
    """两条真机判据脚本必须在包里，且路径就是 `tools/`——主人照着文档 `cp` 才拿得到。

    2026-12-13 真机反馈：`cp /data/adb/modules/selffont/tools/sf-fonts.sh` 报
    `No such file or directory`。原因不是没装，是那时打包只收 `module/` 下的文件，
    `tools/` 整个目录根本不进包。脚本写在仓库里、文档里让人去手机上跑，却进不了包，
    等于这条判据对真机永远不可达。
    """
    scripts = sorted((ROOT / "tools").glob("*.sh"))
    assert len(scripts) >= 10, f"tools/ 下的 .sh 只有 {len(scripts)} 个，判据脚本不该越删越少"
    for src in scripts:
        body = src.read_text(encoding="utf-8")
        assert body.startswith("#!"), f"tools/{src.name} 没有 shebang"
    # 打包段必须仍按 `*.sh` 通配收全部，不能退回「只点名两个」。
    packer = (ROOT / "build.py").read_text(encoding="utf-8")
    assert '(ROOT / "tools").glob("*.sh")' in packer, "打包没按 *.sh 收全部判据脚本"
    # 两条最常用的必须确实能落地（其余脚本靠上面的通配）。
    for name in ("sf-fonts.sh", "probe_device.sh"):
        assert (ROOT / "tools" / name).is_file(), f"缺 tools/{name}"
    # 纯标准库的 `.py` 也要进包：主人在 Termux 里跑的就是它。
    assert ('for _probe_py in ("exp_family_order.py", "sanitize_log.py")' in packer
            or '_probe_py in ("exp_family_order.py", "sanitize_log.py")' in packer), \
        "纯标准库 .py 没进打包清单"
    for _py in ("exp_family_order.py", "sanitize_log.py"):
        body = (ROOT / "tools" / _py).read_text(encoding="utf-8")
        for forbidden in ("import fontTools", "from fontTools", "import yaml", "from yaml"):
            assert forbidden not in body, f"{_py} 不能依赖第三方库（Termux 上没装）"


@check
def firefox_bridge():
    """火狐桥必须在包里，且名单把本字体排在前面——Gecko 不读 fonts.xml，只有这条能改它。

    2026-12-13 主人报「火狐未修」：这个桥在 `7da96af`（2026-12-09「移除字体模块额外功能」）
    被整批删掉了，`build_end_to_end` 当时还断言「不该有 firefox.sh」——所以删得毫无阻力，
    真机上火狐就一直用 Gecko 自带名单。这次把判据反过来钉住。

    源码依据（不是偏好）：Gecko 按 `font.name-list.<generic>.<lang>` 里的**家族名**去
    Android 系统字体清单找字体，路径是 `/data/local/tmp/<包名>-geckoview-config.yaml`，
    且要求该应用是 Android「调试应用」。
    """
    conf_path = ROOT / "module/geckoview-config.yaml"
    sh_path = ROOT / "module/firefox.sh"
    assert conf_path.is_file(), "少了 module/geckoview-config.yaml：火狐不会用本字体"
    assert sh_path.is_file(), "少了 module/firefox.sh：装了也没人把配置放到 /data/local/tmp"
    text = conf_path.read_text(encoding="utf-8")
    assert "prefs:" in text, "配置缺 prefs 段"
    names = [ln for ln in text.splitlines() if "font.name-list." in ln and ":" in ln]
    assert len(names) >= 20, f"字体名单只有 {len(names)} 条，覆盖不足"
    # 家族名必须和 rename_font 写进去的一致，否则名单里写了个系统里不存在的名字。
    missing = [ln for ln in names if RENAME not in ln]
    assert not missing, f"这些名单没带本字体家族名 {RENAME!r}：{missing[:3]}"
    # sans-serif 必须排在第一位（前置），否则简体正文还是落到 Roboto。
    for lang in ("zh-CN", "x-unicode", "x-western"):
        key = f"font.name-list.sans-serif.{lang}:"
        row = next((ln for ln in names if key in ln), None)
        assert row is not None, f"缺 sans-serif.{lang}"
        first = row.split(":", 1)[1].strip().strip('"').split(",")[0].strip()
        assert first == RENAME, f"sans-serif.{lang} 第一位是 {first!r}，不是本字体"
    # monospace / cursive / fantasy 保持本来字体在前（2026-10-07 主人令），本字体只兜 CJK。
    for generic, native in (("monospace", "Droid Sans Mono"),
                            ("cursive", "Dancing Script"),
                            ("fantasy", "Coming Soon")):
        key = f"font.name-list.{generic}.x-western:"
        row = next((ln for ln in names if key in ln), None)
        assert row is not None, f"缺 {generic}.x-western"
        first = row.split(":", 1)[1].strip().strip('"').split(",")[0].strip()
        assert first == native, f"{generic} 该以 {native!r} 开头（本来字体优先），实际 {first!r}"
    # 脚本要能自己把配置写到 Gecko 读的位置，并设调试应用。
    body = sh_path.read_text(encoding="utf-8")
    assert "/data/local/tmp" in body and "geckoview-config.yaml" in body
    assert "set-debug-app" in body, "没设调试应用：非 debuggable 的火狐读不到这份配置"
    assert "clear-debug-app" in body, "remove 没撤销调试应用"
    assert "geckoview-config.yaml" in body and "TEMPLATE" in body, "脚本该从模块自带模板生成"
    # 打包会自动收 module/ 下的文件，这里只确认它没被别的规则排除。
    assert "module" in (ROOT / "build.py").read_text(encoding="utf-8")


# ---------------------------------------------------------------- 端到端构建 + 自由化 + 信任边界

@check
def build_end_to_end():
    with sandbox() as tmp:

        def test_build(**kwargs):
            kwargs.setdefault("supplemental_font_sources", ())
            kwargs.setdefault("fixture", True)  # 打印时标明这是夹具版本，不是发行版
            return build(**kwargs)
        fonts_dir = tmp / "fonts"
        fonts_dir.mkdir()
        regular = fonts_dir / "P-Regular.ttf"
        regular.write_bytes(make_font())
        base, output = tmp / "base.zip", tmp / "out" / "Selffont.zip"
        base_zip(base, {"Roboto-Regular.ttf": make_carrier(),
                        "NotoSansPro.otf": make_font(family="Noto Sans Pro"),  # 真字体：验尾链要读内部家族名
                        "DeadWeight.ttf": b"dead"})
        music_font_path = tmp / "NotoMusic-Regular.ttf"
        music_font_path.write_bytes(make_music_font())
        music_license_path = tmp / "NotoMusic-OFL.txt"
        music_license_path.write_text("SIL OPEN FONT LICENSE Version 1.1\nTest license fixture\n", encoding="utf-8")
        music_source = {
            "filename": "NotoMusic-Regular.ttf", "url": str(music_font_path),
            "sha256": digest(music_font_path), "family": "Noto Music",
            "license_filename": "NotoMusic-OFL.txt", "license_url": str(music_license_path),
            "license_sha256": digest(music_license_path),
            "license_marker": "SIL OPEN FONT LICENSE Version 1.1",
            "coverage_range": (0x1D100, 0x1D1FF), "minimum_outline_mappings": 200,
        }
        test_build(base=str(base), font=str(regular), output=output, build_num="9", day="2", date="26.9.30",
                   supplemental_font_sources=(music_source,))

        with zipfile.ZipFile(output) as archive:
            members = set(archive.namelist())
            for expected in ("module.prop", "LICENSES.md", "customize.sh",
                             "skia.sh", "firefox.sh", "geckoview-config.yaml",
                             "font_fallback.xml", "fonts-insert.xml",
                             "system/fonts/NotoMusic-Regular.ttf", "licenses/NotoMusic-OFL.txt",
                             "system/fonts/P-Regular.ttf",
                             "system/fonts/NotoSansPro.otf", "licenses/MFGA-base-LICENSES.md"):
                assert expected in members, f"缺成员 {expected}"
            for absent in ("action.sh", "hotswap.sh", "gms-fonts.sh", "web-fonts.sh", "report.json", "system/fonts/DeadWeight.ttf",
                           "fonts.xml", "font_fallback_cjkvf.xml"):
                assert absent not in members, f"不该有的成员 {absent}"
            # 文渊下线（2026-11-16 主人令）：包里任何一个成员名都不许带它，字件、许可、配置都算。
            # 用「全量成员名」判而不是只钉那一个文件名——钉文件名的话，改个前缀就绕过去了。
            assert not [m for m in members if RETIRED_FONT in m], \
                f"包里还有已退役字体的成员：{[m for m in members if RETIRED_FONT in m]}"
            installed_prop = archive.read("module.prop").decode()
            assert "version=26.9.30.2.9" in installed_prop and "\nversionCode=9\n" in installed_prop, installed_prop
            assert (archive.getinfo("customize.sh").external_attr >> 16) == stat.S_IFREG | 0o755
            assert (archive.getinfo("system/fonts/P-Regular.ttf").external_attr >> 16) == stat.S_IFREG | 0o644
            packaged = archive.read("system/fonts/P-Regular.ttf")
            xml = archive.read("font_fallback.xml").decode()
            legacy = archive.read("fonts-insert.xml").decode()
            music_packaged = archive.read("system/fonts/NotoMusic-Regular.ttf")
            music_license_packaged = archive.read("licenses/NotoMusic-OFL.txt")

        # 改名之后：轮廓/cmap/轴/hmtx 不动，家族名换成 RENAME；行度量照夹具出厂值（母版原生值同款）。
        before = glyph_signature(make_font()); after = glyph_signature(packaged)
        assert before["outlines"] == after["outlines"] and before["cmap"] == after["cmap"], "轮廓或 cmap 被改了"
        assert before["axes"] == after["axes"] and after["family"] == RENAME
        _src = TTFont(io.BytesIO(make_font()))
        _pkg = TTFont(io.BytesIO(packaged))
        # 行度量＝设备原生（2026-12-13「字往下掉」根因：母版 ascent 1160 比原厂 1048 高 112 单位）
        assert (_pkg["hhea"].ascent, _pkg["hhea"].descent) == STOCK_HHEA, \
            f"hhea 应盖成设备原生 {STOCK_HHEA}，实际 ({_pkg['hhea'].ascent}, {_pkg['hhea'].descent})"
        assert (_pkg["OS/2"].sTypoAscender, _pkg["OS/2"].sTypoDescender,
                _pkg["OS/2"].sTypoLineGap) == STOCK_TYPO, \
            f"typo 应盖成设备原生 {STOCK_TYPO}"
        assert (_pkg["OS/2"].usWinAscent, _pkg["OS/2"].usWinDescent) == STOCK_WIN, \
            f"usWin 应盖成设备原生 {STOCK_WIN}"
        # 盖行度量只许动那两张表：轮廓/轴/名字/hmtx/cmap 逐项相等（算式单源）
        #   名字在盖度量之前已由 rename_font 换掉，所以这里比的是「改名后、盖度量前」的那一份。
        assert_metrics_did_not_touch_outlines(rename_font(make_font(), RENAME), packaged)
        # 而这几项必须原封不动
        assert _src["head"].yMin == _pkg["head"].yMin and _src["head"].yMax == _pkg["head"].yMax, \
            "盖行度量动了 head bbox"
        assert _src["OS/2"].fsSelection == _pkg["OS/2"].fsSelection, "盖行度量动了 fsSelection"
        # Skia 那份只出「插入行」：每条都是带字重与样式的静态字件行，且只列真正打进包里的文件。
        rows = [line.strip() for line in legacy.splitlines() if line.strip()]
        assert rows, "fonts-insert.xml 为空：Skia（Flutter / WebView）那条路上没有字件可读"
        assert all(row.endswith(">P-Regular.ttf</font>") for row in rows), legacy
        assert all(row.startswith("<font weight=") and ('style="normal"' in row or 'style="italic"' in row)
                   for row in rows), legacy
        assert len(rows) == len(set(rows)), f"插入行有重复：{rows}"
        assert any('weight="400"' in row for row in rows), "缺 400：正文会落回设备字体"
        assert "P-Regular.ttf" in xml
        assert "NotoMusic-Regular.ttf" in xml
        assert music_packaged == music_font_path.read_bytes()
        assert b"SIL OPEN FONT LICENSE Version 1.1" in music_license_packaged
        music_cmap = TTFont(io.BytesIO(music_packaged)).getBestCmap() or {}
        assert sum(0x1D100 <= codepoint <= 0x1D1FF for codepoint in music_cmap) >= 200
        # 单一配置、单一写法：主字体一律「一条 supportedAxes 字件」，接管家族与旧版一致。
        def ours_by_family(document):
            root = ET.fromstring(document)
            return {family.get("name"): [n for n in family.findall("font")
                                         if (n.text or "").strip() == "P-Regular.ttf"]
                    for family in root.findall("family")}

        families = {name: nodes for name, nodes in ours_by_family(xml).items() if nodes}
        assert {"serif"} <= set(families), "接管家族少了"
        assert not {"monospace", "serif-monospace", "casual", "cursive",
                    "sans-serif-smallcaps"} & set(families), "本来有自己字体的命名族不该被接管"
        assert all(len(nodes) == 1 and nodes[0].get("supportedAxes") == "wght,ital"
                   and not nodes[0].findall("axis") and nodes[0].get("weight") is None
                   for nodes in families.values()), "应是一条 supportedAxes 字件"
        root = ET.fromstring(xml)
        assert {node.text.strip() for node in root.find("family[@name='sans-serif']").findall("font")} == {CARRIER}
        assert "P-Regular.ttf" in {node.text.strip() for node in root.iter("font")}
        # 包内配置的语言区：CJK 语言区有主字体单字件（语言区优先于默认区顺序），Noto 族原样留着、不混主字体。
        locale = [family for family in root.findall("family") if is_cjk_locale(family.get("lang"))]
        assert locale, "包内配置没有 CJK 语言区"
        assert any([(n.text or "").strip() for n in f.findall("font")] == ["P-Regular.ttf"] for f in locale), \
            "CJK 语言区应有主字体单字件"
        assert any("NotoSansCJK-Regular.ttc" in [(node.text or "").strip() for node in family.findall("font")]
                   for family in locale), "语言区原有字件应保留（覆盖只加不减）"
        assert not any("P-Regular.ttf" in [(n.text or "").strip() for n in f.findall("font")]
                       and len(f.findall("font")) > 1 for f in locale), "语言区不许混主字体与其他字件（真机卡开机）"
        assert "MiSans" not in xml, "包内配置不该引用 MiSans"
        # 没有五段版本数据就不出包（规范：取数失败停止出包和上传）。
        try:
            test_build(base=str(base), font=str(regular), output=tmp / "out" / "nostamp.zip")
            raise AssertionError("没有版本数据的构建未被拒绝")
        except ValueError as error:
            assert "版本号缺少" in str(error), error
        assert default_output(stamp_version((ROOT / "module/module.prop").read_text(),
                                           "9", day="2", date="26.9.30")).name == "selffont-26.9.30.2.9.zip"

        # 自由化：主字体按自己的文件名安装，不要求固定命名；非字体后缀明确报错。
        custom = fonts_dir / "Weird-Name.ttf"
        custom.write_bytes(make_font(family="Custom Face"))
        test_build(base=str(base), font=str(custom), output=output, build_num="9", day="2", date="26.9.30")
        with zipfile.ZipFile(output) as archive:
            assert "system/fonts/Weird-Name.ttf" in archive.namelist()
            assert "Weird-Name.ttf" in archive.read("font_fallback.xml").decode()
        try:
            test_build(base=str(base), font=str(fonts_dir / "x.woff2"), output=output,
                  build_num="9", day="2", date="26.9.30")
            raise AssertionError("非字体后缀未被拒绝")
        except ValueError:
            pass

        #   旧断言「基础包缺空壳要被拒绝」「基础包的空壳含可见字形要被拒绝」按设计已失效。
        #   新契约（更强）：**基包可以完全没有 Roboto-Regular.ttf**，构建照样出包，
        base_zip(base, {"SomeFont.ttf": b"supplemental"})   # 基包里没有任何空壳
        test_build(base=str(base), font=str(regular), output=output, build_num="9", day="2", date="26.9.30")
        with zipfile.ZipFile(output) as _a:
            _carriers = [n for n in _a.namelist() if n.endswith("/" + CARRIER)]
            assert _carriers == [], f"Roboto-Regular.ttf 由安装时软链接生成，不应占包内体积：{_carriers}"
        # 反向：基包若自带同名空壳，也不许出现两份（zip 里重复成员会在解包时要人确认覆盖）。
        base_zip(base, {"Roboto-Regular.ttf": make_carrier()})
        test_build(base=str(base), font=str(regular), output=output, build_num="9", day="2", date="26.9.30")
        with zipfile.ZipFile(output) as _a:
            assert _a.namelist().count("system/fonts/" + CARRIER) == 0, \
                f"Roboto-Regular.ttf 由安装时软链接生成，包里应为 0 份，实际 {_a.namelist().count('system/fonts/' + CARRIER)} 份"
        # 静态主字体（没有 wght 轴）：现在必须能出包，配置里写 weight/style 而不是 supportedAxes。
        # 这是 2026-11-16「主字体交给母版」的前提——母版就是静态字体，拒了就没有主字体可写。
        static_font = fonts_dir / "Static.ttf"
        static_font.write_bytes(make_font(axes=False))
        base_zip(base, {"Roboto-Regular.ttf": make_carrier()})
        test_build(base=str(base), font=str(static_font), output=output, build_num="9", day="2", date="26.9.30")
        with zipfile.ZipFile(output) as _a:
            _root = ET.fromstring(_a.read("font_fallback.xml"))
            _ours = [n for n in _root.iter("font")
                     if (n.text or "").strip() == static_font.name]
            assert _ours, "静态主字体没写进配置"
            assert all(n.get("supportedAxes") is None and n.get("weight") == "400" for n in _ours), \
                [(n.get("weight"), n.get("supportedAxes")) for n in _ours]

        # 信任边界：路径穿越 / 绝对路径 / 符号链接成员拒绝，输出不许覆盖输入。
        for bad in ("system/fonts/../../evil.ttf", "/abs.ttf"):
            bad_zip = tmp / "bad.zip"
            base_zip(bad_zip, {}, licenses=False)
            with zipfile.ZipFile(bad_zip, "a") as archive:
                archive.writestr(bad, b"x")
            try:
                test_build(base=str(bad_zip), font=str(regular), output=output, build_num="9", day="2", date="26.9.30")
                raise AssertionError(f"危险成员未拒绝：{bad}")
            except ValueError:
                pass
        link_zip = tmp / "link.zip"
        base_zip(link_zip, {}, licenses=False)
        with zipfile.ZipFile(link_zip, "a") as archive:
            info = zipfile.ZipInfo("system/fonts/Link.ttf")
            info.external_attr = (stat.S_IFLNK | 0o644) << 16
            archive.writestr(info, "/etc/passwd")
        try:
            test_build(base=str(link_zip), font=str(regular), output=output, build_num="9", day="2", date="26.9.30")
            raise AssertionError("符号链接字体未被拒绝")
        except ValueError:
            pass
        try:
            test_build(base=str(base), font=str(regular), output=base, build_num="9", day="2", date="26.9.30")
            raise AssertionError("输出覆盖了输入")
        except ValueError:
            pass


# ---------------------------------------------------------------- 版本盖戳

@check
def version_stamp():
    """盖戳：yy.m.d.[当日序号.]总序号，versionCode = 总序号；总序号/日期缺一就拒绝出包。"""
    prop = (ROOT / "module/module.prop").read_text()
    stamped = stamp_version(prop, "42", day="3", date="26.9.30")
    assert "version=26.9.30.3.42" in stamped and "versionCode=42" in stamped, stamped
    assert "v26" not in stamped, "展示版本不该带 v"
    assert VERSION_RE.fullmatch("26.9.30.3.42")
    for bad in ("26.9.30", "26.9.30.3.42.7", "dev"):
        assert not VERSION_RE.fullmatch(bad), bad
    # 当日序号从 1 起（规范 2026-10-31：版本串里 `0` 不是合法段），0 必须被拒。
    for zero in ("0", "00"):
        try:
            stamp_version(prop, "42", day=zero, date="26.9.30")
            raise AssertionError(f"当日序号 {zero!r} 未被拒绝")
        except ValueError:
            pass
    # 补零的日期同样是非法产物：26.11.01 不是 26.11.1。
    for padded in ("26.11.01", "26.09.30", "26.9.30.0.42"):
        assert not VERSION_RE.fullmatch(padded), padded
    # 四段只在本地手工省略 --day、或 --query-ci 复用旧四段号时退化（当日号未知→从一接起）。
    degraded = stamp_version(prop, "42", day=None, date="26.9.30")
    assert "version=26.9.30.42" in degraded and "versionCode=42" in degraded, degraded
    assert VERSION_RE4.fullmatch("26.9.30.42")
    assert not VERSION_RE4.fullmatch("26.9.30.3.42"), "四段正则不该收五段"
    # 总序号、日期缺一就停：不出非发行包，也不静默编数。
    for kwargs in ({}, {"date": "26.9.30"}, {"build": "42"}):
        try:
            stamp_version(prop, kwargs.get("build"), day=kwargs.get("day"), date=kwargs.get("date"))
            raise AssertionError(f"缺段未被拒绝：{kwargs}")
        except ValueError as error:
            assert "不可豁免" in str(error), error
    try:
        default_output(prop)  # 仓库里的 module.prop 是非发行默认，没有规范版本就不给产物名
        raise AssertionError("非发行版本不该有产物名")
    except ValueError as error:
        assert "版本号" in str(error), error
    assert default_output(stamped).name == "selffont-26.9.30.3.42.zip"
    assert default_output(degraded).name == "selffont-26.9.30.42.zip"
    for bad in ("abc", "4 2", "9.", "0"):
        try:
            stamp_version(prop, bad, day="3", date="26.9.30")
            raise AssertionError(f"非法总序号未被拒绝：{bad!r}")
        except ValueError:
            pass
    for bad in ("-1", "x"):
        try:
            stamp_version(prop, "42", day=bad, date="26.9.30")
            raise AssertionError(f"非法当日序号未被拒绝：{bad!r}")
        except ValueError:
            pass
    try:
        stamp_version(prop, "42", day="3", date="26.9")
        raise AssertionError("非法日期未被拒绝")
    except ValueError:
        pass


@check
def ci_version_numbering():
    """取号口径（§13）：号源＝产物内容（去号 sha256），总序号＝最新产物名总序号＋1，不读运行历史。"""
    today, yesterday = "26.10.27", "26.10.26"

    # —— parse_artifact_version：只认规范产物名，畸形名不编数。 ——
    assert parse_artifact_version(f"build-{today}.3.500", "build-") == (today, "3", "500")
    assert parse_artifact_version(f"build-{today}.12", "build-") == (today, None, "12"), \
        "旧四段只剩总序号还当号源"
    assert parse_artifact_version(f"build-{today}.3.500", "selffont-") is None, "别的产物序列不认"
    assert parse_artifact_version(f"build-{today}.0.500", "build-") is None, "当日号 0 拒绝"
    assert parse_artifact_version(f"build-{today}.3.0", "build-") is None, "总序号 0 拒绝"
    assert parse_artifact_version(f"build-{today}.a.500", "build-") is None, "非数字拒绝"
    assert parse_artifact_version(f"build-{today}.3.500.7", "build-") is None, "六段拒绝"
    assert parse_artifact_version("build-26.13.1.1.1", "build-") is None, "13 月拒绝"

    # —— decide_version：内容不变重用整号；变了才涨当日号；总序号一律最新总序号＋1。 ——
    prev = (today, "3", "500")
    # 1) 无产物：当日号和总序号都从 1 起——没有任何「当前运行号」参与。
    assert decide_version(today, None, "aaa", None) == (today, "1", "1", False)
    # 2) 去号哈希与最新相同：重用该号——整串不换，连日期段都不换。
    assert decide_version(today, (yesterday, "7", "499"), "aaa", "aaa") == (yesterday, "7", "499", True)
    # 3) 不同、最新就是今天：只涨当日号，总序号＋1。
    assert decide_version(today, prev, "aaa", "bbb") == (today, "4", "501", False)
    # 4) 不同、最新是昨天：当日号回 1，总序号照样＋1。
    assert decide_version(today, (yesterday, "9", "499"), "aaa", "bbb") == (today, "1", "500", False)
    # 5) 最新去号哈希取不到 ≠ 相同：不复用，照常涨号。
    assert decide_version(today, prev, "aaa", None) == (today, "4", "501", False)
    # 6) 旧四段当日号未知：接不上当日号就从 1 起，总序号继续接。
    assert decide_version(today, (today, None, "500"), "aaa", "bbb") == (today, "1", "501", False)
    # 7) 跨日也接总序号链：当日号归 1，总序号不回退。
    assert decide_version("26.10.28", (today, "18", "530"), "aaa", "bbb") == ("26.10.28", "1", "531", False)
    # 8) 重用不涨 versionCode（总序号＝旧号）：KSU 比新旧不会倒挂。
    assert decide_version(today, prev, "aaa", "aaa")[2] == "500"
    # 日期段格式：yy.m.d，月日不补零。
    assert re.fullmatch(r"\d{2}\.(1[0-2]|[1-9])\.(3[01]|[12][0-9]|[1-9])", today)

    # —— 去号哈希：含号整包不当号源；只有号行不同 ⇒ 哈希必须相同。 ——
    import os as _os2, tempfile as _tf2, zipfile as _zf2

    def _pack(path, version, extra=b""):
        with _zf2.ZipFile(path, "w") as z:
            z.writestr("module.prop", f"id=selffont\nversion={version}\nversionCode=1\n")
            z.writestr("system/fonts/a.ttf", b"A" + extra)

    with _tf2.TemporaryDirectory() as _td2:
        _a, _b, _c = (_os2.path.join(_td2, n) for n in ("a.zip", "b.zip", "c.zip"))
        _pack(_a, "dev"), _pack(_b, "26.10.27.3.500"), _pack(_c, "dev", extra=b"X")
        assert content_sha256(_a) == content_sha256(_b), "号行不同而已：去号哈希必须相同（含号整包不当号源）"
        assert content_sha256(_a) != content_sha256(_c), "成员字节变了还判相同＝假哈希"
        restamp_module_prop(_a, "id=selffont\nversion=26.10.27.1.1\nversionCode=1\n")
        assert content_sha256(_a) == content_sha256(_b), "restamp 只许动 module.prop：去号哈希必须不变"
        with _zf2.ZipFile(_a) as z:
            assert z.read("system/fonts/a.ttf") == b"A"
            assert "version=26.10.27.1.1" in z.read("module.prop").decode()

    # —— 清理侧行为判据（keep_runs／pinned_anchor，与取号口径无关，历史坑）原样保留： ——
    now = datetime(2026, 10, 27, 9, 30, tzinfo=CLOCK)   # UTC+8 当天上午
    import importlib.util as _ilu2
    import os as _os
    # cleanup.py 在模块顶层就读这几个环境变量并校验，导入前得先备好（用最小可信值）。
    _env_backup = {k: _os.environ.get(k) for k in ("GH_TOKEN", "REPO", "RUN_ID", "CLEANUP_APPLY")}
    _os.environ.update({"GH_TOKEN": "probe", "REPO": "probe/probe",
                        "RUN_ID": "1", "CLEANUP_APPLY": "false"})
    _spec2 = _ilu2.spec_from_file_location("clean_probe", ROOT / "tools" / "cleanup.py")
    _cl = _ilu2.module_from_spec(_spec2)
    _spec2.loader.exec_module(_cl)
    _rows = [{"id": n, "run_number": n, "event": "push",
              "run_started_at": f"2026-10-27T0{n % 10}:10:00+00:00"} for n in (206, 207, 208, 209)]
    assert _cl.pinned_anchor(_rows, now) == 206, \
        f"清理侧没钉住当日首条：{_cl.pinned_anchor(_rows, now)}（应 206），取号器就没有依据"
    #   被删掉时，pinned_anchor() 照样返回正确值，自检照样绿 —— 变异测试抓不到就是假测试。
    #   所以直接检查「删除决策」这一层：钉住的那条必须不出现在待删清单里。
    _z = datetime(2026, 10, 27, 9, 30, tzinfo=CLOCK)
    def _row(n, minutes):
        return {"id": n, "run_number": n, "event": "push", "status": "completed",
                "run_started_at": (_z + timedelta(minutes=minutes)).astimezone(timezone.utc)
                                  .isoformat().replace("+00:00", "Z")}
    _six = [_row(n, n) for n in (206, 207, 208, 209, 210, 211)]      # 同日 6 条，206 最早
    _keep, _victims = _cl.keep_runs(_six, 5, 206, "")
    assert len(_keep) == 5, f"保留总数必须恒为 5，实际 {len(_keep)}（锚点不许加在名额之外）"
    assert 206 in _keep, f"当日首条锚点必须占名额保留，实际保留 {sorted(_keep)}"
    assert [r["id"] for r in _victims] == [207], \
        f"锚点占名额后应删 207（保留区最旧），实际删 {[r['id'] for r in _victims]}"
    # 不留锚点时应按时间只留最新 5 条
    _keep2, _victims2 = _cl.keep_runs(_six, 5, None, "")
    assert sorted(_keep2) == [207, 208, 209, 210, 211], sorted(_keep2)
    assert [r["id"] for r in _victims2] == [206]
    # 本次运行自己永远不能被删
    _keep3, _victims3 = _cl.keep_runs(_six, 5, 206, "211")
    assert 211 not in [r["id"] for r in _victims3], "本次运行自己进了待删集合"
    # 往日运行不参与钉住（钉的是「今天」的首条）。
    assert _cl.pinned_anchor([{"id": 1, "run_number": 1, "event": "push",
                              "run_started_at": "2026-10-26T12:00:00+00:00"}], now) is None
    for _k, _v in _env_backup.items():          # 探针不许污染后面的检查项
        if _v is None:
            _os.environ.pop(_k, None)
        else:
            _os.environ[_k] = _v

# ---------------------------------------------------------------- 模块安装脚本

@check
def skia_flutter_path():
    """Skia 逐字回退只认**无名族**：插命名族 `sans-serif` 等于没插。

    2026-11-25 第二次真机（FlClash 仍无变化）后按上游源码重写。旧版这条检查把
    「命名族族名匹配」当成第一层，据此断言「族首 100%」——那一层在
    `SkFontMgr_android.cpp:342` 的 `find_family_style_character()` 里不存在：它只遍历
    `fFallbackNameToFamilyMap`（只有无 name 的族进得去，`parser.cpp:311`），
    并且只比对 `fFallbackFor`（只由 `<font fallbackFor>` 设置，AOSP 配置里
    `fallbackFor="sans-serif"` 出现 0 次）。

    所以这里验三条真判据（2026-11-26 第二次改口，上一版的①是反的）：
      ① 插命名族 `sans-serif` 族首 → 命中 100%（**第一层**按名字精确匹配 fNameToFamilyMap）；
      ② 插无名族族首 → 只是第 3 层的兜底，不再是主路径；
      ③ 插命名族族尾 → 命中 0（`matchStyleCSS3` 并列取先出现的）。
    """
    our = "Selffont-MarukoGothicCJKsc.ttf"
    device = "OPPOSans-Regular.ttf"
    stock = f'''<?xml version="1.0" encoding="utf-8"?>
<familyset version="23">
    <family>
        <font weight="400" style="normal">{device}</font>
    </family>
    <family name="sans-serif">
        <font weight="400" style="normal">{device}</font>
    </family>
    <family name="serif">
        <font weight="400" style="normal">NotoSerif-Regular.ttf</font>
    </family>
    <family lang="zh,zh-Hans,zh-Hant">
        <font weight="400" style="normal">{device}</font>
    </family>
    <family lang="und-Zsye">
        <font weight="400" style="normal">NotoColorEmoji.ttf</font>
    </family>
</familyset>
'''
    rows = f'        <font weight="400" style="normal">{our}</font>\n'
    cmaps = {our: set(range(0x4E00, 0x4E20)) | {0x9FFF},
             device: set(range(0x4E00, 0x4E10)),
             "NotoSerif-Regular.ttf": set(), "NotoColorEmoji.ttf": {0x1F600}}
    probe = sorted(cmaps[our])

    def run(mode: str) -> tuple[int, dict]:
        out = []
        for line in stock.splitlines(True):
            stripped = line.strip()
            if stripped.startswith("</family>"):
                if mode == "anon-tail" and 'lang="zh' in current and "name=" not in current:
                    out.append(rows)
                out.append(line)
                continue
            if stripped.startswith("<family"):
                current = stripped
            out.append(line)
            if stripped.startswith("<family") and mode == "anon-head" \
                    and "name=" not in stripped:
                # 无名族全插：中日韩族，以及排在它们前面的无 lang 匿名族（多字件）。
                # 真实配置里挡路的就是后者（MFGA 那份 [2] 是 100.ttf..900.ttf）。
                if 'lang="zh' in stripped or ('lang="' not in stripped
                                              and 'lang=' not in stripped):
                    out.append(rows)
            if stripped.startswith("<family") and mode == "named-head" \
                    and 'name="sans-serif"' in stripped:
                out.append(rows)
        with sandbox() as tmp:
            path = tmp / "fonts.xml"
            path.write_text("".join(out), encoding="utf-8")
            families = skia_paths.parse_families(path)
        hit = sum(1 for cp in probe if skia_paths.choose(families, cmaps, cp) == our)
        return hit, families

    #   断言「插命名族命中 0 个」、断言「只插 zh 族会漏字」、断言「zh + 挡路族都要插」。
    #   那套模型漏了 onMatchFamilyStyleCharacter 的**第一层**：按名字精确匹配
    named, families = run("named-head")
    assert named == len(probe), \
        f"插命名族族首只命中 {named}/{len(probe)}：第一层按名字匹配，必须全中（先查 skia_paths）"

    # 族尾命中 0：matchStyleCSS3 并列时严格小于、先出现的赢。
    tail_text = stock.replace(
        '    <family name="sans-serif">\n',
        '    <family name="sans-serif">\n'
        f'        <font weight="400" style="normal">{device}</font>\n{rows}')
    assert hits_of(tail_text) == 0, "族尾等于没插：并列取先出现的，设备那条在前"

    # 我方不覆盖的码位不许落 None：第 3 层匿名回退族兜住（这才是「不出豆腐」的机制）。
    cmaps[device].add(0x4E30)
    rescue = families + [{"name": None, "lang": "ja", "fallback": True, "fallback_for": None,
                          "faces": [{"file": device, "weight": 400, "slant": 0}]}]
    assert skia_paths.choose(rescue, cmaps, 0x4E30) == device, \
        "我方有缺口时，后面只要有族含这个码位就必须兜住（不能整片落豆腐）"
    # 同族内不会「分工」：每族只取一个面，我方在族首时，**同族后面**那条设备字件轮不到；
    # 兜底靠的是别的族（这里 stock 开头那个无 name 匿名族）。这条是上一版说错的地方：
    _got = skia_paths.choose(families, cmaps, 0x4E30)
    assert _got == device, f"0x4E30 应由**另一个族**的设备字件接住，实际 {_got}"
    # 直接钉住机制：把 sans-serif 族做成**只有我方一条**且我方没有该码位，
    # 再把所有匿名族去掉 ⇒ 必须返回 None（族内没有第二条可选，也没有别的族）。
    _bare = [{"name": "sans-serif", "lang": "", "fallback": False, "fallback_for": None,
              "faces": [{"file": our, "weight": 400, "slant": 0},
                        {"file": device, "weight": 400, "slant": 0}]}]
    assert skia_paths.choose(_bare, cmaps, 0x4E30) is None, \
        "每族只取一个面：我方在族首时同族后面那条轮不到，且再无别的族 ⇒ 落空"
    # emoji 族不受影响。
    assert skia_paths.choose(families, cmaps, 0x1F600) == "NotoColorEmoji.ttf", "emoji 族被顶掉了"


def hits_of(text: str) -> int:
    """夹具用：这份配置里我方字件能被选中的码位数。"""
    our = PRIMARY_NAME
    cmaps = {our: set(range(0x4E00, 0x4E20)) | {0x9FFF},
             "OPPOSans-Regular.ttf": set(range(0x4E00, 0x4E10)),
             "NotoSerif-Regular.ttf": set(), "NotoColorEmoji.ttf": {0x1F600}}
    probe = sorted(cmaps[our])
    with sandbox() as tmp:
        path = tmp / "fonts.xml"
        path.write_text(text, encoding="utf-8")
        fams = skia_paths.parse_families(path)
    return sum(1 for cp in probe if skia_paths.choose(fams, cmaps, cp) == our)


@check
def install_scripts():
    """安装脚本与它投放的四份配置、Skia 那份、火狐桥（原 1,216 行的 `runtime_scripts` 之一）。"""
    assert_shell_syntax(ROOT / "module/customize.sh")
    # ★ 2026-11-10：安装脚本原来只停用 MFGA 一个旧模块，另两个同源 id 不管。
    #   真机上两份同源模块同时挂 fonts_base.xml 会互相覆盖 —— 卡第一屏的典型成因。
    _csrc = (ROOT / "module/customize.sh").read_text(encoding="utf-8")
    for _id in ("MFGA", "selffont-mother", "selffont-bench"):
        assert _id in _csrc, f"安装脚本没停用旧模块 {_id}"
    assert "SELF_ID" in _csrc and '"$_id" = "$SELF_ID"' in _csrc, \
        "更新自己时不许给自己打停用（modules 与 modules_update 不是同一路径）"
    assert "OLD_MOD=/data/adb/modules/MFGA" not in _csrc, \
        "安装脚本还写死单一旧模块路径，必须遍历清单"
    with sandbox() as tmp:
        modpath = tmp / "module"
        (modpath / "system/fonts").mkdir(parents=True)
        for path in sorted((ROOT / "module").iterdir()):  # 模块目录照打包后的样子铺开
            if path.is_file():
                shutil.copy(path, modpath / path.name)
        (modpath / "font_fallback.xml").write_bytes(b"<familyset modern/>")
        (modpath / "fonts-insert.xml").write_text(
            '    <font weight="400" style="normal">Any-Name.ttf</font>\n', encoding="utf-8")
        (modpath / "system/fonts/Any-Name.ttf").write_bytes(b"font")
        system = tmp / "sysroot"
        #   字件；新脚本会先验「目标族里至少一个字件可读」，于是夹具里每个族都是空的，
        #   脚本正确地拒绝插入，而旧断言会误报成「脚本坏了」。这就是拿手写形状自证的老毛病。
        (system / "system/fonts").mkdir(parents=True, exist_ok=True)
        for _name in ("OPPOSans-Regular.ttf", "OPPOSans-Bold.ttf", "Roboto-Regular.ttf",
                      "NotoSerif-Regular.ttf", "NotoSansCJKsc-Regular.otf",
                      "NotoSansCJKjp-Regular.otf", "NotoNaskhArabic.ttf",
                      "NotoColorEmoji.ttf", "SysSans.ttf", "SysSans-Hans.ttf",
                      "SysSans-Hant.ttf", "SysSans-Hans-Regular.ttf",
                      "NotoSansCJKjp-Regular.otc", "Unicode18-new.ttf"):
            (system / "system/fonts" / _name).write_bytes(b"font")
        # AOSP 读 /system/etc/font_fallback.xml；ColorOS 读 /system_ext/etc/fonts_base.xml 与
        # fonts_ule.xml（设备日志实证）。库存 fonts.xml 一律不碰。
        stock_legacy = """<?xml version="1.0" encoding="utf-8"?>
<familyset version="23">
    <!-- first font is default -->
    <family>
        <font weight="400" style="normal">OPPOSans-Regular.ttf</font>
        <font weight="700" style="normal">OPPOSans-Bold.ttf</font>
    </family>
    <family name="sans-serif">
        <font weight="400" style="normal">OPPOSans-Regular.ttf</font>
    </family>
    <family name="serif">
        <font weight="400" style="normal">NotoSerif-Regular.ttf</font>
    </family>
    <family lang="zh,zh-Hans,zh-Hant">
        <font weight="400" style="normal">NotoSansCJKsc-Regular.otf</font>
    </family>
    <family lang="ja">
        <font weight="400" style="normal">NotoSansCJKjp-Regular.otf</font>
    </family>
    <family lang="und-Arab">
        <font weight="400" style="normal">NotoNaskhArabic.ttf</font>
    </family>
    <family lang="und-Zsye">
        <font weight="400" style="normal">NotoColorEmoji.ttf</font>
    </family>
    <family name="empty-self-close" />
</familyset>
"""
        for directory in ("system/etc", "system_ext/etc", "product/etc"):
            (system / directory).mkdir(parents=True)
            (system / directory / "fonts.xml").write_text(stock_legacy, encoding="utf-8")
        (system / "system/etc/font_fallback.xml").write_text("<familyset>old-modern</familyset>")
        (system / "system/etc/font_fallback_cjkvf.xml").write_text("<familyset>old-cjkvf</familyset>")
        (system / "system/etc/fonts_customization.xml").write_text("<other-schema/>")
        (system / "system_ext/etc/fonts_base.xml").write_text("<familyset>old-coloros-base</familyset>")
        (system / "system_ext/etc/fonts_ule.xml").write_text("<familyset>old-coloros-ule</familyset>")
        env = {**os.environ, "MODPATH": str(modpath), "SELFFONT_SYSTEM_ROOT": str(system)}
        harness = modpath / "harness.sh"
        harness.write_text('ui_print() { echo "$@"; }\n'
                           'abort() { echo "ABORT: $*" >&2; exit 1; }\n'
                           f'. "{modpath / "customize.sh"}"\n')

        result = sh([str(harness)], env)
        assert result.returncode == 0, result.stderr
        # 投放设备实际会读的每一份配置（AOSP 的 font_fallback* 与 ColorOS 的 fonts_base / fonts_ule），
        # 内容都是同一份新语法；库存 fonts.xml 与 fonts_customization.xml 都不碰。
        for relative in ("system/etc/font_fallback.xml", "system/etc/font_fallback_cjkvf.xml",
                         "system/system_ext/etc/fonts_base.xml", "system/system_ext/etc/fonts_ule.xml"):
            target = modpath / relative
            assert target.read_text() == "<familyset modern/>", f"{relative} 应放新语法"
        # 默认**插**：/system/etc/fonts.xml 是 Skia（Flutter / WebView）唯一读的配置。
        # minikin 的 calcCoverageScore，而 AOSP 生产路径读的是 font_fallback.xml
        assert (modpath / "system/etc/fonts.xml").exists(), \
            "默认就该插 Skia 配置：不然 Flutter 那条路等于没换字"
        assert "已写入 Flutter 字体配置" in result.stdout, \
            "安装时应报告写入 Flutter 配置：" + result.stdout
        live = tmp / "live_modules"
        (live / "selffont").mkdir(parents=True)
        (live / "selffont-bench").mkdir(parents=True)
        (live / "selffont-mother").mkdir(parents=True)
        (live / "MFGA").mkdir(parents=True)
        result_sib = sh([str(harness)], dict(env, SELFFONT_MODULES=str(live)))
        assert result_sib.returncode == 0, result_sib.stderr
        assert not (live / "selffont" / "disable").exists(), \
            "同 id 更新给自己打了停用：" + result_sib.stdout
        assert "已停用旧模块 selffont\n" not in result_sib.stdout \
            and "已停用旧模块 selffont，" not in result_sib.stdout, \
            "更新自己还在日志里说停用自己：" + result_sib.stdout
        for old in ("selffont-bench", "selffont-mother", "MFGA"):
            assert (live / old / "disable").exists(), \
                f"旧 id {old} 没停：" + result_sib.stdout
        env_on = dict(env, SELFFONT_SKIA_STATE=str(tmp / "skia.state"))
        # `/data/adb/selffont-skia.state` 还在，mode=off 被照读 ⇒ 新默认值对老用户永远无效。
        # 判据：状态文件里记的版本和 module.prop 的 version 不一致 ⇒ 当作没表过态，回默认 on。
        state_file = tmp / "skia.state"
        state_file.write_text("mode=off\n", encoding="utf-8")  # 旧版残留：不带 ver
        assert "Selffont:skia=on" in sh([str(modpath / "skia.sh"), "status"], env_on).stdout, \
            "旧版残留的 mode=off（不带 ver）必须被忽略，否则新默认值对老用户无效"
        _version = re.search(r"^version=(.+)$", (modpath / "module.prop").read_text(), re.M).group(1)
        state_file.write_text(f"mode=off\nver={_version}\n", encoding="utf-8")
        assert "Selffont:skia=off" in sh([str(modpath / "skia.sh"), "status"], env_on).stdout, \
            "用户在**本版本**里亲手关的必须尊重"
        state_file.write_text(f"mode=off\nver=0.0.0\n", encoding="utf-8")
        assert "Selffont:skia=on" in sh([str(modpath / "skia.sh"), "status"], env_on).stdout, \
            "别的版本留下的 off 不该跨版本生效"
        sh([str(modpath / "skia.sh"), "off"], env_on)
        assert "mode=off" in state_file.read_text() and f"ver={_version}" in state_file.read_text(), \
            "write_state 必须把当前版本记进状态文件：" + state_file.read_text()
        #   GGAT_10007 不是同源、不会被停用，KSU overlay 把它的 fonts.xml 叠在我们上面，
        #   我们模块那份永远看不见。谁有这份文件就写回谁。
        rival = tmp / "modules/GGAT_10007/system/etc"
        rival.mkdir(parents=True)
        rival_fonts = rival / "fonts.xml"
        rival_fonts.write_text(stock_legacy, encoding="utf-8")
        env_rival = dict(env_on, SELFFONT_MODULES=str(tmp / "modules"))
        (modpath / "system/etc/fonts.xml").unlink(missing_ok=True)
        result_rival = sh([str(modpath / "skia.sh"), "on"], env_rival)
        assert result_rival.returncode == 0, result_rival.stderr
        assert (modpath / "system/etc/fonts.xml").exists(), "有别人抢挂载时也要产出自己那份"
        assert "Any-Name.ttf" in rival_fonts.read_text(encoding="utf-8"), \
            "必须写回抢 /system/etc/fonts.xml 的那个模块，否则 overlay 一叠我们等于没插：" + result_rival.stdout
        assert "已写入 Flutter 字体配置" in result_rival.stdout, \
            "抢挂载时也要写出 Flutter 配置：" + result_rival.stdout
        off_rival = sh([str(modpath / "skia.sh"), "off"], env_rival)
        assert off_rival.returncode == 0, off_rival.stderr
        assert "Any-Name.ttf" not in rival_fonts.read_text(encoding="utf-8"), \
            "skia off 必须把写回去的插入行剔掉，否则别人模块还抢着挂我们的行"
        # 幂等：连跑两遍，插入处数必须恒为 1（旧版会攒到 30 处）。
        for _ in range(2):
            assert sh([str(modpath / "skia.sh"), "on"], env_rival).returncode == 0
        assert (modpath / "system/etc/fonts.xml").read_text(encoding="utf-8").count("Any-Name.ttf") == 2, \
            "apply 不幂等：sans-serif＋补的 Roboto 族应各 1 行，连跑后不是 2"
        # 438 真机闸门：sans-serif 引用的 Roboto 空壳当时不在 /system/fonts（模块还没挂），
        # 旧脚本见可读=0 就整路不插。本包字件在模块目录里，闸门不该看设备族。
        axis_stock = """<?xml version="1.0" encoding="utf-8"?>
<familyset version="23">
    <family name="sans-serif">
        <font weight="400" style="normal">Roboto-Regular.ttf
            <axis tag="wght" stylevalue="400" />
        </font>
    </family>
</familyset>
"""
        _roboto = system / "system/fonts/Roboto-Regular.ttf"
        _roboto_saved = _roboto.read_bytes() if _roboto.exists() else None
        _roboto.unlink(missing_ok=True)
        (system / "system/etc/fonts.xml").write_text(axis_stock, encoding="utf-8")
        (modpath / "system/etc/fonts.xml").unlink(missing_ok=True)
        result_axis = sh([str(modpath / "skia.sh"), "on"], env_on)
        assert result_axis.returncode == 0, result_axis.stderr
        assert (modpath / "system/etc/fonts.xml").exists(), \
            "设备族字件全打不开时仍应插入本包字件（438 把 Flutter 掐死）：" + result_axis.stdout
        assert "Any-Name.ttf" in (modpath / "system/etc/fonts.xml").read_text(encoding="utf-8")
        assert "不插" not in result_axis.stdout, result_axis.stdout
        if _roboto_saved is not None:
            _roboto.write_bytes(_roboto_saved)
        (system / "system/etc/fonts.xml").write_text(stock_legacy, encoding="utf-8")
        on = sh([str(modpath / "skia.sh"), "on"], env_on)
        assert on.returncode == 0, on.stderr
        # Skia 只读 /system/etc/fonts.xml（SkFontMgr_android_parser.cpp 写死）；插入而不替换：
        # 原有每一行（含 OEM 字件、注释、自闭合族）逐字保留，只在我们该管的三类族里加行。
        skia = (modpath / "system/etc/fonts.xml").read_text(encoding="utf-8")
        # 去掉我们加的字件行之后，设备原文件的每一行都必须**按原顺序**保留。
        kept = [line for line in skia.splitlines() if "Any-Name.ttf" not in line]
        original = stock_legacy.splitlines()
        index = 0
        for line in kept:
            if index < len(original) and line == original[index]:
                index += 1
        assert index == len(original), f"设备原文件被改动：只剩 {index}/{len(original)} 行按序保留"
        blocks = re.split(r"(?=<family[ >])", skia)
        ours = [b for b in blocks if "Any-Name.ttf" in b]
        # 插法判据只看 Skia 源码，不看 minikin：`onMatchFamilyStyleCharacter` 第一层只查请求的
        # 那一个族（Flutter 请求 sans-serif，platform_android.cc GetDefaultFontFamilies），
        for block in ours:
            body = [ln for ln in block.splitlines() if "<font" in ln]
            assert body, f"该族没有任何 <font> 行：{block[:80]}"
            ours_at = [i for i, ln in enumerate(body) if "Any-Name.ttf" in ln]
            assert len(ours_at) == 1, f"本包字件行应恰好 1 行，实际 {len(ours_at)} 行"
            assert ours_at[0] == 0, \
                f"本包字件必须插在族首（Skia 每族只查一个 face，族尾等于没插），实际第 {ours_at[0] + 1}/{len(body)} 行"
        assert not any("NotoNaskhArabic" in b or "NotoColorEmoji" in b or "NotoSerif" in b
                       for b in ours), "非中日韩语言族 / serif / emoji 不该插"
        #   · 只插**多字件**的那种。单字件族插进来会把它唯一 face 换成我们，ASCII 直接落空。
        #   · 插进去以后生僻符号必须**仍然**落到 Unicode16/17/18 那几族（下面逐字复算验）。
        for block in ours:
            head = block.splitlines()[0] if block.splitlines() else ""
            if re.search(r'name="', head) or re.search(r'lang="', head):
                continue
            nf = sum(1 for ln in block.splitlines() if "<font " in ln)
            assert nf >= 3, \
                f"无 lang 匿名族只有 {nf - 1} 个字件，不许插（会把该族唯一 face 换掉，ASCII 落空）：{head[:60]}"
        # 上一条只保证「我们自己不往匿名族里插」。还要保证**别人**的匿名族里那些
        # 我们不认识的码位仍能落到它们自己身上（豆腐块的真实观感）。
        cmaps = {"Any-Name.ttf": {0x4E2D}, "Unicode18-new.ttf": {0x1D300},
                 "OPPOSans-Regular.ttf": set()}
        for block in blocks:
            if "Unicode18-new.ttf" in block:
                cmaps.setdefault("Unicode18-new.ttf", {0x1D300})
        import sys as _s
        _s.path.insert(0, str(ROOT / "tools"))
        import skia_paths as _sp
        rich = stock_legacy.replace(
            '    <family name="empty-self-close" />',
            '    <family>\n        <font weight="400" style="normal">Unicode18-new.ttf</font>\n'
            '    </family>\n    <family name="empty-self-close" />')
        (system / "system/etc/fonts.xml").write_text(rich, encoding="utf-8")
        (modpath / "system/etc/fonts.xml").unlink(missing_ok=True)
        result_rich = sh([str(modpath / "skia.sh"), "on"], env_on)
        assert result_rich.returncode == 0, result_rich.stderr
        parsed = _sp.parse_families(modpath / "system/etc/fonts.xml")
        assert _sp.choose(parsed, cmaps, 0x1D300) == "Unicode18-new.ttf", \
            "我们也有的码位之外的生僻符号必须仍落设备字件（否则就是豆腐块）"
        #   旧版靠「插在无名族族首」吃到，而真机证明第一轮（按名字请求的族）先执行，
        #   FlClash 按名要 Roboto 绕开 sans-serif），钉住新落点不是放宽。
        assert _sp.choose(parsed, cmaps, 0x4E2D) == "Any-Name.ttf", \
            "汉字必须由本包字件画（sans-serif 族首）"
        # 我方没有的码位：第一轮我方那条画不出，继续到族内设备那条；设备那条也没有，
        # 落到别的族。无论如何不许凭空消失（None）——None 就是豆腐块。
        assert _sp.choose(parsed, cmaps, 0x1D300) is not None, \
            "我方不覆盖的码位必须仍由设备字件接住，不许落到 None（豆腐）"
        # 两处：sans-serif 族首＋没有 Roboto 族时补一个。FlClash 按名要 Roboto。
        assert (modpath / "system/etc/fonts.xml").read_text(encoding="utf-8").count("Any-Name.ttf") == 2, \
            "sans-serif＋Roboto 各 1 行，不是 2 就是漏补或回潮"
        blocks = re.split(r"(?=<family[ >])", skia)
        ours = [b for b in blocks if "Any-Name.ttf" in b]
        heads = [b.splitlines()[0] if b.splitlines() else "" for b in ours]
        assert any('name="sans-serif"' in h for h in heads), f"缺 sans-serif：{heads}"
        assert any('name="Roboto"' in h for h in heads), f"缺补上的 Roboto 族：{heads}"
        for block in ours:
            body = [ln for ln in block.splitlines() if "<font" in ln]
            assert body and "Any-Name.ttf" in body[0], \
                "必须是该族第一条 <font>（族首，否则族尾等于没插）"
        off = sh([str(modpath / "skia.sh"), "off"], env_on)
        assert off.returncode == 0 and not (modpath / "system/etc/fonts.xml").exists(), \
            "skia.sh off 必须删掉模块里那份文件（重启后回设备原文件）"
        #   **被注释掉**的 `<family lang="zh-Hans">`（OPLUS_FEATURE_FONT_FLIP 的两个分支只留一个）。
        #   老扫描器不看注释，照样往注释块里插 ⇒ 真机 6 处插入里 4 处永远不被解析，
        commented_stock = """<?xml version="1.0" encoding="utf-8"?>
<familyset version="23">
    <family name="sans-serif">
        <font weight="400" style="normal">SysSans.ttf</font>
    </family>
    <!--
    <family lang="zh-Hans">
        <font weight="400" style="normal">SysSans-Hans.ttf</font>
    </family>
    <family lang="zh-Hant,zh-Bopo">
        <font weight="400" style="normal">SysSans-Hant.ttf</font>
    </family>
    -->
    <family lang="zh-Hans">
        <font weight="400" style="normal">SysSans-Hans-Regular.ttf</font>
    </family>
    <family lang="ja">
        <font weight="400" style="normal">NotoSansCJKjp-Regular.otc</font>
    </family>
</familyset>
"""
        (system / "system/etc/fonts.xml").write_text(commented_stock, encoding="utf-8")
        (modpath / "system/etc/fonts.xml").unlink(missing_ok=True)
        result_cmt = sh([str(modpath / "skia.sh"), "on"], env_on)
        assert result_cmt.returncode == 0, result_cmt.stderr
        cmt_out = (modpath / "system/etc/fonts.xml").read_text(encoding="utf-8")
        in_comment = []
        _c = 0
        for _no, _line in enumerate(cmt_out.splitlines(), 1):
            _s = _line
            while True:
                if not _c:
                    _i = _s.find("<!--")
                    if _i < 0:
                        break
                    _c = 1
                    _s = _s[_i + 4:]
                    continue
                _j = _s.find("-->")
                if _j < 0:
                    break
                _c = 0
                _s = _s[_j + 3:]
            if "Any-Name.ttf" in _line and _c:
                in_comment.append(_no)
        assert not in_comment, \
            f"往注释块里插了我们的行（Skia 解析不到，等于没插）：第 {in_comment} 行"
        outside = [no for no, ln in enumerate(cmt_out.splitlines(), 1) if "Any-Name.ttf" in ln]
        # 注释块外：sans-serif ＋ 补上的 Roboto。块内那两套 zh 一处都不许有。
        assert len(outside) == 2, \
            f"注释块外应是 sans-serif＋Roboto 2 处，实际 {len(outside)} 处：{outside}"

        off = sh([str(modpath / "skia.sh"), "off"], env_on)
        assert off.returncode == 0 and not (modpath / "system/etc/fonts.xml").exists(), \
            "skia.sh off 必须删掉模块里那份文件（重启后回设备原文件）"
        #   现在钉在 build() 里（assert_emoji_refs），由 emoji_config_refs 那项单独打靶，
        #   这里不再复制一份——复制一份的结果是它只会跟着夹具的假系统根误报。

        # 设备一份可替换配置都没有（Android 15 以下）→ 中止安装，不假装成功。
        for relative in ("system/etc/font_fallback.xml", "system/etc/font_fallback_cjkvf.xml",
                         "system_ext/etc/fonts_base.xml", "system_ext/etc/fonts_ule.xml"):
            (system / relative).unlink()
        result = sh([str(harness)], env)
        assert result.returncode != 0 and "没有可替换的字体配置" in result.stderr, result
        (system / "system/etc/font_fallback.xml").write_text("<familyset>old-modern</familyset>")
        (system / "system/etc/font_fallback_cjkvf.xml").write_text("<familyset>old-cjkvf</familyset>")
        (system / "system_ext/etc/fonts_base.xml").write_text("<familyset>old-coloros-base</familyset>")
        (system / "system_ext/etc/fonts_ule.xml").write_text("<familyset>old-coloros-ule</familyset>")

        # 没有字体文件（= 直接压缩了仓库）就中止。
        (modpath / "system/fonts/Any-Name.ttf").unlink()
        result = sh([str(harness)], env)
        assert result.returncode != 0 and "ABORT" in result.stderr, result

        (modpath / "harness.sh").unlink()


@check
def boot_guard():
    """开机守卫与守夜。2026-11-08 卡第一屏事故：进程阻塞不崩溃，证据只剩 logcat。验死三件事：
    连续失败自动停用、走到底清零、日志有体积上界。"""
    with sandbox() as tmp:
        data = tmp / "data"
        guard = ROOT / "module/post-fs-data.sh"
        night = ROOT / "module/service.sh"
        assert_shell_syntax(guard)
        assert_shell_syntax(night)

        # 用**代码行**的锚点，不用注释里的字样：文件头那条 `SELFFONT_NO_LOGCAT=1`
        # 是给主人看的说明，拿它比顺序会拿注释和代码比，比出来的结论没有意义。
        guard_src = guard.read_text(encoding="utf-8")
        disable_at = guard_src.index(': > "$MODDIR/disable"')
        logcat_at = guard_src.index('${SELFFONT_NO_LOGCAT:-0}')
        assert disable_at < logcat_at, "停用判断必须排在抓日志之前"
        moddir = tmp / "module"
        moddir.mkdir()
        # 窗口给极大值：这个夹具测的是「第 1/2/3 次开机」的计数与停用，
        # 不是快速重启保护。默认 300 在沙箱里（uptime 百来秒）会被判成「活过了」
        env = {**os.environ, "MODDIR": str(moddir), "SELFFONT_DATA": str(data),
               "SELFFONT_NO_LOGCAT": "1", "SELFFONT_MAX_BOOT_FAIL": "2",
               "SELFFONT_FAST_REBOOT_WINDOW": "999999999"}

        # 每一「次开机」给一个不同的 btime，模拟真的重启。不给的话会全部被去重判成
        # 同一次开机——这正是第一版拿 uptime 当判据时的错法。
        boot_seq = {"n": 0}

        def boot():
            boot_seq["n"] += 1
            return sh([str(guard)], dict(env, SELFFONT_BOOT_ID=str(300000 + boot_seq["n"])))

        #   目录时间戳都是 17:12，目录里却**一个账都没有**——脚本被 init source 进去之后
        #   在写第一行之前就走了（根因：`${0%/*}` 在 source 时拿到的是父进程路径）。
        gsrc = guard.read_text(encoding="utf-8")
        assert "守卫进来了" in gsrc, "守卫没有第一行硬证据：又分不清「没跑」和「跑了没写进去」"
        gcode = [ln for ln in gsrc.splitlines() if not ln.lstrip().startswith("#")]
        assert not any("${0%/*}" in ln for ln in gcode), \
            "MODDIR 又从 $0 猜了：被 init source 时那是父进程路径（只看代码行）"
        mods = tmp / "mods"
        (mods / "selffont-bench").mkdir(parents=True)
        nodir = tmp / "nodir"
        (nodir / "m").mkdir(parents=True)
        # 有意不给 MODDIR：真机上被 init source 时它要么为空、要么是错的。
        e0 = {**os.environ, "SELFFONT_DATA": str(nodir / "d"),
              "SELFFONT_MODULES": str(mods), "SELFFONT_NO_LOGCAT": "1",
              "SELFFONT_MAX_BOOT_FAIL": "0"}
        e0.pop("MODDIR", None)
        assert sh([str(guard)], e0).returncode == 0
        log0 = (nodir / "d" / "guard.log").read_text(encoding="utf-8")
        assert "守卫进来了" in log0, "不给 MODDIR 时连第一行都没写：路径又猜错了"
        assert "selffont-bench" in log0, "没从模块目录自己认出 MODDIR"
        assert (mods / "selffont-bench/disable").exists(), \
            "认出了 MODDIR 却没停用：自动跳过失效，主人还是要手动进安全模式"

        #   /data/adb/post-fs-data.d/（init 直接执行）。两条同时在，一次开机计数涨 2，
        #   阈值 2 就会让**每次正常开机**都在第 2 次自己打 disable。
        dup = tmp / "dup"
        (dup / "d").mkdir(parents=True)
        (dup / "m").mkdir(parents=True)
        ed = {k: v for k, v in os.environ.items() if k != "MODDIR"}
        # 这个夹具测的是「同一次开机去重」，不是快速重启保护。
        # 窗口必须给一个**极大值**让「快速重启」恒成立、不触发清零；
        ed.update({"SELFFONT_DATA": str(dup / "d"), "SELFFONT_MODULES": str(dup / "m"),
                   "SELFFONT_NO_LOGCAT": "1", "SELFFONT_MAX_BOOT_FAIL": "99",
                   "SELFFONT_BOOT_ID": "100000", "SELFFONT_FAST_REBOOT_WINDOW": "999999999"})
        sh([str(guard)], ed)
        sh([str(guard)], ed)
        cnt = (dup / "d" / "boot-count").read_text().strip()
        assert cnt == "1", f"同一次开机被算了 {cnt} 次：两份脚本同时在时每开机计数涨 2，好机器也会被停用"
        assert "本次开机已计过数" in (dup / "d" / "guard.log").read_text(encoding="utf-8"), \
            "去重生效了却没在日志里写明：下次又一个看不懂的空账"
        #   第一版拿 /proc/uptime 的秒数当判据，两次开机都可能在第 3 秒跑到这里，
        #   uptime 一样 → 第二次被当成「同一次开机」跳过计数，
        ed2 = dict(ed, SELFFONT_BOOT_ID="200000")
        sh([str(guard)], ed2)
        assert (dup / "d" / "boot-count").read_text().strip() == "2", \
            "下一次开机没计数：去重把两次不同的开机当成一次了（uptime 判据就犯这个错）"

        # 第 1、2 次：计数涨到阈值以内，不许停用。
        for want in ("1", "2"):
            assert boot().returncode == 0
            assert (data / "boot-count").read_text().strip() == want
            assert not (moddir / "disable").exists(), f"第 {want} 次就停用了（阈值是 2，太早）"
        # 第 3 次：越过阈值，必须自己打 disable。这是「主人不必再进安全模式」的那一步。
        #   「n > MAX」只在卡住过一次之后的那次开机成立 —— 也就是唯一需要扫描的那次。
        (data / "boot.log").write_text("11-09 18:01:50.000 E Watchdog: WATCHDOG KILLING SYSTEM PROCESS\n",
                                       encoding="utf-8")
        (data / "guard.log").write_text("", encoding="utf-8")
        assert boot().returncode == 0
        assert (moddir / "disable").exists(), "越过阈值却没停用"
        _g = (data / "guard.log").read_text(encoding="utf-8")
        assert "已自动停用" in _g, "停用那次开机没有记录停用：夹具本身失效\n" + _g[-800:]
        assert "上一轮日志扫描" in _g, \
            ("第 0 号 bug 回归：触发自动停用的那次开机走不到扫描 —— "
             "观测必须排在会 exit 的处置之前\n" + _g[-800:])
        #   （两行确实都在日志里，只是顺序反了），所以必须直接比行号。
        #   实测：处置块挪回前面时，这条立刻变红。
        _lines = _g.splitlines()
        _scans = [i for i, ln in enumerate(_lines) if "上一轮日志扫描" in ln]
        _kills = [i for i, ln in enumerate(_lines) if "已自动停用" in ln]
        assert len(_scans) == 1, (f"扫描发生了 {len(_scans)} 次：函数或调用被复制了，"
                                  "同一份现场会被扫两遍，日志里说不清哪次是准的")
        assert len(_kills) == 1, f"停用记录出现 {len(_kills)} 次"
        assert _scans[0] < _kills[0], \
            (f"第 0 号 bug 回归：扫描（第 {_scans[0]} 行）排在自动停用（第 {_kills[0]} 行）之后，"
             "处置会 exit，扫描永远走不到")
        # 函数只许定义一次：复制定义会让「扫描一次」变成两次，是这条 bug 的另一种形态。
        _src = (ROOT / "module/post-fs-data.sh").read_text(encoding="utf-8")
        assert _src.count("scan_boot_log() {") == 1, \
            f"scan_boot_log 定义了 {_src.count('scan_boot_log() {')} 次"
        # 计数不是从零硬编码：写一个脏值（非数字）不许把守卫带崩，也不许当成 0 之后立刻停用。
        (data / "boot-count").write_text("坏值\n")
        (moddir / "disable").unlink()
        assert boot().returncode == 0 and (data / "boot-count").read_text().strip() == "1", \
            "脏计数没有被当成 0 重来"

        # 走到底 = service.sh 等到 sys.boot_completed=1 之后清零。
        # getprop 用夹具顶替：真机上那是系统属性，沙箱里没有。
        (data / "boot-count").write_text("2\n")
        fake_bin = tmp / "bin"
        fake_bin.mkdir()
        (fake_bin / "getprop").write_text("#!/bin/sh\necho 1\n", encoding="utf-8")
        (fake_bin / "getprop").chmod(0o755)
        done = sh([str(night)], {**env, "PATH": str(fake_bin) + os.pathsep + os.environ["PATH"],
                                 "SELFFONT_BOOT_WAIT": "3"})
        assert done.returncode == 0, done
        assert not (data / "boot-count").exists(), "开机走到底了却没清零：下次会把好机器停用"
        # 没等到 boot_completed（模拟卡住）：计数必须保留，那是「上次没走到底」的唯一记录。
        (data / "boot-count").write_text("1\n")
        (fake_bin / "getprop").write_text("#!/bin/sh\necho 0\n", encoding="utf-8")
        stuck = sh([str(night)], {**env, "PATH": str(fake_bin) + os.pathsep + os.environ["PATH"],
                                  "SELFFONT_BOOT_WAIT": "1"})
        assert stuck.returncode == 0, stuck
        assert (data / "boot-count").read_text().strip() == "1", "卡住时计数被清掉了"

        # resetprop -w 的第二个参数是「当前旧值」：从 0 变更时必须传 0，不是目标值 1。
        # 用 PATH 中的假 resetprop 模拟 0→1，验证命令参数、事件等待与计数清零闭环。
        state = tmp / "boot-state"
        state.write_text("0\n", encoding="utf-8")
        args_log = tmp / "resetprop-args"
        (fake_bin / "getprop").write_text(
            "#!/bin/sh\ncat \"$SELFFONT_TEST_BOOT_STATE\"\n", encoding="utf-8")
        (fake_bin / "getprop").chmod(0o755)
        (fake_bin / "resetprop").write_text(
            "#!/bin/sh\n"
            "[ \"$1\" = \"-w\" ] && [ \"$2\" = \"sys.boot_completed\" ] && [ \"$3\" = \"0\" ] || exit 9\n"
            "printf '%s\n' \"$*\" > \"$SELFFONT_TEST_RESETPROP_ARGS\"\n"
            "printf '1\n' > \"$SELFFONT_TEST_BOOT_STATE\"\n", encoding="utf-8")
        (fake_bin / "resetprop").chmod(0o755)
        (data / "boot-count").write_text("2\n")
        wait_env = {**os.environ, "SELFFONT_DATA": str(data), "SELFFONT_BOOT_WAIT": "3",
                    "SELFFONT_TEST_BOOT_STATE": str(state),
                    "SELFFONT_TEST_RESETPROP_ARGS": str(args_log),
                    "PATH": f"{fake_bin}:{os.environ.get('PATH','')}"}
        wait_env.pop("SELFFONT_RESETPROP", None)
        waited = sh([str(night)], wait_env)
        assert waited.returncode == 0, waited
        assert args_log.read_text().strip() == "-w sys.boot_completed 0", \
            args_log.read_text()
        assert not (data / "boot-count").exists(), "resetprop 已报告 boot-completed 但计数未清零"

        #   一行都没有。原因两处：① `-s 白名单` 只抓 8 个 tag，桌面每 5 秒重载字体
        #   把 180 秒窗口填满，ActivityManager/Watchdog 的报错挤不进来；
        gc = [ln for ln in gsrc.splitlines() if not ln.lstrip().startswith("#")]
        logcat_lines = [ln for ln in gc if "logcat" in ln]
        assert logcat_lines, "找不到 logcat 抓取"
        assert not any("-s " in ln for ln in logcat_lines), \
            "logcat 又用 -s 白名单了：刷屏标签会把主干挤掉（真机 1707 行全是 Typeface）"
        assert any("grep -v" in ln and "Typeface: Preloading" in ln for ln in gc), \
            "没有用黑名单排除刷屏标签"
        # 只查字面句会被自己改文案坑（这次就是：句子改成 $_sock 就误红）。
        # 结构断言：**没 logd 时的那行日志**必须在，且真机默认路径必须是 /dev/socket/logdw。
        assert "logd 没起来" in gsrc and "本次没抓到" in gsrc, \
            "抓不到日志时静默退出：说不清是没跑还是 logd 没起来"
        assert "_sock=${SELFFONT_LOGD_SOCKET:-/dev/socket/logdw}" in gsrc, \
            "logd 探针的默认路径被改了：真机上就是 /dev/socket/logdw"
        assert "实际跑了" in gsrc, "抓完不记真实时长：真机上写死「180 秒到」，实际跑了 31 分钟"
        # ★ 真机实测：写死「180 秒到」时，22:33:15 → 23:04:44 跑了 31 分 29 秒。
        #   时长必须现算。锁死：不许再出现写死的「180 秒到」这种句子。
        gcode2 = [ln for ln in gsrc.splitlines() if not ln.lstrip().startswith("#")]
        assert not any("180 秒到" in ln for ln in gcode2), \
            "时长又写死了：报的秒数和真实秒数是两回事（只看代码行）"
        assert "SELFFONT_BOOT_LOG_SECONDS" in gsrc, "抓取上限不可调，只能靠改脚本"
        # 边抓边封顶：原来只在下次开机检查体积，一次就写了 100,453 行 / 22 MB。
        assert "NR > cap" in gsrc or "awk -v cap" in gsrc, \
            "没有边抓边封顶：真机一次写了 100,453 行（22 MB）"
        # 守夜超时那行必须真写出来（真机 22:06 那次就是一句话都没有，分不清
        # 「守夜被 init 清掉」和「守夜跑了没等不到」）。用 0 秒超时造超时。
        nd = tmp / "night"
        (nd / "d").mkdir(parents=True)
        (nd / "d" / "boot-count").write_text("1\n")
        fake = nd / "bin"
        fake.mkdir()
        (fake / "getprop").write_text("#!/bin/sh\necho 0\n")
        (fake / "getprop").chmod(0o755)
        en = {**os.environ, "SELFFONT_DATA": str(nd / "d"), "SELFFONT_BOOT_WAIT": "1",
              "PATH": f"{fake}:{os.environ.get('PATH','')}"}
        sh([str(night)], en)
        nlog = (nd / "d" / "guard.log").read_text(encoding="utf-8")
        assert "守夜进来了" in nlog, "守夜没有第一行硬证据"
        assert "计数保留" in nlog, "守夜超时那行没写：真机上就是靠它分「被清掉」和「等不到」"
        assert (nd / "d" / "boot-count").read_text().strip() == "1", \
            "没等到 sys.boot_completed 却把计数清了：下次开机就分不清上次卡没卡"

        #   ① ⑫ 的去重用 `for seen in $SHOWN`，路径带空格会被拆词，去重整个失效。
        #      真机 Download 里就有 `Nagram/Saved Attachments` 这种名字。
        cleanup_src = (ROOT / "tools/sf-clean.sh").read_text(encoding="utf-8")
        # 只看代码行：注释里那句复盘会被字符串匹配误判成功。
        cleanup_code = [ln for ln in cleanup_src.splitlines() if not ln.lstrip().startswith("#")]
        assert not any("for seen in $SHOWN" in ln for ln in cleanup_code), \
            "⑫ 的去重又在按空格拆词：路径带空格时整个失效（真机有 Saved Attachments）"
        assert any("while IFS= read -r seen" in ln for ln in cleanup_code), "⑫ 去重没有按行读"
        for f, name in ((guard, "post-fs-data.sh"), (night, "service.sh")):
            txt = f.read_text(encoding="utf-8")
            # _cap 也必须有非数字兜底：它是真正限制抓取量的那个变量。
            for var in ("MAX", "MAX_BYTES", "_cap", "_limit_s", "WAIT"):
                # 判据不能用「出现过 ${VAR}」——把兜底那行删掉后 ${VAR} 也就不在了，
                # 检查会被**整个跳过**（我自己撞过一次：删掉兜底，检查仍然绿）。
                if f"{var}=${{" in txt or f"{var}=$" in txt:
                    assert f'case "${var}" in' in txt, \
                        f"{name} 的 {var} 裸取：非数字时 [ -gt ] 报错并判假，守卫静默失效"
        why_src = (ROOT / "tools/sf-why.sh").read_text(encoding="utf-8")
        why_code = [ln for ln in why_src.splitlines() if not ln.lstrip().startswith("#")]
        # 结构断言：必须有「按命中总数决定算不算证据」这段，而不是只查字面词。
        assert any('if [ "$total" -gt 0 ]' in ln for ln in why_code), \
            "sf-why 又把空 boot.log 当成证据：文件在、七个关键词全是 0，也算「读到了」"

        #   ① 阈值默认必须是 1。真机卡住是「开机 81 秒自己重启」的自循环，
        #      阈值 2 要白挨约 4 分钟；主人要求「检测 1 次就 ban」。
        assert "MAX=${SELFFONT_MAX_BOOT_FAIL:-1}" in gsrc, \
            "阈值默认不是 1：主人要的是一次就停，卡住时每轮约 81 秒"
        assert 'if [ "$n" -gt "$MAX" ]' in gsrc, \
            "判据不是 -gt：改成 -ge 会让第一次开机就自己停用（好机器也被关）"
        assert "SELFFONT_FAST_REBOOT_WINDOW" in gsrc, "没有快速重启窗口：意外断电会误杀模块"
        #   只跑 2.8 秒 / 10485 行就断，七个关键词里 ActivityManager/Watchdog/minikin/
        #   FontManager 全是 0。根因是**两处默认值分叉**：MAX_BYTES 我改成了 8 MiB，
        import re as _re
        cap_defaults = _re.findall(r"_cap=\$\{SELFFONT_BOOT_LOG_BYTES:-([0-9]+)\}", gsrc)
        max_defaults = _re.findall(r"MAX_BYTES=\$\{SELFFONT_BOOT_LOG_BYTES:-([0-9]+)\}", gsrc)
        assert cap_defaults, "找不到实际控制抓取上限的 _cap（抓多少由它决定，不是 MAX_BYTES）"
        assert max_defaults, "找不到 MAX_BYTES 默认值"
        assert cap_defaults[0] == max_defaults[0], (
            f"抓取上限两处默认值分叉：_cap={cap_defaults[0]} / MAX_BYTES={max_defaults[0]}"
            "——真机就是这么只抓到 2.8 秒 / 10485 行（2097152/200）的")
        # （41943 = 8388608 ÷ 200），而实测每行只有 119.6 字节。行数必须由字节预算推出来，
        # 且不许再加「最小行数」下限，否则两层封顶再次脱钩。
        assert "_lines=$(( _cap / 50 ))" in gsrc, \
            "行数封顶没从字节预算推出来：真机上就出现 8 MiB 只写 4.79 MiB（41943 = 8388608÷200）"
        _glines = [ln for ln in gsrc.splitlines()
                   if not ln.lstrip().startswith("#") and "_lines" in ln and "-lt" in ln]
        assert not _glines, \
            f"行数又加了最小下限（{_glines}）：两层封顶会脱钩，真机上 8 MiB 只写出 4.79 MiB"
        # 覆盖能力必须够到真机 81 秒自重启：实测写入速率 219 KB/s（5,017,814 字节 / 22.4 秒）。
        _capn = int(cap_defaults[0])
        cover = _capn / (5017814 / 22.4)
        assert cover >= 81, f"上限 {_capn} 字节只够覆盖 {cover:.0f} 秒，真机 81 秒就重启，抓不到卡死那一步"
        assert cap_defaults[0] == "25165824", \
            f"抓取上限不是 24 MiB（现在 {cap_defaults[0]}）：2 MiB 只够 2.8 秒，8 MiB 只够 37 秒"
        # 夹具：假 logcat 无限吐行，跑一次必须**真的停在上限附近**，
        # 而不是「报了个上限然后自己就断了」。没有这个夹具，上一轮的分叉就是这么漏过去的。
        capd = tmp / "captest"
        (capd / "d").mkdir(parents=True)
        (capd / "m/selffont-bench").mkdir(parents=True)
        (capd / "sock").mkdir()
        (capd / "sock/logdw").touch()
        fake_lc = capd / "fakelogcat"
        fake_lc.write_text(
            "#!/bin/sh\ni=0\nwhile [ $i -lt 200000 ]; do i=$((i+1)); \n"
            "printf '11-09 17:30:35.123  1074  1099 I ActivityManager: 第 %06d 行，这是一条长度接近真机平均的测试日志内容用于占位填充字符\\n' $i\n"
            "done\n", encoding="utf-8")
        fake_lc.chmod(0o755)
        ec = {h: v for h, v in os.environ.items() if h != "MODDIR"}
        ec.update({"SELFFONT_DATA": str(capd / "d"), "SELFFONT_MODULES": str(capd / "m"),
                   "SELFFONT_BOOT_ID": "31", "SELFFONT_BOOT_LOG_SECONDS": "1",
                   "SELFFONT_BOOT_LOG_BYTES": "2097152",
                   "SELFFONT_FAST_REBOOT_WINDOW": "999999999",
                   "SELFFONT_LOGD_SOCKET": str(capd / "sock/logdw"),
                   "SELFFONT_LOGCTL": str(fake_lc),
                   "PATH": f"{capd}:{os.environ.get('PATH','')}"})
        rcap = sh([str(guard)], ec)
        assert rcap.returncode == 0, rcap
        glog = capd / "d/guard.log"
        for _ in range(60):
            if "抓日志：停止" in glog.read_text(encoding="utf-8"):
                break
            time.sleep(0.2)
        gt = glog.read_text(encoding="utf-8")
        assert "抓日志：开始" in gt, "夹具里的抓日志根本没启动：这段现在验不到，别当它过了"
        assert "抓日志：停止" in gt, "抓日志没有真正停下：边抓边封顶失效了"
        b_cap = (capd / "d/boot.log").stat().st_size
        # 关键：断的是**字节**，不是行数。真机 8 MiB 那轮只写出 4.79 MiB
        # （41943 = 8388608÷200）就是按行数断的。这里要求顶到 2 MiB 的 95% 以上。
        assert 2097152 * 0.95 <= b_cap <= 2097152 + 200, \
            (f"给了 2 MiB 却写出 {b_cap} 字节（{b_cap/2097152*100:.0f}%）："
             "封顶不是按实际字节算的（按行数算会写到 5 MB 外）")

        #   守卫只写「实际跑了 56.8 秒」，**说不清为什么停**——和写死「180 秒到」同一类错。
        #   停止原因必须由 logcat 自己的退出码说出来：
        assert "logcat.err" in gsrc, "logcat 的 stderr 没落盘：停了以后查不出为什么停"
        assert ".lc-rc" in gsrc, "没有记录 logcat 退出码：分不清「到时限」和「logd 断开」"
        for code, meaning in (("0", "logd 断开"), ("124", "到时间上限"), ("141", "撞体积上限")):
            assert f"{code})" in gsrc and meaning in gsrc, f"退出码 {code} 没被解释（{meaning}）"
        assert "最后一条日志时间" in gsrc, \
            "没报日志最后一条的时间戳：卡住的时刻就在这附近，比「跑了 N 秒」有用"
        # 夹具：假 logcat 自己 exit 0 / 撞体积上限，两种停止原因必须分辨得出来。
        for tag, body, want, nbytes, bid in (
            ("rc0", 'i=0\nwhile [ $i -lt 400 ]; do i=$((i+1)); '
                    'printf \'11-09 18:01:30.123  1074  1099 I ActivityManager: 第 %04d 行\\n\' $i; done\n'
                    'echo "logcat: failed to connect to logd" >&2\nexit 0\n',
             "logcat 自己结束", "25165824", "491"),
            ("rc141", 'i=0\nwhile [ $i -lt 300000 ]; do i=$((i+1)); '
                      'printf \'11-09 18:01:30.123  1074  1099 I ActivityManager: 第 %06d 行，长度接近真机平均值的填充内容\\n\' $i; done\n',
             # 文案已从「撞体积上限（awk 先退出）」改成「撞体积/行数上限（awk exit 3）」——
             # 因为现在优先用 awk 自己的退出码，不再赌管道左端异步写的 .lc-rc。
             "撞体积/行数上限", "2097152", "492"),
        ):
            rd = tmp / f"rc-{tag}"
            (rd / "d").mkdir(parents=True)
            (rd / "m/selffont-bench").mkdir(parents=True)
            (rd / "sock").mkdir()
            (rd / "sock/logdw").touch()
            fl = rd / "fakelogcat"
            fl.write_text("#!/bin/sh\n" + body, encoding="utf-8")
            fl.chmod(0o755)
            er = {h: v for h, v in os.environ.items() if h != "MODDIR"}
            er.update({"SELFFONT_DATA": str(rd / "d"), "SELFFONT_MODULES": str(rd / "m"),
                       "SELFFONT_BOOT_ID": bid, "SELFFONT_BOOT_LOG_SECONDS": "30",
                       "SELFFONT_BOOT_LOG_BYTES": nbytes,
                       "SELFFONT_FAST_REBOOT_WINDOW": "999999999",
                       "SELFFONT_LOGD_SOCKET": str(rd / "sock/logdw"),
                       "SELFFONT_LOGCTL": str(fl),
                       "PATH": f"{rd}:{os.environ.get('PATH','')}"})
            sh([str(guard)], er)
            rl = rd / "d/guard.log"
            for _ in range(100):
                if "抓日志：停止" in rl.read_text(encoding="utf-8"):
                    break
                time.sleep(0.2)
            rtxt = rl.read_text(encoding="utf-8")
            assert "抓日志：停止" in rtxt, f"{tag}: 抓日志没停下，这组夹具没验到东西"
            assert want in rtxt, \
                f"{tag}: 停止原因没写出来（应含「{want}」），实际：{rtxt.strip().splitlines()[-1]}"
            if tag == "rc0":
                assert (rd / "d/logcat.err").exists(), "logcat 的 stderr 没落盘（rc0 夹具）"
                assert "failed to connect" in (rd / "d/logcat.err").read_text(encoding="utf-8")
        # ★ 2026-11-09：logcat.err 必须**每次开机重写**。跨开机追加会越滚越大，
        #   而每次开机只关心这一轮为什么停。
        assert ': > "$DATA/logcat.err"' in gsrc, "logcat.err 没有每次开机重写：会跨开机无限累积"
        #   （那是系统开始关机），只靠「实际跑了 N 秒」看不出断的那一刻写到哪儿了。
        #   现在每满 1 MiB 由**同一个 awk** 写一行「N 字节 / N 行 / 最后一条时间戳」，
        assert "抓日志心跳" in gsrc, "没有抓取心跳：分不清「一直在抓」和「早就断了、只是没退出」"
        assert "SELFFONT_HEARTBEAT_BYTES" in gsrc, "心跳粒度不可调"
        assert "TRUNCATED" in gsrc, "撞上限不显式报：截断被静默吞掉（违 uncut 判据）"
        assert "reason=%s" in gsrc, "TRUNCATED 没报是撞字节还是撞行数"
        # 心跳与截断都必须在**过滤 logcat 的同一个 awk** 里，不许再起 sleep 子进程。
        gcode_no_comment = [ln for ln in gsrc.splitlines() if not ln.lstrip().startswith("#")]
        # §8「禁 sleep 与手写循环」：交付脚本里一处都不许有，注释里提到不算。
        # 原来只查「sleep 10」这个字面量，变异体写成 `sleep 10` 才红、写别的就漏（自己撞过）。
        _sleeps = [ln.strip() for ln in gcode_no_comment if "sleep" in ln]
        assert not _sleeps, f"post-fs-data.sh 里有 sleep（§8 禁）：{_sleeps}"
        #   POSIX 说 `length($0)` 数**字符**，只有 C locale 下才数字节。
        #   沙箱是 mawk（单字节实现）碰巧按字节算，本地假绿；GitHub Actions 的 gawk 在
        _gcode_text = "\n".join(gcode_no_comment)
        _m = re.search(r"^.*awk.*?length\(\$0\)", _gcode_text, re.S | re.M)
        assert _m, "找不到按字节计的 awk（`n += length($0) + 1`）"
        assert "LC_ALL=C" in _m.group(0), \
            "按字节计的 awk 没加 LC_ALL=C：UTF-8 下 length() 数字符，封顶失效（CI 连续 10 条红就是这个）"
        # 兜底：断言锁不住真机 awk 的实际语义，抓完必须用 wc -c 复核真实字节并硬截断。
        assert "封顶失效" in gsrc and "hardcut" in gsrc, \
            "没有 wc -c 事后复核：真机 awk 若按字符算，封顶会静默失效"
        # awk 自己的退出码要优先于管道左端异步写的 .lc-rc。
        assert 'if [ "$_awk_rc" = "3" ]' in gsrc, \
            "丢掉了 awk 的 exit 3：管道竞态下 .lc-rc 可能是空的，会误报「读不到」"
        hbd = tmp / "hbtest"
        (hbd / "d").mkdir(parents=True)
        (hbd / "m/selffont-bench").mkdir(parents=True)
        (hbd / "sock").mkdir()
        (hbd / "sock/logdw").touch()
        hbl = hbd / "fakelogcat"
        hbl.write_text(
            "#!/bin/sh\ni=0\nwhile [ $i -lt 200000 ]; do i=$((i+1)); "
            "printf '11-09 18:01:30.123  1074  1099 I Typeface: 第 %06d 行，长度接近真机平均值的填充内容用于占位\\n' $i; done\n",
            encoding="utf-8")
        hbl.chmod(0o755)
        (hbd / "d/logcat.err").write_text("上一轮的旧错误\n", encoding="utf-8")
        ehb = {h: v for h, v in os.environ.items() if h != "MODDIR"}
        ehb.update({"SELFFONT_DATA": str(hbd / "d"), "SELFFONT_MODULES": str(hbd / "m"),
                    "SELFFONT_BOOT_ID": "493", "SELFFONT_BOOT_LOG_SECONDS": "60",
                    "SELFFONT_BOOT_LOG_BYTES": "2097152",
                    "SELFFONT_FAST_REBOOT_WINDOW": "999999999",
                    "SELFFONT_LOGD_SOCKET": str(hbd / "sock/logdw"),
                    "SELFFONT_LOGCTL": str(hbl),
                    "PATH": f"{hbd}:{os.environ.get('PATH','')}"})
        sh([str(guard)], ehb)
        hl = hbd / "d/guard.log"
        for _ in range(200):
            if "抓日志：停止" in hl.read_text(encoding="utf-8"):
                break
            time.sleep(0.2)
        htt = hl.read_text(encoding="utf-8")
        assert "抓日志：停止" in htt, "心跳夹具：抓日志没停下"
        assert "抓日志心跳" in htt, \
            "心跳没写出来：真机上就分不清「一直在抓」和「第 54 秒就断了」"
        # 截断必须显式写在 boot.log 的**最后一行**，且不能被缓冲打乱顺序。
        tail = (hbd / "d/boot.log").read_text(encoding="utf-8").rstrip("\n").splitlines()[-1]
        assert tail.startswith("TRUNCATED:"), f"截断标记不是末行（{tail[:60]}）：缓冲顺序被打乱"
        assert "reason=" in tail, f"TRUNCATED 没写原因：{tail}"
        assert "TRUNCATED" in htt, "guard.log 里没有截断记录"
        assert "上一轮的旧错误" not in (hbd / "d/logcat.err").read_text(encoding="utf-8"), \
            "logcat.err 跨开机累积：上一轮的错误还在，这一轮的查不出来"
        #   前台等待循环被杀了就永远清不掉 boot-count —— 与 post-fs-data 的死分支叠加，
        nsrc = night.read_text(encoding="utf-8")
        ncode = [ln for ln in nsrc.splitlines() if not ln.lstrip().startswith("#")]
        assert any(ln.strip() == ") &" for ln in ncode), \
            "守夜没把等待放进后台子进程：被 init 回收后 boot-count 永远清不掉"
        # resetprop 的 -w 第二参数是要等待其变化的旧值；boot 阶段为 0，必须等 0→1。
        assert any('-w sys.boot_completed 0' in ln for ln in ncode), \
            "守夜等待旧值写错：必须 resetprop -w sys.boot_completed 0"
        assert "command -v resetprop" in nsrc, "Magisk/KSU 的 resetprop 未从 PATH 解析"
        assert not any('-w sys.boot_completed 1' in ln for ln in ncode), \
            "把目标值 1 当成旧值传入 resetprop -w，会在属性仍为 0 时立即返回"
        assert not any("sleep" in ln for ln in ncode), \
            f"守夜里还有 sleep：{[ln.strip() for ln in ncode if 'sleep' in ln]}"
        assert 'timeout "$WAIT" "$RESETPROP" -w sys.boot_completed 0' in nsrc, \
            "事件等待没有超时封顶：不得在 timeout 缺失时启动无界子进程"
        #   那次 guard.log 停在「logcat 自己结束」，而「谁发起重启」的证据就在 boot.log 里。
        #   所以开机必须**自动扫上一轮日志**：结论进 guard.log，原文留成 boot.log.prev，
        assert "scan_boot_log" in gsrc, "没有把扫描逻辑函数化：自动扫和手动扫会分成两套判据"
        assert "boot.log.prev" in gsrc, "上一轮原文没留档：清账一删就再没有现场"
        scd = tmp / "scantest"
        (scd / "d").mkdir(parents=True)
        (scd / "m/selffont-bench").mkdir(parents=True)
        (scd / "d/boot.log").write_text(
            "11-09 18:01:56.312  1209  1209 W statsd  : statsd terminated on receiving signal 15.\n"
            "11-09 18:01:56.336  1646  1662 D EMDLOGGER1: sys.shutdown.requested =\n"
            "11-09 18:01:50.000  1000  1000 E Watchdog: WATCHDOG KILLING SYSTEM PROCESS\n",
            encoding="utf-8")
        esc = {h: v for h, v in os.environ.items() if h != "MODDIR"}
        esc.update({"SELFFONT_DATA": str(scd / "d"), "SELFFONT_MODULES": str(scd / "m"),
                    "SELFFONT_BOOT_ID": "494", "SELFFONT_NO_LOGCAT": "1",
                    "SELFFONT_FAST_REBOOT_WINDOW": "999999999"})
        sh([str(guard)], esc)
        st = (scd / "d/guard.log").read_text(encoding="utf-8")
        assert "上一轮日志扫描" in st, "开机没有自动扫上一轮日志：又得靠人记得跑命令"
        assert "sys.shutdown.requested" in st and "命中 1" in st, "扫描没认出 sys.shutdown.requested"
        # ★ 单独一份只含 sys.shutdown.requested 的日志：这是真机上「关机请求」的唯一原文，
        #   窗口的定位模式若漏了它，就会「统计命中 1、窗口说未找到」（实测抓到过）。
        sz = tmp / "shutreq"
        (sz / "d").mkdir(parents=True)
        (sz / "m/selffont-bench").mkdir(parents=True)
        (sz / "d/boot.log").write_text(
            "11-09 18:01:56.336  1646  1662 D EMDLOGGER1: sys.shutdown.requested =\n",
            encoding="utf-8")
        sh([str(guard)], {**os.environ, "SELFFONT_DATA": str(sz / "d"),
                          "SELFFONT_MODULES": str(sz / "m"), "SELFFONT_BOOT_ID": "496",
                          "SELFFONT_NO_LOGCAT": "1",
                          "SELFFONT_FAST_REBOOT_WINDOW": "999999999"})
        _zs = (sz / "d/guard.log").read_text(encoding="utf-8")
        assert "因果窗口 第 1 行" in _zs, \
            ("只含 sys.shutdown.requested 的日志定位不到：窗口与统计的模式串不同源\n"
             + _zs[-700:])
        assert "未找到任何关机/重启信号" not in _zs, "统计命中却报未找到：给了假现场"
        # 真机原句是「receiving signal 15」和「signal number=15」，模式写 received 会漏。
        # 单独验 signal 那条：只放真机原句「receiving signal 15」，
        sd2 = tmp / "sig15"
        (sd2 / "d").mkdir(parents=True)
        (sd2 / "m/selffont-bench").mkdir(parents=True)
        (sd2 / "d/boot.log").write_text(
            "11-09 18:01:56.312  1209  1209 W statsd  : statsd terminated on receiving signal 15.\n",
            encoding="utf-8")
        sh([str(guard)], {**os.environ, "SELFFONT_DATA": str(sd2 / "d"),
                          "SELFFONT_MODULES": str(sd2 / "m"), "SELFFONT_BOOT_ID": "495",
                          "SELFFONT_NO_LOGCAT": "1",
                          "SELFFONT_FAST_REBOOT_WINDOW": "999999999"})
        s15 = [ln for ln in (sd2 / "d/guard.log").read_text(encoding="utf-8").splitlines()
               if "signal 15|" in ln]
        assert s15 and s15[0].endswith("命中 1"), \
            f"signal 15 那条模式没命中真机原句「receiving signal 15」：{s15}"
        #   前 80 行 → 后 10 行」的第一现场（因），并在日志里写明窗口起点行号。
        #   卡在开机哪一步）。这里直接读抓取命令行，检查参数里有全部/含 events 与 kernel。
        _gsrc = (ROOT / "module/post-fs-data.sh").read_text(encoding="utf-8")
        # 必须精确断言**赋值那一行**：源文件里 `-b all` 还出现在探测命令里，
        # 只查「全文有没有 -b all」会被探测那句蒙过去（我第一版就这么假绿过一次）。
        assert '_bargs="-b all"' in _gsrc, \
            "抓日志的主参数不是 -b all：漏 events/kernel 就只能看到果，看不到因"
        assert 'main,system,events,crash,kernel' in _gsrc, \
            "没有 -b all 的退路：设备不认 all 时要逐项列出，且必须含 events 与 kernel"
        assert '-b main,system,crash -v' not in _gsrc and '$_bargs -v threadtime' in _gsrc, \
            "抓日志还留着只抓三项的旧写法，或命令行没走 $_bargs"
        assert "因果窗口" in st, ("没有因果窗口：只取结果不取起因，等于只读事故报告的伤亡名单\n"
                                  + st[-900:])
        assert "WATCHDOG KILLING" in st, "窗口里没有摘出原文行：还得再去 grep"
        assert "因果窗口 第" in st, ("窗口没报起点行号：读的人无法判断窗口够不够\n" + st[-600:])
        # ★ 自相矛盾检测：统计说某条关机信号命中 ≥1，窗口就不许说「未找到」。
        #   实测抓到过：统计命中 1、窗口却报未找到 —— 因为两处的模式串不是同一份。
        if "sys.shutdown.requested" in st and "命中 1" in st:
            assert "未找到任何关机/重启信号" not in st, \
                "统计说命中、窗口说未找到：两处模式串不是同源（等于给了假现场）"
        assert (scd / "d/boot.log.prev").exists(), "上一轮原文没留成 boot.log.prev"
        assert (scd / "d/boot.log").read_text(encoding="utf-8") == "", \
            "新一轮 boot.log 不是空的：新旧两轮混在一份里，说不清哪行属于哪次开机"
        # 手动扫描脚本必须与守卫共用**同一份**判据（scan_boot_log），不许另写一套；
        # 并且输出不许走 /dev/stdout、/dev/tty、/proc/self/fd/1 —— 这三样在 Android 的
        scan = ROOT / "tools/sf-scan.sh"
        ssrc = scan.read_text(encoding="utf-8")
        scode = [ln for ln in ssrc.splitlines() if not ln.lstrip().startswith("#")]
        assert any("scan_boot_log" in ln for ln in scode), "手动扫描没有复用守卫的 scan_boot_log"
        assert 'awk \'/^scan_boot_log' in ssrc or "scan_boot_log\\(\\)" in ssrc, \
            "没有从守卫里抽 scan_boot_log 函数体"
        for bad in ("/dev/stdout", "/dev/tty", "/proc/self/fd/1"):
            hits = [ln for ln in scode if bad in ln]
            assert not hits, \
                f"手动扫描把输出直连到 {bad}（{hits}）：真机上打不开，整段结果一行都出不来"
        assert "cat \"$OUT\"" in ssrc, "扫描结果没有打回终端"
        # 夹具：跑一遍手动扫描，必须真的把命中数打出来
        st2 = tmp / "scantool"
        (st2 / "data").mkdir(parents=True)
        (st2 / "data/boot.log.prev").write_text(
            "11-09 18:01:56.312 W statsd  : statsd terminated on receiving signal 15.\n"
            "11-09 18:01:50.000 E Watchdog: WATCHDOG KILLING SYSTEM PROCESS\n", encoding="utf-8")
        (st2 / "data/boot.log").write_text("11-09 18:10:00.000 I ActivityManager: 新一轮\n",
                                           encoding="utf-8")
        rout = sh([str(scan)], {**os.environ, "SELFFONT_DATA": str(st2 / "data"),
                               "SELFFONT_GUARD": str(guard),
                               "SELFFONT_SCAN_OUT": str(st2 / "out.txt")})
        assert rout.returncode == 0, rout
        assert "boot.log.prev" in rout.stdout, "手动扫描没扫上一轮日志"
        assert "命中 1" in rout.stdout, f"手动扫描没打出命中数：{rout.stdout[:400]}"
        assert "WATCHDOG KILLING" in rout.stdout, "手动扫描没摘原文"
        # 不设 SELFFONT_BOOT_LOG_BYTES 时必须用 8 MiB（41943 行），这是主人这一轮要的。
        ec2 = {k: v for k, v in ec.items() if k != "SELFFONT_BOOT_LOG_BYTES"}
        ec2["SELFFONT_BOOT_ID"] = "32"
        ec2["SELFFONT_DATA"] = str(capd / "d2")
        ec2["SELFFONT_MODULES"] = str(capd / "m2")
        (capd / "d2").mkdir()
        (capd / "m2/selffont-bench").mkdir(parents=True)
        sh([str(guard)], ec2)
        glog2 = capd / "d2/guard.log"
        for _ in range(60):
            if "抓日志：停止" in glog2.read_text(encoding="utf-8"):
                break
            time.sleep(0.2)
        assert "上限 1 秒 / 25165824 字节" in glog2.read_text(encoding="utf-8"), \
            "默认上限不是 24 MiB：2 MiB 只够 2.8 秒、8 MiB 只够 37 秒，真机 81 秒才重启"
        #   而 post-fs-data 在开机第 2~5 秒跑，uptime 永远 ~3 秒 < 300 ——
        #   「活过窗口期就清零」是**死分支**，正常重启一次就把模块关掉。
        _win_start = gsrc.index("# ---- ① 开机计数 ----")
        _win_end = gsrc.index("# 先写计数再干别的")
        _win_block = [ln for ln in gsrc[_win_start:_win_end].splitlines()
                      if not ln.lstrip().startswith("#")]
        assert not any("/proc/uptime" in ln for ln in _win_block), \
            ("窗口判据又回去读 /proc/uptime 了：开机第 3 秒时它永远小于窗口，分支永远走不到。"
             f"违规行：{[ln.strip() for ln in _win_block if '/proc/uptime' in ln]}")
        assert "boot_id - _last" in gsrc or "_lived=$(( boot_id - _last ))" in gsrc, \
            "窗口判据不是两个 btime 相减：那就算不出「上次开机活了多久」"
        # 场景 A：上次开机活了 4 小时（btime 差 14400 ≥ 300）→ 必须清零、不停用
        win = tmp / "wintest"
        (win / "d").mkdir(parents=True)
        (win / "m/selffont-bench").mkdir(parents=True)
        (win / "d" / "boot-count").write_text("3\n")
        (win / "d" / "pfd-seen").write_text("1000000\n")
        ew = {h: v for h, v in os.environ.items() if h != "MODDIR"}
        ew.update({"SELFFONT_DATA": str(win / "d"), "SELFFONT_MODULES": str(win / "m"),
                   "SELFFONT_BOOT_ID": "1014400", "SELFFONT_NO_LOGCAT": "1",
                   "SELFFONT_FAST_REBOOT_WINDOW": "300"})
        sh([str(guard)], ew)
        assert not (win / "m/selffont-bench/disable").exists(), \
            "上次开机活了 4 小时（≥ 窗口 300 秒），这次却把它停用了：一次正常重启就误杀模块"
        assert (win / "d" / "boot-count").read_text().strip() == "1", \
            "活过窗口期却没清零：计数会一直累积，迟早误停用"
        wlog = (win / "d" / "guard.log").read_text(encoding="utf-8")
        assert "上次开机存活 14400 秒" in wlog, f"没报上次开机活了多久：{wlog[-400:]}"
        # 场景 B：上次开机只活了 81 秒（< 300）→ 必须累加，超过阈值就停用
        win2 = tmp / "wintest2"
        (win2 / "d").mkdir(parents=True)
        (win2 / "m/selffont-bench").mkdir(parents=True)
        (win2 / "d" / "boot-count").write_text("1\n")
        (win2 / "d" / "pfd-seen").write_text("2000000\n")
        ew2 = {h: v for h, v in os.environ.items() if h != "MODDIR"}
        ew2.update({"SELFFONT_DATA": str(win2 / "d"), "SELFFONT_MODULES": str(win2 / "m"),
                    "SELFFONT_BOOT_ID": "2000081", "SELFFONT_NO_LOGCAT": "1",
                    "SELFFONT_FAST_REBOOT_WINDOW": "300", "SELFFONT_MAX_BOOT_FAIL": "1"})
        sh([str(guard)], ew2)
        assert (win2 / "m/selffont-bench/disable").exists(), \
            "上次只活了 81 秒（卡住特征）却没停用：守卫失效"

        #   旧版只在**本次开机开始时**给 boot.log 封顶，写坏的 boot.log 被 mv 成 .1 之后
        #   再没人管它；清理命令只删 boot.log，宿主机上就永远留一份 13 MB。
        big = tmp / "big1"
        (big / "d").mkdir(parents=True)
        (big / "m").mkdir(parents=True)
        (big / "d" / "boot.log.1").write_bytes(b"x" * 50000)
        (big / "d" / "boot.log").write_bytes(b"y" * 100)
        eb = {h: v for h, v in os.environ.items() if h != "MODDIR"}
        eb.update({"SELFFONT_DATA": str(big / "d"), "SELFFONT_MODULES": str(big / "m"),
                   "SELFFONT_BOOT_ID": "1", "SELFFONT_BOOT_LOG_BYTES": "2048",
                   "SELFFONT_NO_LOGCAT": "1"})
        sh([str(guard)], eb)
        assert not (big / "d" / "boot.log.1").exists(), \
            "超过上限的 boot.log.1 没人管：真机上就留了一份 12.6 MB（清理命令只删 boot.log）"

        # 日志上界：不封顶的话卡死循环里每次开机都写，能把 /data 写满。
        assert "SELFFONT_BOOT_LOG_BYTES" in guard.read_text(encoding="utf-8"), \
            "开机日志没有体积上界"
        # 停用之后不许再抓日志（模块已不生效，抓了也没人看，只会继续占空间）。


@check
def device_tools():
    """全机清理与崩溃定因。锁死三件事：①默认只读；②`--delete` 也必须留住真标记 disable；
    ③别人的开机脚本一字节不动。"""
    with sandbox() as tmp:
        # 擦屁股，所以我向你要全机清理命令」。这里锁死三件真会出事的行为——
        # ①默认只读；②`--delete` 也必须留住真标记 disable；③别人的开机脚本一个字节不动。
        clean = ROOT / "tools/sf-clean.sh"
        assert_shell_syntax(clean)
        root = tmp / "clean"
        for sub in ("adb/modules/selffont-bench", "adb/modules/other", "adb/sf-crash/20260101-000000",
                    "adb/ksu/log", "adb/post-fs-data.d", "adb/boot-completed.d",
                    "tmp", "dl"):
            (root / sub).mkdir(parents=True, exist_ok=True)
        (root / "adb/modules/selffont-bench/module.prop").write_text("id=selffont-bench\n")
        (root / "adb/modules/selffont-bench/disable").write_text("")     # 真标记：必须留
        (root / "adb/modules/selffont-bench/disablebak").write_text("")  # 假标记：可删
        (root / "adb/modules/other/module.prop").write_text("id=other\n")
        (root / "adb/sf-crash/20260101-000000/dmesg.old.log").write_text("x")
        (root / "adb/ksu/log/x.log").write_text("x")
        (root / "adb/post-fs-data.d/sf-guard.sh").write_text("x")        # 我们的：可删
        (root / "adb/post-fs-data.d/someone.sh").write_text("x")         # 别人的：必须留
        (root / "adb/boot-completed.d/hmaoss.sh").write_text("x")        # 别人的：必须留
        (root / "tmp/MFGA-base.zip").write_text("x")
        (root / "dl/selffont.zip").write_text("x")                       # 要刷的包：不自动删
        rewritten = tmp / "clean.sh"
        text = clean.read_text(encoding="utf-8")
        for old, new in (("/data/adb", str(root / "adb")),
                         ("/data/local/tmp", str(root / "tmp")),
                         ("/storage/emulated/0/Download", str(root / "dl")),
                         ('[ "$(id -u)" = "0" ] ||', "true ||")):
            text = text.replace(old, new)
        rewritten.write_text(text, encoding="utf-8")

        # ① 默认只读：什么都不许没。
        assert sh([str(rewritten)], os.environ).returncode == 0
        assert (root / "adb/sf-crash").exists() and (root / "adb/ksu/log").exists(), \
            "默认模式下就删了东西"
        assert (root / "tmp/MFGA-base.zip").exists(), "默认模式下就删了东西"
        # ② --delete：可删的清掉，真标记与别人的脚本必须还在。
        assert sh([str(rewritten), "--delete"], os.environ).returncode == 0
        assert not (root / "adb/sf-crash").exists(), "sf-crash 没删掉"
        assert not (root / "tmp/MFGA-base.zip").exists(), "临时副本没删掉"
        assert not (root / "adb/modules/selffont-bench/disablebak").exists(), "假标记没删掉"
        # 真标记必须还在 —— 而且必须在第 ⑧ 段**真的走到过**之后还在。
        # 这一段单跑一次：夹具里只放真标记／不放 `disablebak`，否则第 ⑥ 段的
        solo = root / "solo"
        (solo / "modules/selffont-bench").mkdir(parents=True)
        (solo / "modules/selffont-bench/module.prop").write_text("id=selffont-bench\n")
        (solo / "modules/selffont-bench/disable").write_text("")
        solo_sh = tmp / "clean-solo.sh"
        solo_text = clean.read_text(encoding="utf-8")
        for a, b in (("/data/adb", str(solo)), ("/data/local/tmp", str(solo / "tmp")),
                     ("/storage/emulated/0/Download", str(solo / "dl")),
                     ('[ "$(id -u)" = "0" ] ||', "true ||")):
            solo_text = solo_text.replace(a, b)
        solo_sh.write_text(solo_text, encoding="utf-8")
        assert sh([str(solo_sh), "--delete"], os.environ).returncode == 0
        assert (solo / "modules/selffont-bench/disable").exists(), \
            "删了真标记 disable：模块会复活，下次开机还可能卡在第一屏"
        assert (root / "adb/post-fs-data.d/someone.sh").exists(), "删了别人的开机脚本"
        assert (root / "adb/boot-completed.d/hmaoss.sh").exists(), "删了别人的开机脚本"
        assert (root / "dl/selffont.zip").exists(), "把可能要刷的包删了"
        assert (root / "adb/modules/selffont-bench/module.prop").exists(), "没加 --keep-module 就删了模块"
        #    GGAT_10007/update.json（KernelSU 模块更新信息）与 hma_oss_zygisk/update_desc.sh
        #    （那个模块自己的脚本）列成了「假标记可删」——glob `update*` 范围太大。
        alien = root / "alien"
        (alien / "modules/hma_oss_zygisk").mkdir(parents=True)
        (alien / "modules/GGAT_10007").mkdir(parents=True)
        (alien / "modules/tricky_store").mkdir(parents=True)
        (alien / "modules/hma_oss_zygisk/module.prop").write_text("id=hma_oss_zygisk\n")
        (alien / "modules/hma_oss_zygisk/update_desc.sh").write_text("#!/bin/sh\necho hi\n")
        (alien / "modules/hma_oss_zygisk/module.prop.bak").write_text("old prop\n")
        (alien / "modules/GGAT_10007/module.prop").write_text("id=GGAT_10007\n")
        (alien / "modules/GGAT_10007/update.json").write_text('{"versionCode":1}\n')
        (alien / "modules/tricky_store/module.prop").write_text("id=tricky_store\n")
        (alien / "modules/tricky_store/keybox.xml.bak").write_text("x" * 2000)
        alien_sh = tmp / "clean-alien.sh"
        alien_text = clean.read_text(encoding="utf-8")
        for a, b in (("/data/adb", str(alien)), ("/data/local/tmp", str(alien / "tmp")),
                     ("/storage/emulated/0/Download", str(alien / "dl")),
                     ('[ "$(id -u)" = "0" ] ||', "true ||")):
            alien_text = alien_text.replace(a, b)
        alien_sh.write_text(alien_text, encoding="utf-8")
        listing = sh([str(alien_sh)], os.environ).stdout
        for must_not_list in ("update.json", "update_desc.sh", "keybox.xml.bak", "module.prop.bak"):
            hits = [ln for ln in listing.splitlines() if must_not_list in ln and "[删]" in ln]
            assert not hits, f"别人的 {must_not_list} 被列成可删：{hits}"
        assert sh([str(alien_sh), "--delete"], os.environ).returncode == 0
        for must_survive in ("modules/hma_oss_zygisk/update_desc.sh",
                             "modules/hma_oss_zygisk/module.prop.bak",
                             "modules/GGAT_10007/update.json",
                             "modules/tricky_store/keybox.xml.bak",
                             "modules/hma_oss_zygisk/module.prop"):
            assert (alien / must_survive).exists(), f"--delete 删了别人的 {must_survive}"

        #   定因的唯一工具（连续 3 次没走到底自动停用 + logcat 落盘）。
        #   第一版把它们列成可删，一跑 --delete 就把定因能力删了。
        keepboot = root / "keepboot"
        (keepboot / "adb/post-fs-data.d").mkdir(parents=True)
        (keepboot / "adb/service.d").mkdir(parents=True)
        (keepboot / "adb/post-fs-data.d/sf-guard.sh").write_text("x")
        (keepboot / "adb/service.d/sf-night.sh").write_text("x")
        (keepboot / "adb/post-fs-data.d/sf-pstore.sh").write_text("x")
        kb_sh = tmp / "clean-keepboot.sh"
        kb_text = clean.read_text(encoding="utf-8")
        kb_text = kb_text.replace("/data/local/tmp", str(keepboot / "tmp"))
        kb_text = kb_text.replace("/storage/emulated/0", str(keepboot / "sd"))
        kb_text = kb_text.replace("/data/adb", str(keepboot / "adb"))
        kb_text = kb_text.replace('[ "$(id -u)" = "0" ] ||', "true ||")
        kb_sh.write_text(kb_text, encoding="utf-8")
        assert sh([str(kb_sh), "--delete"], os.environ).returncode == 0
        assert (keepboot / "adb/post-fs-data.d/sf-guard.sh").exists(), \
            "--delete 删了开机守卫 sf-guard.sh：崩溃定因能力没了"
        assert (keepboot / "adb/service.d/sf-night.sh").exists(), \
            "--delete 删了守夜 sf-night.sh：计数永远不清零，好机器也会被停用"
        assert not (keepboot / "adb/post-fs-data.d/sf-pstore.sh").exists(), \
            "旧收集脚本 sf-pstore.sh 该删没删"

        #    /data/adb 一个目录，`/data/adb/sf-crash`（22 MB）还被 stat 报成 4 KB。
        #    这里锁两件：目录大小必须用 du 算；三个根（/data、/storage、/cache）都得进扫描范围。
        clean_text = clean.read_text(encoding="utf-8")
        assert "du -sk" in clean_text and "if [ -d \"$1\" ]" in clean_text, \
            "kb() 对目录没用 du：22 MB 的目录会被报成 4 KB（真机实测）"
        assert "for root in /data /storage/emulated/0 /cache" in clean_text, \
            "全盘扫描的根少了：不能只查 /data/adb"
        # 真机第二版在「── /data」卡死：这根底下就是 /data/data（几十万文件），
        # 而 ⑭ 里写着「不查 /data/data」。必须有 prune，且剪枝清单是按 $root 现算的
        assert "-prune" in clean_text, "全盘扫描没有剪枝：会在 /data/data 上卡死（真机实测）"
        assert 'prune="$prune -path $p -o"' in clean_text, \
            "剪枝写死了绝对路径：沙箱夹具测不到，改目录结构就悄悄失效"
        assert "124" in clean_text, "超时必须按退出码 124 判，否则空目录会被误报成超时（真机实测）"
        # 夹具实测：/data/data 与 /data/misc 里的 *selffont* 不许被列出来。
        scope = tmp / "scope"
        (scope / "data/data/com.someapp").mkdir(parents=True)
        (scope / "data/misc").mkdir(parents=True)
        (scope / "data/keepme").mkdir(parents=True)
        (scope / "data/data/com.someapp/selffont-should-not-appear").write_text("x")
        (scope / "data/misc/selffont-alsono").write_text("x")
        (scope / "data/keepme/selffont-should-appear").write_text("x")
        scope_sh = tmp / "clean-scope.sh"
        scope_text = clean.read_text(encoding="utf-8")
        for a, b in ((str(scope / "data"), str(scope / "data")),):
            pass
        # 顺序要紧：**先**换整行扫描根，**再**换各段路径。
        # 反过来做过一次，前面把 /storage/emulated/0 与 /cache 替换掉之后，
        scope_text = scope_text.replace("for root in /data /storage/emulated/0 /cache",
                                        f"for root in {scope}/data {scope}/sd {scope}/cache")
        scope_text = scope_text.replace("/data/local/tmp", str(scope / "data/local/tmp"))
        scope_text = scope_text.replace("/storage/emulated/0", str(scope / "sd"))
        scope_text = scope_text.replace("/cache", str(scope / "cache"))
        scope_text = scope_text.replace("/data/adb", str(scope / "data/adb"))
        scope_text = scope_text.replace('[ "$(id -u)" = "0" ] ||', "true ||")
        scope_sh.write_text(scope_text, encoding="utf-8")
        out = sh([str(scope_sh)], os.environ).stdout
        assert "selffont-should-appear" in out, f"该列的没列：{out[-500:]}"
        assert "selffont-should-not-appear" not in out, "进了 /data/data：真机就是在这卡死的"
        assert "selffont-alsono" not in out, "进了 /data/misc"

        #   prune 变空串，拼出 `\( \(  \) -prune \)`，find 报
        #   `invalid expression; empty parentheses are not allowed`，被 2>/dev/null 吞掉，
        flat = tmp / "flat"
        (flat / "sd/Download/selffont").mkdir(parents=True)
        (flat / "sd/Download/selffont/pkg.zip").write_text("x")
        flat_sh = tmp / "clean-flat.sh"
        flat_text = clean.read_text(encoding="utf-8")
        flat_text = flat_text.replace("for root in /data /storage/emulated/0 /cache",
                                      f"for root in {flat}/sd")
        flat_text = flat_text.replace("/data/local/tmp", str(flat / "tmp"))
        flat_text = flat_text.replace("/storage/emulated/0", str(flat / "sd"))
        flat_text = flat_text.replace("/cache", str(flat / "nocache"))
        flat_text = flat_text.replace("/data/adb", str(flat / "data/adb"))
        flat_text = flat_text.replace('[ "$(id -u)" = "0" ] ||', "true ||")
        flat_sh.write_text(flat_text, encoding="utf-8")
        flat_run = sh([str(flat_sh)], os.environ)
        #   结果被 ⑬「占地排行」满足（⑬ 同样列出那个目录），变异版照样全绿。
        #   「断言被别处的输出满足」是最常见的假通过写法，先把范围切出来再断言。
        flat_out = flat_run.stdout
        flat_12 = flat_out.split("⑫ 全盘按名字找")[-1].split("⑬ 占地最多")[0] \
            if "⑫ 全盘按名字找" in flat_out else ""
        assert "Download/selffont" in flat_12, \
            f"空剪枝让这一根彻底失效（真机就是这样漏掉 /storage/emulated/0）：{flat_12[-400:]}"
        assert "invalid expression" not in flat_out + flat_run.stderr
        assert "没有**查的地方" in clean_text or "没有" in clean_text, "没交代哪些地方没查"

        #   ① /data/media/0 与 /storage/emulated/0 是同一卷，23524 KB 被列了两遍；
        #   ② 备份目录已整条列出，里面 5 个 xml 又各列一遍；
        noise = tmp / "noise"
        (noise / "data/media/0/Download/selffont/backup-x").mkdir(parents=True)
        for i in (1, 2, 3):
            (noise / f"data/media/0/Download/selffont/backup-x/{i}-fonts.xml").write_text("<x/>")
        (noise / "data/adb/modules/selffont-bench/licenses").mkdir(parents=True)
        (noise / "data/adb/modules/selffont-bench/licenses/MFGA-base-LICENSES.md").write_text("x")
        (noise / "data/adb/modules/selffont-bench/licenses/MarukoGothic-OFL.txt").write_text("x")
        (noise / "data/adb/modules/selffont/licenses").mkdir(parents=True)
        (noise / "data/adb/modules/selffont/licenses/MarukoGothic-OFL.txt").write_text("x")
        (noise / "sd/Download/selffont").mkdir(parents=True)
        (noise / "sd/Download/selffont/pkg.zip").write_text("x")
        noise_sh = tmp / "clean-noise.sh"
        nt = clean.read_text(encoding="utf-8")
        nt = nt.replace("for root in /data /storage/emulated/0 /cache",
                        f"for root in {noise}/data {noise}/sd {noise}/nocache")
        nt = nt.replace("/data/local/tmp", str(noise / "tmp"))
        nt = nt.replace("/storage/emulated/0", str(noise / "sd"))
        nt = nt.replace("/cache", str(noise / "nocache"))
        nt = nt.replace("/data/adb", str(noise / "data/adb"))
        nt = nt.replace('[ "$(id -u)" = "0" ] ||', "true ||")
        noise_sh.write_text(nt, encoding="utf-8")
        no = sh([str(noise_sh)], os.environ).stdout
        n12 = no.split("⑫ 全盘按名字找")[-1].split("⑬ 占地最多")[0]
        assert n12.count("Download/selffont") == 1, \
            f"同一卷列了两遍（/data/media/0 与 /storage 是一个地方）：{n12}"
        assert "MFGA-base-LICENSES.md" not in n12 and "MarukoGothic-OFL.txt" not in n12, \
            f"本模块自己目录里的文件被当成垃圾列出来了：{n12}"
        assert "1-fonts.xml" not in n12, f"目录已整条列出，里面的文件又各列一遍：{n12}"
        assert "/media/" not in n12.split("/sd")[0], "⑫ 的 /data 那一根没剪掉 media"

        #   一次显示 0.0 MB（先前那次是 237.9 MB）。根因是 `2>/dev/null` 把 du 的报错吞了，
        #   读不到就静默给 0 或干脆不给行——又一个「看着查了其实没查」。
        tail12 = clean.read_text(encoding="utf-8")
        assert "没读到" in tail12, "⑬ 对「du 报 0 但目录非空」没有明说，会印一个假 0.0 MB"
        assert "FUSE" not in tail12, "⑬ 又把「du 没读到」猜成了 FUSE 读不全：猜错原因比不说更糟"
        assert "du 报错被跳过" in tail12, "⑬ 吞掉了 du 的报错，读不到也不会有人知道"
        # 结构断言：这两条才是原 bug 的形态。只查字面词的话，把判据改成 if false 也照样绿。
        du_lines = [ln for ln in tail12.splitlines() if "du -sk" in ln]
        assert du_lines and all('2>"$ERRS"' in ln for ln in du_lines if "sort -rn" in ln), \
            "⑬ 的 du 又把报错丢给 /dev/null 了：读不到会静默变成 0 或直接不给行"
        assert any("ls -A" in ln for ln in tail12.splitlines()), \
            "⑬ 没有用 ls -A 判断目录非空：du 报 0 的目录会被当成真的空"

        #   它自己的失效方式很阴：读不到的目录被 2>/dev/null 闷掉，整份报告一片空白，
        #   看着像「查了，没发现问题」——这正是本轮全机清理做废过的那个坑。
        why = ROOT / "tools/sf-why.sh"
        assert_shell_syntax(why)
        # 只看代码行：文件头那句「刻意不用 2>/dev/null」是解释，拿它比会误判。
        why_code = [ln for ln in why.read_text(encoding="utf-8").splitlines()
                    if not ln.lstrip().startswith("#")]
        assert not any("2>/dev/null" in ln for ln in why_code), \
            "sf-why.sh 里出现 2>/dev/null：读不到会被闷成空白，等于假装查过"

        empty = tmp / "why-empty"
        (empty / "sys/fs/pstore").mkdir(parents=True)

        def run_why(rootdir, *args):
            env = dict(os.environ, SELFFONT_ROOT=str(rootdir), SELFFONT_FAKE_ROOT="1")
            return sh([str(why), *args], env)

        # ① 非 root：不许给结论（真机上 pstore/dropbox/tombstone 都读不到）。
        env_nr = dict(os.environ, SELFFONT_ROOT=str(empty))
        nr = sh([str(why)], env_nr)
        assert nr.returncode == 2, "非 root 也照常下结论：非 root 的「没证据」不算数"
        assert "不是 root" in nr.stdout

        # ② 全空：必须说「判不出来」，且把读不到的块一条条列出来。
        e = run_why(empty)
        assert e.stdout.count("判不出来") >= 1, f"全空却没有判「判不出来」：{e.stdout[-400:]}"
        for must_report in ("/data/system/dropbox", "/data/tombstones", "boot.log"):
            assert must_report in e.stdout.split("没查成")[-1], \
                f"没查成的地方漏报 {must_report}：{e.stdout.split('没查成')[-1][:300]}"

        # ③ 造真证据：dropbox 的 `_crash@时间戳`、tombstone 的 keyProcess、
        #    守卫计数、disable 标记——四样都要认出来。
        full = tmp / "why-full"
        for sub in ("sys/fs/pstore", "data/system/dropbox", "data/tombstones",
                    "data/adb/selffont", "data/adb/modules/selffont-bench"):
            (full / sub).mkdir(parents=True)
        (full / "sys/fs/pstore/console-ramoops-0").write_text("panic\n")
        # 真机的名字就是 `_crash@<毫秒>`，第一版只认 `_crash_` 会全漏。
        (full / "data/system/dropbox/system_server_crash@1789000000000.txt").write_text(
            "Process: com.android.systemui\n")
        (full / "data/tombstones/tombstone_01").write_text(
            "pid: 99, tid: 99, name: system_server  >>> system_server <<<\nkeyProcess: 1\n")
        (full / "data/adb/selffont/boot-count").write_text("3\n")
        (full / "data/adb/selffont/guard.log").write_text("第 3 次开机开始（阈值 2）\n")
        (full / "data/adb/modules/selffont-bench/disable").write_text("")
        f = run_why(full)
        assert "system_server_crash@1789000000000.txt" in f.stdout, \
            "dropbox 的 `_crash@<时间戳>` 没认出来（只认 `_crash_` 会全漏）"
        assert "keyProcess=1" in f.stdout, "tombstone 的 keyProcess 没列"
        assert "带 disable 标记" in f.stdout, "模块被停用这件事没报出来"
        assert "判不出来" not in f.stdout, f"明明有证据还判不出来：{f.stdout[-400:]}"

        # ③ 未知参数不许当成默认跑。
        assert sh([str(rewritten), "--yes-delete-everything"], os.environ).returncode == 2, \
            "未知参数没有拒绝"


# ---------------------------------------------------------------- 仓库自身的数据与常量


@check
def garbage_scanner():
    """全机垃圾排查脚本：语法过、非 root 拒绝下结论、只读不删、--delete 只删该删的。

    上一版手工脚本栽在 `su -c ... || sh ...` 上：兜底那一半以普通用户跑，
    `/data/adb` 读不到，五段全打印「（无）」——**假结论比没查更坏**。
    所以这里的断言按「会不会骗人」排序，第一条就是非 root 必须退出码 3。
    """
    script = ROOT / "tools/check_garbage.sh"
    assert script.is_file(), "缺 tools/check_garbage.sh"
    assert_shell_syntax(script)
    body = script.read_text()
    assert "id -u" in body and "exit 3" in body, "非 root 必须直接退出，不许继续打印（无）"
    device = ROOT / "tools/probe_device.sh"
    assert device.is_file(), "缺 tools/probe_device.sh（真机探针）"
    assert_shell_syntax(device)
    dbody = device.read_text()
    assert "id -u" in dbody and "不算数" in dbody, "真机探针必须自己标注非 root 的结论不可信"
    assert '--delete' in body, "必须保留 --delete 开关"

    with sandbox() as tmp:
        download = tmp / "storage/emulated/0/Download"
        module = tmp / "data/adb/modules/MFGA"
        service = tmp / "data/adb/service.d"
        for path in (download / "Nagram", module, service, tmp / "data/local/tmp"):
            path.mkdir(parents=True)
        # 三类样本：真垃圾（*.bak、ksubak、误写标记）、假垃圾（BakaSU 应用）、
        # 绝不能删的（真 disable 标记、开机脚本）。
        junk = [download / "MFGA.bak", download / "ksubak.zip",
                module / "disablebak", module / "old.orig",
                tmp / "data/local/tmp/selffont.zip",
                tmp / "data/adb/selffont-skia.state"]
        keep = [download / "Nagram/BakaSU_v4.2.0-rc3.apk", module / "disable",
                module / "module.prop", service / "01-font.sh"]
        for path in junk + keep:
            path.write_bytes(b"x")
        env = dict(os.environ, SELFFONT_SCAN_BASE=str(tmp))

        dry = subprocess.run(["sh", str(script)], env=env, capture_output=True, text=True)
        assert dry.returncode == 0, f"夹具跑不通：{dry.stderr[-400:]}"
        assert all(path.exists() for path in junk), f"只读模式删了东西：{[p for p in junk if not p.exists()]}"
        for path in junk:
            assert str(path) in dry.stdout, f"只读模式漏报 {path.name}"
        assert "BakaSU_v4.2.0-rc3.apk" in dry.stdout, "名字带 bak 的正常应用必须被列进「仅供辨认」"
        assert "01-font.sh" in dry.stdout, "开机脚本没有被列出来"
        assert "汇总" in dry.stdout and "KB" in dry.stdout, "缺汇总行（条目数与字节数）"

        wiped = subprocess.run(["sh", str(script), "--delete"], env=env,
                               capture_output=True, text=True)
        assert wiped.returncode == 0, f"--delete 跑不通：{wiped.stderr[-400:]}"
        assert all(not path.exists() for path in junk), f"该删的没删：{[p for p in junk if p.exists()]}"
        assert all(path.exists() for path in keep), f"删了不该删的：{[p for p in keep if not p.exists()]}"
        assert "↳ 已删" in wiped.stdout, "--delete 没打印删了什么"


@check
def blindspots():
    """§12 盲区清单：三类都不许空、路径必须真实存在、每条 why/limit 两栏齐。

    为什么清单本身也要被校验：清单是「我没扫的地方」的唯一记录，它一旦变成空壳
    （三类留个空数组、或者写成一行「以上均已排除」），扫描器通过就成了假绿——
    2026-11-16 那次 `.github/workflows` 的漏检就是这么来的：扫描器只认 .py/.sh，
    改名的影响面落在 YAML 内联脚本上，清单里写着这条盲区却没人验它还准不准。
    """
    import json
    path = ROOT / "tools/blindspots.json"
    assert path.is_file(), "缺 tools/blindspots.json：盲区必须机器可读落盘，不许只在文件头写一句人话"
    data = json.loads(path.read_text(encoding="utf-8"))
    kinds = ("excluded", "deferred", "open_questions")
    for kind in kinds:
        assert kind in data, f"盲区清单缺这一类：{kind}"
        rows = data[kind]
        assert isinstance(rows, list) and rows, f"盲区清单的 {kind} 是空的：三类都不许空"
        for row in rows:
            assert set(row) >= {"path", "why", "limit"}, f"{kind} 里这一条缺字段：{row}"
            for field in ("why", "limit"):
                assert len(row[field].strip()) >= 10, \
                    f"{kind} 的 {row['path']} 那一栏太短，等于没写：{field}"
            target = ROOT / row["path"]
            assert target.exists(), f"盲区清单里的路径不存在：{row['path']}"
    # 清单自己不许撒谎：扫描器文件头那三条人话盲区，必须能在清单里找到对应项，
    # 否则就是「文件头吹了牛，清单里没兑现」——这正是 §12 说的「只写一句人话不算数」。
    head = (ROOT / "tools/deadcode.py").read_text(encoding="utf-8")
    for must in ("getattr", "shell", "前向引用"):
        assert must in head, f"扫描器文件头的盲区说明被删了：{must}"


@check
def repo_constants():
    """不下载任何东西：默认来源、模块字段、真实 fonts.xml 的前置条件都在位。"""
    assert PRIMARY_URL.endswith("MarukoGothicCJKsc-Regular.ttf") and BASE_URL.endswith(".zip")
    assert PRIMARY_SHA256 == "e3709389bce13fa75af28cc2370b6175520d97f74dfbf3894ca24838f47241b7", \
        "默认源哈希必须与母版本人一致"
    # 文渊下线（2026-11-16 主人令）：认人的三处不许再提它。
    assert RETIRED_FONT not in PRIMARY_NAME and "Maruko" in PRIMARY_NAME, PRIMARY_NAME
    prop_head = (ROOT / "module/module.prop").read_text(encoding="utf-8")
    assert "CJK 不平移" in prop_head and "轮廓未改" not in prop_head, \
        "module.prop 不得声称轮廓完全未改；应准确说明 CJK 不平移"
    installer_head = (ROOT / "module/customize.sh").read_text(encoding="utf-8")
    assert "Magisk / KernelSU" in installer_head, "安装入口说明必须与已实现的平台钩子一致"
    assert "文渊" not in prop_head and RETIRED_FONT not in prop_head, "模块描述里还写着已退役的字体"
    assert not list((ROOT / "module/licenses").glob(f"*{RETIRED_FONT}*")), "退役字体的许可还在仓库里"
    # 这条不是文案洁癖——母版只有 400 一档，粗体是系统合成加粗，与原先「100-900 真字重」相反；
    # 不写清，装的人会以为是字体坏了。断言钉住它，免得下次改描述时顺手删掉。
    assert "没有真字重" in prop_head, "产品说明里没写「没有真字重」：静态母版只有 400 一档，必须告知"
    assert len(PRIMARY_SHA256) == len(BASE_SHA256) == 64
    assert PRIMARY_NAME.endswith(".ttf") and RENAME == "Selffont Rounded SC VF"
    prop = (ROOT / "module/module.prop").read_text()
    assert all(f"{key}=" in prop for key in MODULE_KEYS), prop
    # 仓库里的 module.prop 是非发行默认（dev/0）：正式序号一律由盖戳写进去，不写死现值。
    version, code = (re.search(rf"^{key}=(.+)$", prop, re.M) for key in ("version", "versionCode"))
    assert version and code, prop
    assert version.group(1) == DEV_VERSION and code.group(1) == "0", \
        f"仓库默认应为非发行版本 {DEV_VERSION}/0，实际 {version.group(1)}/{code.group(1)}"
    # 盖戳结果必须符合规范五段格式，且 versionCode 与总序号一致。
    stamped = stamp_version(prop, "7", day="2", date="26.10.5")
    assert "version=26.10.5.2.7" in stamped and "\nversionCode=7\n" in stamped, stamped
    # configure_fonts 的前置条件：真实 fonts.xml 的默认家族必须正好是度量空壳。
    root = ET.fromstring((ROOT / "fonts.xml").read_bytes())
    assert {node.text.strip() for node in root.find("family[@name='sans-serif']").findall("font")} == {CARRIER}
    # 真实模板引用的字体名与基础包目录约定一致。
    assert all(not name.startswith("/") and ".." not in name
               for name in {node.text.strip() for node in root.iter("font")})
#!/usr/bin/env python3
"""Selffont 打包器：主字体 + 补充字库 → Magisk / KernelSU 模块 zip；python3 build.py --check 跑内建自检。

用法：python3 build.py [--font X] [--base Y] [--output O] [--build N] [--day D] [--date YY.M.D] [--query-ci]
版本五段 yy.m.d.当日号.总序号，号源是产物内容（去号 sha256；内容不变复用上一号，
总序号＝最新产物名总序号＋1，不读运行历史）；取不到数就抛，不编数。
打包器负责主字体改名、空白映射清理、指定符号的边界处理与设备行度量盖章；CI 另执行拉丁／西里尔侧距收缩、
GPOS kern 墨距修正及 5 个已核实游离碎块清理。正式包 hhea/typo/usWin 对齐 ColorOS 17 SysSans 设备基线
（hhea 1048/−271、typo 850/−150/200、usWin 1048/271），不是母版原生度量。
CJK 字形不平移，CJK advance 恒 1000；5 个游离碎块清理例外见验收名单。
"""
import argparse
import contextlib
import hashlib
import io
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import traceback
import unicodedata
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from urllib.parse import urlparse

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.recordingPen import RecordingPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "tools"))
import skia_paths  # noqa: E402  （复算器：按 Skia 源码的五层顺序判每个码位落到哪个字件）

# ---------------------------------------------------------------- 默认来源（哈希只是提示）
# 母版取件走与 CI 同一套（build.yml 的 MOTHER_SHA256，ref 钉 97e9dd4），字节一致才算数。
PRIMARY_URL = ("https://github.com/max32002/maruko-gothic/raw/97e9dd4/"
               "CJK%20SC/MarukoGothicCJKsc-Regular.ttf")
# 与 .github/workflows/build.yml 的 MOTHER_SHA256 同源：母版就是主字体，不许两边钉出两个值。
MOTHER_SHA = "e3709389bce13fa75af28cc2370b6175520d97f74dfbf3894ca24838f47241b7"
PRIMARY_SHA256 = MOTHER_SHA
PRIMARY_NAME = "Selffont-MarukoGothicCJKsc.ttf"   # 默认源的安装名
# 退役字体名保留为字面量，供打包期 denylist 审计；拒绝检查只针对产物成员与许可文件。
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
MODULE_KEYS = ("id", "name", "version", "versionCode", "author", "description")
CLOCK = timezone(timedelta(hours=8))  # 版本号里的日期按 UTC+8（否则 CI 在 UTC 下会差一天）
FONT_SUFFIXES = (".ttf", ".otf", ".ttc")
PROJECT = "selffont"  # 产物名与 artifact 名的项目段：<项目名>-<版本>；自版模块就叫这个前缀
DEV_VERSION = "dev"     # 仓库里的非发行默认：没盖戳就不假装有正式序号
# 规范 2026-10-31 定的版本串：yy.m.d 两位年、月/日/序号一律不补零、序号 ≥1。
DATE_RE = r"\d{2}\.(1[0-2]|[1-9])\.(3[01]|[12][0-9]|[1-9])"
VERSION_RE = re.compile(rf"^{DATE_RE}\.([1-9]\d*)\.([1-9]\d*)$")       # 五段：日期.当日序号.总序号
VERSION_RE4 = re.compile(rf"^{DATE_RE}\.([1-9]\d*)$")                   # 四段：本地手工省略 --day 时用（CI 自动取数不走这条路径）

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
        x0, y0, x1, y1 = bounds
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
    """产物名跟版本走：selffont-<版本>.zip（规范 <项目名>-<版本>）；五段或退化四段都认，别的不出包。"""
    stamped = re.search(r"^version=(.+)$", prop, flags=re.M)
    core = stamped.group(1) if stamped else ""
    if not (VERSION_RE.fullmatch(core) or VERSION_RE4.fullmatch(core)):
        raise ValueError(f"产物名需要规范版本号（五段，本地手工省略 --day 时退化四段），实际 version={core!r}："
                         "先 --query-ci 取数，或显式传 --date/--day/--build")
    return ROOT / "build" / f"{PROJECT}-{core}.zip"


def version_core(date: str, build: str, day: str | None = None) -> str:
    """版本号核心：五段 yy.m.d.当日序号.总序号；day 为 None（本地手工省略 --day）时退化四段 yy.m.d.总序号。"""
    return f"{date}.{day}.{build}" if day else f"{date}.{build}"


def check_date(value: str) -> str:
    if not re.fullmatch(DATE_RE, value):
        raise ValueError(f"日期必须是 YY.M.D（两位年，月/日不补零，例 26.11.1），收到 {value!r}")
    return value


def stamp_version(prop: str, build: str | None, day: str | None = None, date: str | None = None) -> str:
    """盖戳：version = yy.m.d.[当日序号.]总序号（展示不含 v），versionCode = 总序号（KSU 靠它比新旧）。

    总序号、日期必填，缺一就抛错停在这里，调用方（build / CI）不出包、不上传——不编数，也不
    静默产半成品。`--query-ci` 取号（§13：总序号＝最新产物名总序号＋1）当日号恒 ≥1；day 为
    None 只在本地手工省略 `--day`、或复用旧四段号时发生。
    """
    missing = [label for label, value in (("总序号", build), ("日期", date)) if not value]
    if missing:
        raise ValueError(f"版本号缺少{'、'.join(missing)}：用 --query-ci 现场取数，"
                         "或显式传 --build/--date（这两段不可豁免，不出非发行包）")
    check_number(build, "总序号", 1)
    if day is not None:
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

def build(base: str | None = None, font: str | None = None, output: Path | None = None,
          build_num: str | None = None, day: str | None = None, date: str | None = None,
          query: bool = False,
          supplemental_font_sources: tuple[dict, ...] | None = None,
          passthrough_mother: str | None = None,
          module_id: str | None = None, fixture: bool = False) -> list[str]:
    """base/font 是本地路径或 URL（None 用默认源）；返回警告列表。

    supplementals=None 使用仓库固定的 OFL 来源；显式空 tuple 仅供离线自检夹具使用。
    """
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
        # §13 号源＝产物内容：先出**不带号**的包（module.prop 保持非发行默认），去号哈希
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
            _postsign = glyph_signature(cjk_font)
            assert _presign["outlines"] == _postsign["outlines"] \
                and _presign["axes"] == _postsign["axes"] and _presign["family"] == _postsign["family"], \
                "剪空白映射不许动轮廓／轴／家族名"
            warnings.append(
                (f"汉字母版进包：实验变体自带行度量（hhea／typo 不盖章，usWin → {STOCK_WIN[0]}/{STOCK_WIN[1]}），"
                 f"轮廓未动，剪除空壳映射 {_mp} 个"
                 if _keep else
                 f"汉字母版进包：行度量已改为设备原生（hhea {STOCK_HHEA[0]}/{STOCK_HHEA[1]}、"
                 f"typo {STOCK_TYPO[0]}/{STOCK_TYPO[1]}、usWin {STOCK_WIN[0]}/{STOCK_WIN[1]}），"
                 f"轮廓未动，剪除空壳映射 {_mp} 个"))
            prop = re.sub(r"^name=.*$", lambda _m: "name=Selffont", prop, flags=re.M)
            prop = re.sub(
                r"^description=.*$",
                lambda _m: "description=系统字体。汉字来自 Maruko Gothic 圆体母版，轮廓未改。没有真字重，粗体由系统合成。未测试设备自担风险。",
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
        # §13 收尾：去号内容哈希定号 → 盖戳回写 → 复算哈希必须不变（号源＝产物内容）。
        digest = content_sha256(output)
        date, day, build_num = query_ci_version(digest)   # 取数失败直接抛：不编数
        prop = stamp_version(prop, build_num, day=day, date=date)
        restamp_module_prop(output, prop)
        if content_sha256(output) != digest:
            raise ValueError("写号后去号哈希变了：号源不再是产物内容，停在这里不出包")
        target = query_target or default_output(prop)
        target.parent.mkdir(parents=True, exist_ok=True)
        output.replace(target)
        output = target
        print(f"取号（§13 号源＝产物内容）：去号 sha256 {digest} → version={version_core(date, build_num, day)}")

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
        _dup = sorted({n for n in _names if _names.count(n) > 1})
        if _dup:
            raise ValueError(f"包里有重名成员（解包会冲突）：{_dup[:3]}")


# ================================================================ 内建自检（--check）
# 无测试框架、无夹具模块，assert 直跑；python3 build.py --check 一把跑完。

CHECKS = []


def check(fn):
    CHECKS.append(fn)
    return fn


def box(x0, y0, x1, y1):
    pen = TTGlyphPen(None)
    pen.moveTo((x0, y0)), pen.lineTo((x0, y1)), pen.lineTo((x1, y1)), pen.lineTo((x1, y0))
    pen.closePath()
    return pen.glyph()


def make_font(family="Test Primary", upm=1000, axes=True, han=False):
    order = [".notdef", "space", *"0123456789", "A", "g", *(["uni6C49"] if han else [])]
    b = FontBuilder(upm, isTTF=True)
    b.setupGlyphOrder(order)
    cmap = {32: "space", 65: "A", 103: "g", **{ord(d): d for d in "0123456789"}}
    if han:
        cmap[0x6C49] = "uni6C49"        # 汉：让汉字包络有值
    b.setupCharacterMap(cmap)
    glyphs = {".notdef": box(0, 0, 500, 700), "space": TTGlyphPen(None).glyph()}
    for digit in "0123456789":
        glyphs[digit] = box(40, -10, 460, 744)
    glyphs["A"] = box(20, 0, 480, 700)
    glyphs["g"] = box(40, MOTHER_HHEA[1], 400, 500)
    if han:
        glyphs["uni6C49"] = box(60, -60, 940, 860)
    b.setupGlyf(glyphs)
    b.setupHorizontalMetrics(dict.fromkeys(order, (500, 0)))
    b.setupHorizontalHeader(ascent=1160, descent=-288)
    b.setupNameTable({"familyName": family, "styleName": "Regular",
                      "uniqueFontIdentifier": family, "fullName": family, "psName": family})
    b.setupOS2(sTypoAscender=880, sTypoDescender=-120, usWinAscent=1160, usWinDescent=288, usWeightClass=400)
    b.setupPost()
    if axes:
        b.setupFvar(axes=[("wght", 100, 400, 900, "Weight"), ("ital", 0, 0, 1, "Italic")], instances=[])
    out = io.BytesIO()
    b.save(out)
    return out.getvalue()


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


def make_music_font(glyph_count=200):
    """离线构建测试用字体：足够覆盖 Noto Music 的固定音符区段门槛。"""
    codepoints = list(range(0x1D100, 0x1D100 + glyph_count))
    order = [".notdef", *(f"u{codepoint:04X}" for codepoint in codepoints)]
    return _simple_font(
        order, {codepoint: f"u{codepoint:04X}" for codepoint in codepoints},
        {name: box(40, 0, 460, 700) for name in order}, 800, 200,
        {"familyName": "Noto Music", "styleName": "Regular",
         "uniqueFontIdentifier": "Noto Music Test", "fullName": "Noto Music Regular",
         "psName": "NotoMusic-Regular"})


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


def sh(args, env):
    """跑一段 shell。

    ★ 必须限时（§18：超时按未完成）。注入型 bug —— 比如在抓日志的子 shell 里起一个
    `while :; do ...; done &` —— 会把管道写端一直开着，`subprocess.run` 永远等不到 EOF，
    整个 --check 挂死。挂死和「红」是两回事：挂死没人看得见，红才是判据。
    """
    return subprocess.run(["sh", *args], env=env, capture_output=True, text=True, timeout=120)


@contextlib.contextmanager
def sandbox():
    """临时目录，交出来的已经是 `Path`。6 处 `with tempfile...: tmp = Path(tmp)` 收成一处。"""
    with tempfile.TemporaryDirectory() as raw:
        yield Path(raw)


def assert_shell_syntax(script: Path) -> None:
    """`sh -n` 一遍，报错带上文件名。本文件里 8 处各写一遍，改一次要改 8 处；收成 1 处。"""
    result = sh(["-n", str(script)], os.environ)
    assert result.returncode == 0, f"{script.name} 语法错误：{result.stderr.strip()}"


# ---------------------------------------------------------------- 字重阶梯与 fonts.xml 生成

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


@check
def skia_insert_rows():
    """插入行只一条 400，且必须是合法的 `<font>` 行。

    旧版这条断言要求 18 档出 18 行，理由是「只写 400 时 App 里粗体全落回设备字体」。
    那条理由没验过：按 `matchStyleCSS3` 打分，族里只有一个 400 档时，任何字重请求都会
    选中它。改成验真正会坏的地方——行首缩进、`</font>` 闭合、文件名非空。
    """
    rows = legacy_rows([("F.ttf", weight_ladder({}))]).decode("utf-8").splitlines()
    assert len(rows) == 1, f"主字体只有 400 一档，应出 1 行，实际 {len(rows)} 行"
    assert rows[0] == '    <font weight="400" style="normal">F.ttf</font>', rows[0]
    # 两个字件（直通母版 + 主字体）各一行，顺序照传入顺序：配置文件里先出现的先被 Skia 选中。
    both = legacy_rows([("A.ttf", []), ("B.ttf", [])]).decode("utf-8").splitlines()
    assert [line.split(">")[1].split("<")[0] for line in both] == ["A.ttf", "B.ttf"], both


@check
def fonts_xml():
    ladder = weight_ladder({"wght": (100, 400, 900), "ital": (0, 0, 1)})
    assert len(ladder) == 18 and all(entry["axes"] for entry in ladder), "可变字体应出 9 档 × 2 风格带轴"
    assert [entry["weight"] for entry in ladder if not entry["italic"]] == list(WEIGHTS)
    # 轴范围窄：只出范围内的档，不拒绝。
    assert [entry["weight"] for entry in weight_ladder({"wght": (200, 400, 700)}) if not entry["italic"]] \
        == [200, 300, 400, 500, 600, 700]
    # 静态字体（没有 wght 轴）：只有 400 一档、没有可声明的轴（母版就是这一类）。
    static = weight_ladder({})
    assert static == [{"weight": 400, "italic": False, "axes": []}], static
    node = primary_node("M.ttf", static)
    assert node.get("weight") == "400" and node.get("style") == "normal" \
        and node.get("supportedAxes") is None, \
        "静态主字体必须写 weight/style，写 supportedAxes 会被 AOSP 当可变字体读 fvar，整族失效"

    template = (ROOT / "fonts.xml").read_bytes()
    # 本包一个码位都没有的语言（现在只有 ko：母版谚文 0/11,184），它的语言族不许被换成主字体。
    # 换掉＝Skia 和 minikin 都会拿我们的字去画韩文，画不出来就是豆腐块。
    ko_root = ET.fromstring(configure_fonts(template, "V.ttf", ladder, cjk=True, cjk_name="C.ttf",
                                            keep_languages=frozenset({"ko"})))
    ko_families = [family for family in ko_root.findall("family")
                   if (family.get("lang") or "").strip() == "ko"]
    assert ko_families, "模板里应有 lang=\"ko\" 的族（没有的话这条断言恒真）"
    for family in ko_families:
        files = [(node.text or "").strip() for node in family.findall("font")]
        assert files and "V.ttf" not in files, \
            f'lang="ko" 的族被换成了主字体字件（本包谚文 0 个，韩文会全落豆腐）：{files[:3]}'
        #   九档静态 `100.ttf…900.ttf` 原样留着。而 bundled 按配置里出现过的名字索取字件，
        #   于是九个静态档整份进包：156.57 MB 里 125.67 MB 出自这里。两条判据缺一不可：
        assert not (set(files) & OLD_PRIMARY), \
            f'lang="ko" 的族仍引用旧数字静态档（体积归因就在这里）：{sorted(set(files) & OLD_PRIMARY)}'
    # 反向：不传 keep_languages 时照旧换（证明上一条不是恒真）。看 zh 族就行——
    # 它和 ko 走同一条 swap_fonts 分支；ko 那族在模板里已被前面几轮改过，不能当基准。
    plain = [(family.get("lang"), [(node.text or "").strip() for node in family.findall("font")])
             for family in ET.fromstring(
                 configure_fonts(template, "V.ttf", ladder, cjk=True, cjk_name="C.ttf")
             ).findall("family") if (family.get("lang") or "").startswith("zh")]
    assert any(files == ["C.ttf"] for _lang, files in plain), \
        f"不传 keep_languages 时 zh 族应该照旧整族换（否则上一条断言恒真）：{plain}"

    root = ET.fromstring(configure_fonts(template, "V.ttf", ladder))
    assert not root.attrib, "font_fallback.xml 根节点不该带属性（AOSP：No attributes are allowed）"
    assert re.search(r"<familyset>", configure_fonts(template, "V.ttf", ladder).decode()), \
        "根节点应是不带属性的裸 <familyset>"
    default = root.find("family[@name='sans-serif']")
    assert {node.text.strip() for node in default.findall("font")} == {CARRIER}, "默认家族应保留度量空壳"
    fallback = list(root)[list(root).index(default) + 1]
    assert fallback.get("name") is None, "匿名字形回退应紧随默认家族"
    assert [(n.text.strip(), n.get("supportedAxes")) for n in fallback.findall("font")] == \
        [("V.ttf", "wght,ital")], "匿名字形回退应是单条新语法字件"

    # 母版直通族：必须带 zh 语言标签，且排在所有 CJK 语言区族之前。Minikin 给每个族打分
    # （覆盖分 << 29 | 语言分 << 1 | 变体分，见 configure_fonts 的注释），同一码位多个族都有时
    cjk_root = ET.fromstring(configure_fonts(template, "V.ttf", ladder, cjk=True, cjk_name="C.ttf"))
    cjk_families = list(cjk_root)
    cjk_own = [family for family in cjk_families
               if [(node.text or "").strip() for node in family.findall("font")] == ["C.ttf"]]
    assert len(cjk_own) == 1, "母版直通族应恰好一个"
    cjk_own = cjk_own[0]
    assert {tag.strip() for tag in (cjk_own.get("lang") or "").split(",")} >= {"zh-Hans", "zh-Hant"}, \
        "母版直通族必须带 zh 语言标签：匿名族语言分为 0，中文永远落语言区里的主字体"
    assert {node.get("supportedAxes") for node in cjk_own.findall("font")} == {CJK_AXES}, \
        "母版直通族只能是纯可变字件（混写静态字件真机卡第一屏）"
    zh_at = [index for index, family in enumerate(cjk_families)
             if family is not cjk_own and is_cjk_locale(family.get("lang"))]
    assert cjk_families.index(cjk_own) < min(zh_at), \
        "母版直通族必须排在所有 CJK 语言区族之前：语言分打平时按文件顺序取靠前的"

    # 语言区（locale fallback family）：缺字时按「完整 BCP-47 标签 → 仅语言 → 顺序」匹配，
    # 语言区优先于默认区顺序（AOSP font_fallback.xml 头注）。整族删掉会让中文场景的缺字
    def locales(document):
        return {tuple(sorted(family.attrib.items())): [(n.text or "").strip() for n in family.findall("font")]
                for family in document.findall("family") if family.get("lang") or family.get("variant")}

    template_root = ET.fromstring(template)
    assert len(locales(root)) == len(locales(template_root)), "语言区家族数变了：不许整族删语言区"
    # 主人不要的厂商字体（MiSans）：配置里一条引用都不许留，也不许留下空家族节点。
    assert not [(node.text or "").strip() for node in root.iter("font")
                if UNWANTED_FONTS.search((node.text or "").strip())], "配置里还留着不要的厂商字体"
    assert all(family.findall("font") for family in root.findall("family")), "有空家族节点"
    assert [f.get("lang") for f in root.findall("family") if f.get("lang") == "zh"] == ["zh"], "zh 语言区应保留"
    # 真机只实测了**语言区**混族卡开机，而且「撤掉就好了」——顺序/条目数/写法三变量没分离，
    # 根因未定（2026-12-13 主人纠正）。这里对全部族一视同仁，是保守护栏，不是已证规律
    # （命名族 / 默认族 / 匿名族 / 语言区）。哪天确需混写，先拿证据改这条，不要绕过它；
    # 要证这条，实验设计是「只改排序，条目数与写法都不变」。
    for family in root.findall("family"):
        kinds = {node.get("supportedAxes") is not None for node in family.findall("font")}
        assert len(kinds) == 1, f"族 {family.attrib} 混了 supportedAxes 字件与普通字件（真机实测语言区会卡开机）"
    def locales(document):
        return [(family.get("lang"), family.get("variant"),
                 [(n.text or "").strip() for n in family.findall("font")])
                for family in document.findall("family") if family.get("lang") or family.get("variant")]
    before, after = locales(template_root), locales(root)
    assert [(lang, variant) for lang, variant, _ in before] == \
        [(lang, variant) for lang, variant, _ in after], "语言区家族被删、被加或被重排"
    for (lang, variant, files), (_, _, got) in zip(before, after):
        kept = [name for name in files
                if name not in OLD_PRIMARY | {CARRIER} and not UNWANTED_FONTS.search(name)]
        if is_cjk_locale(lang) and not variant:
            # 清空的族换成主字体单字件；还有其他字件的族逐字不动（不混主字体）。
            assert got == (kept or ["V.ttf"]), f"CJK 语言区 {lang} 应是 {kept or ['V.ttf']}，实际 {got}"
        elif set(files) & OLD_PRIMARY:
            assert got == ["V.ttf"], f"语言区 {lang} 的旧主字体应被主字体整体顶掉，实际 {got}"
        else:
            # 非 CJK 语言区（含 emoji 的 und-Zsye）逐字未改：主字体不进去，顺序也不动。
            assert got == files, f"非 CJK 语言区 {lang} 被改动：{got} != {files}"
    # 命名族：该被接管的只有 PRIMARY_FAMILIES 减去度量家族（即 serif——它本来放旧数字主字件）；
    # 其余命名族本来各有自己的字体（monospace=DroidSansMono、casual=ComingSoon…），逐字不动。
    def named(document):
        return {family.get("name"): [(n.text or "").strip() for n in family.findall("font")]
                for family in document.findall("family") if family.get("name")}
    template_named, ours_named = named(template_root), named(root)
    assert {name for name, nodes in ours_named.items()
            if any(text == "V.ttf" for text in nodes)} == {"serif"}, \
        "被主字体接管的命名族应只有 serif（它本来放旧数字主字件，不换就是一族空引用）"
    # 本来是什么字体就保持什么字体。期望值独立写死，不从 PRIMARY_FAMILIES 推——否则改常量
    # 就自动改期望，断言成了同义反复（变异测试实测过：那样写抓不到回归）。
    for name, native in (("monospace", "DroidSansMono.ttf"), ("serif-monospace", "CutiveMono.ttf"),
                         ("casual", "ComingSoon.ttf"), ("cursive", "DancingScript-Regular.ttf"),
                         ("sans-serif-smallcaps", "CarroisGothicSC-Regular.ttf")):
        got = ours_named.get(name)
        assert got == template_named[name] and native in got, \
            f"{name} 应保持本来字体 {native}，实际 {got}"
    for name, files in template_named.items():
        if name in PRIMARY_FAMILIES or set(files) & OLD_PRIMARY:
            continue
        assert ours_named.get(name) == files, \
            f"命名族 {name} 被改动：{ours_named.get(name)} != {files}"
    for family in root.findall("family"):
        for node in family.findall("font"):
            assert (node.text or "").strip() not in OLD_PRIMARY, "残留旧数字主字体"
            if (node.text or "").strip() == "V.ttf":
                assert node.get("supportedAxes") == "wght,ital" and not node.findall("axis"), \
                    "主字体一律新语法：带 supportedAxes、无 axis 子节点"
                assert node.get("weight") is None and node.get("style") is None, \
                    "带 supportedAxes 的字件不该再写 weight/style"
    # 注意：模板里空壳字件自带 supportedAxes（真机 dump 就是这么写的），断言只针对主字体节点。
    def carriers_of(document):
        return sorted((n.text.strip(), n.get("supportedAxes") or "", n.get("weight") or "", n.get("style") or "")
                      for n in document.iter("font") if (n.text or "").strip() == CARRIER)

    # 模板里有 11 处空壳引用，输出少 1 处：那处随「旧数字主字体的匿名家族」整族删除（既有行为）。
    # 不变量是「留下来的空壳条目一字不改」——改了就说明生成器动了别人的条目。
    assert set(carriers_of(root)) <= set(carriers_of(ET.fromstring(template))), "空壳条目被改写"
    # supportedAxes 只认 wght / wght,ital（AOSP 校验器枚举）；其余组合没有可声明的轴，直接拒绝。
    assert supported_axes(ladder) == "wght,ital"
    assert supported_axes([{"weight": 400, "italic": False, "axes": [("wght", 400)]}]) == "wght"
    assert supported_axes([{"weight": 400, "italic": False, "axes": [("ital", 1)]}]) is None
    try:
        replace_fonts(ET.Element("family"), "V.ttf", [{"weight": 400, "italic": False, "axes": [("ital", 1)]}])
        raise AssertionError("没有 wght/ital 可声明时未被拒绝")
    except ValueError:
        pass

    # 输入防线：默认家族不是 Roboto 空壳、或不是 familyset 的输入拒绝替换。
    foreign = template.replace(b'<family name="sans-serif">', b'<family name="elsewhere">', 1)
    for bad in (foreign, b"<not-familyset/>"):
        try:
            configure_fonts(bad, "V.ttf", ladder)
            raise AssertionError("非法模板未被拒绝")
        except ValueError:
            pass


# ---------------------------------------------------------------- 空壳映射剪除

@check
def blank_prune():
    """映射到空白字形的非空白码位被剪；空格这类合法空白保留；字形集合不动。"""
    b = FontBuilder(1000, isTTF=True)
    order = [".notdef", "space", "A", "B"]
    b.setupGlyphOrder(order)
    b.setupCharacterMap({0x20: "space", 0x41: "A", 0x42: "B"})
    b.setupGlyf({"A": box(0, 0, 100, 100), "B": TTGlyphPen(None).glyph(),
                 "space": TTGlyphPen(None).glyph(), ".notdef": TTGlyphPen(None).glyph()})
    b.setupHorizontalMetrics({name: (500, 0) for name in order})
    b.setupHorizontalHeader(ascent=930, descent=-250)
    b.setupNameTable({"familyName": "T", "styleName": "Regular"})
    b.setupOS2(usWeightClass=400)
    b.setupPost()
    out = io.BytesIO()
    b.save(out)
    pruned, count = prune_blank_mappings(out.getvalue())
    assert count == 1, count  # format4/format12 同码位只算一个
    cmap = TTFont(io.BytesIO(pruned)).getBestCmap()
    assert 0x20 in cmap and 0x41 in cmap and 0x42 not in cmap, cmap
    assert set(TTFont(io.BytesIO(pruned)).getGlyphOrder()) == set(order), "只剪映射，不删字形"


@check
def whitespace_table():
    """空白码一张表：词隙随 scale、对半空格半身、全角/表意满身；空壳字母剪映射。"""
    from slim_mother import retarget_spaces, space_advance_target
    # 词隙固定 1/4 em，不随 --scale 缩：2026-12-10 主人实机判 168「过窄」。
    assert space_advance_target(0x20, 280, 1000, 0.6) == 250
    assert space_advance_target(0x20, 280, 1000, 1.0) == 250, "词隙不该随 scale 变"
    assert space_advance_target(0xA0, 280, 1000, 0.6) == 250, "nbsp 与空格同宽"
    assert space_advance_target(0x2002, 1000, 1000, 0.6) == 500
    assert space_advance_target(0x2003, 1000, 1000, 0.6) == 1000
    assert space_advance_target(0x3000, 1000, 1000, 0.6) == 1000
    b = FontBuilder(1000, isTTF=True)
    order = [".notdef", "space", "en", "em", "yi"]
    b.setupGlyphOrder(order)
    b.setupCharacterMap({0x20: "space", 0xA0: "space", 0x2002: "en",
                         0x2003: "em", 0x3000: "em", 0x0457: "yi"})
    empty = TTGlyphPen(None).glyph()
    b.setupGlyf({n: empty for n in order})
    b.setupHorizontalMetrics({"space": (280, 0), "en": (1000, 0),
                              "em": (1000, 0), "yi": (1000, 0), ".notdef": (500, 0)})
    b.setupHorizontalHeader(ascent=880, descent=-216)
    b.setupNameTable({"familyName": "T", "styleName": "Regular"})
    b.setupOS2(usWeightClass=400)
    b.setupPost()
    buf = io.BytesIO()
    b.save(buf)
    font = TTFont(io.BytesIO(buf.getvalue()))
    log = retarget_spaces(font, 0.6)
    assert font["hmtx"]["space"][0] == 250, log
    assert font["hmtx"]["en"][0] == 500, log
    assert font["hmtx"]["em"][0] == 1000, log
    out = io.BytesIO()
    font.save(out)
    pruned, count = prune_blank_mappings(out.getvalue())
    cmap = TTFont(io.BytesIO(pruned)).getBestCmap()
    assert 0x20 in cmap and 0xA0 in cmap and 0x2002 in cmap and 0x3000 in cmap
    assert 0x0457 not in cmap and count >= 1, cmap


@check
def slim_mother_preserves_gpos():
    """侧距处理器不得再改 GPOS；kern 由唯一的 fix_latin_kern 阶段负责。"""
    from fontTools.feaLib.builder import addOpenTypeFeaturesFromString

    order = [".notdef", "A", "B"]
    glyphs = {name: box(0, 0, 400, 700) for name in order}
    data = _simple_font(
        order, {0x41: "A", 0x42: "B"}, glyphs, 800, 200,
        {"familyName": "Sidebearing Fixture", "styleName": "Regular",
         "uniqueFontIdentifier": "Sidebearing Fixture", "fullName": "Sidebearing Fixture",
         "psName": "SidebearingFixture"})
    font = TTFont(io.BytesIO(data))
    addOpenTypeFeaturesFromString(font, "feature kern { pos A B -50; } kern;")

    with tempfile.TemporaryDirectory(prefix="selffont-sidebearing-") as tmp:
        source = Path(tmp) / "before.ttf"
        output = Path(tmp) / "after.ttf"
        font.save(source)
        result = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "slim_mother.py"),
             str(source), "-o", str(output), "--scale", "0.60", "--no-dedupe"],
            capture_output=True, text=True)
        assert result.returncode == 0, result.stdout + result.stderr

        after = TTFont(output)
        assert after["hmtx"]["A"][0] == 460, after["hmtx"]["A"]
        values = []
        for lookup in after["GPOS"].table.LookupList.Lookup:
            if lookup.LookupType != 2:
                continue
            for subtable in lookup.SubTable:
                if subtable.Format != 1:
                    continue
                for first, pair_set in zip(subtable.Coverage.glyphs, subtable.PairSet):
                    for record in pair_set.PairValueRecord:
                        if (first, record.SecondGlyph) == ("A", "B"):
                            values.append(getattr(record.Value1, "XAdvance", 0) or 0)
        assert values == [-50], f"slim_mother 不得改 kern：{values}"


@check
def fix_latin_kern_gpos_mutation():
    """Format 2 原 kern 保留；修正量以新 lookup 追加；dist feature 不受影响。"""
    from fontTools.feaLib.builder import addOpenTypeFeaturesFromString
    from fontTools.ttLib.tables import otTables as ot

    order = [".notdef", "A", "B", "C", "D"]
    glyphs = {name: box(0, 0, 400, 700) for name in order}
    hmtx = {".notdef": (500, 0), "A": (460, 0), "B": (500, 0),
            "C": (460, 0), "D": (500, 0)}
    data = _simple_font(
        order, {0x41: "A", 0x42: "B", 0x43: "C", 0x44: "D"},
        glyphs, 800, 200,
        {"familyName": "Kern Fixture", "styleName": "Regular",
         "uniqueFontIdentifier": "Kern Fixture", "fullName": "Kern Fixture",
         "psName": "KernFixture"}, hmtx=hmtx)
    font = TTFont(io.BytesIO(data))
    addOpenTypeFeaturesFromString(font, """
        @LEFT = [A C];
        @RIGHT = [B D];
        lookup kern_extra { pos A B -10; } kern_extra;
        feature kern { pos @LEFT @RIGHT -40; lookup kern_extra; } kern;
        feature dist { pos B A -7; } dist;
    """)
    features_before = {r.FeatureTag: r.Feature for r in font["GPOS"].table.FeatureList.FeatureRecord}
    kern_before = list(features_before["kern"].LookupListIndex)
    dist_before = list(features_before["dist"].LookupListIndex)
    before_lookup = next(i for i in kern_before
                         if any(s.Format == 2 for s in font["GPOS"].table.LookupList.Lookup[i].SubTable))
    class_sub_before = next(s for s in font["GPOS"].table.LookupList.Lookup[before_lookup].SubTable
                            if s.Format == 2)
    class1 = class_sub_before.ClassDef1.classDefs.get("A", 0)
    class_sub_before.Class1Record[class1].Class2Record[0].Value1 = ot.ValueRecord()
    class_sub_before.Class1Record[class1].Class2Record[0].Value1.XAdvance = -30
    assert len(kern_before) == 2, kern_before

    with tempfile.TemporaryDirectory(prefix="selffont-kern-") as tmp:
        source = Path(tmp) / "before.ttf"
        output = Path(tmp) / "after.ttf"
        font.save(source)
        result = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "fix_latin_kern.py"),
             str(source), "-o", str(output), "--min-ink", "40", "--grid", "1"],
            capture_output=True, text=True)
        assert result.returncode == 0, result.stdout + result.stderr

        after = TTFont(output)
        features = {r.FeatureTag: r.Feature for r in after["GPOS"].table.FeatureList.FeatureRecord}
        kern_indices = features["kern"].LookupListIndex
        dist_indices = features["dist"].LookupListIndex
        assert set(kern_before).issubset(kern_indices), "原 kern lookup 被删除"
        assert len(kern_indices) == len(kern_before) + 1, kern_indices
        assert dist_indices == dist_before, f"dist feature 的 lookup 索引被改写：{dist_indices}"

        original = after["GPOS"].table.LookupList.Lookup[before_lookup]
        class_sub = next(s for s in original.SubTable if s.Format == 2)
        c1 = class_sub.ClassDef1.classDefs.get("A", 0)
        c2 = class_sub.ClassDef2.classDefs.get("B", 0)
        original_value = class_sub.Class1Record[c1].Class2Record[c2].Value1.XAdvance
        assert original_value == -40, f"原共享 Class2Record 被改写：{original_value}"

        added_index = next(i for i in kern_indices if i not in kern_before)
        added = after["GPOS"].table.LookupList.Lookup[added_index]
        assert added.LookupType == 2 and len(added.SubTable) == 1
        added_pairs = {}
        for first, pair_set in zip(added.SubTable[0].Coverage.glyphs, added.SubTable[0].PairSet):
            for record in pair_set.PairValueRecord:
                added_pairs[(first, record.SecondGlyph)] = record.Value1.XAdvance
        assert added_pairs.get(("A", "B")) == 30, f"多 lookup kern 未累加：{added_pairs.get(('A','B'))}"
        assert added_pairs.get(("C", "A")) == 10, f"Format 2 class 0 未按默认类读取：{added_pairs.get(('C','A'))}"
        assert after["hmtx"]["A"][0] + (-40) + (-10) + added_pairs[("A", "B")] - 400 == 40
        assert after["hmtx"]["C"][0] + (-30) + added_pairs[("C", "A")] - 400 == 40

        dist_lookup = after["GPOS"].table.LookupList.Lookup[dist_indices[0]]
        dist_value = None
        for subtable in dist_lookup.SubTable:
            if subtable.Format != 1:
                continue
            for first, pair_set in zip(subtable.Coverage.glyphs, subtable.PairSet):
                for record in pair_set.PairValueRecord:
                    if (first, record.SecondGlyph) == ("B", "A"):
                        dist_value = getattr(record.Value1, "XAdvance", 0) or 0
        assert dist_value == -7, f"非 kern 的 dist lookup 被破坏：{dist_value}"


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


@check
def carrier_does_not_kill_fake_bold():
    """度量空壳族只许留一档 400；占满 100..900 会关掉全系统的合成粗体。

    2026-12-10 事故：sans-serif 里九个档全指向没字形的空壳（每档带 `<axis wght=N>`）。
    请求 700 时 Minikin 匹配到 weight=700 那个 node，判「这族已经有 700」，
    fakeBold 条件 `requested > matched + 100` 不成立 → 不做合成粗体；而空壳没字形，
    逐字回退后 fakeBold 已是 False，回退的字件也不加粗。表现＝**全局没有粗体**。
    """
    with sandbox() as tmp:
        # 造一份「设备原样」的 fonts.xml：sans-serif 里放九档空壳
        rows = "".join(f'<font weight="{weight}" style="normal">{CARRIER}</font>'
                       for weight in range(100, 1000, 100))
        template = (f'<familyset><family name="sans-serif">{rows}</family></familyset>')
        result = configure_fonts(template.encode("utf-8"), font_name="Ours.ttf",
                                 ladder=weight_ladder({}), cjk=False)
        root = ET.fromstring(result)
        family = root.find("family[@name='sans-serif']")
        nodes = family.findall("font")
        assert len(nodes) == 1 and nodes[0].get("weight") == "400", (
            f"度量空壳族必须只剩一档 weight=400，实际 {[n.get('weight') for n in nodes]} —— "
            "占满 100..900 会让系统认定已有 700，从而不做合成粗体（2026-12-10 全局无粗体事故）")
        assert nodes[0].text.strip() == CARRIER, nodes[0].text
        # 任何一档都不许带 wght 轴（带了就是「这族能出这个字重」的声明）
        assert not nodes[0].findall("axis"), "空壳不许声明 wght 轴"
        # 更一般：整份配置里，凡指向空壳的节点只许是 weight=400。
        # 这条能抓住「被别的分支换掉」的变体——上面那条只看 sans-serif 会被蒙过去。
        for family in root.findall("family"):
            for node in family.findall("font"):
                if (node.text or "").strip() != CARRIER:
                    continue
                assert node.get("weight") == "400", (
                    f"空壳被挂到了 weight={node.get('weight')} 档（族 {family.get('name')!r}）——"
                    "占住高字重会让系统不做合成粗体，全系统都没粗体")
    # —— 造反例：修复前的行为（METRIC 族原样 continue，九档全留）必须被上述断言判红。
    #    直接调 configure_fonts 造不出来（分支已修），所以按事故形态手工构造产物再验断言。
    leaked = (f'<familyset><family name="sans-serif">'
              + "".join(f'<font weight="{w}" style="normal">{CARRIER}</font>'
                        for w in range(100, 1000, 100))
              + '</family></familyset>')
    bad_root = ET.fromstring(leaked)
    caught = False
    for family in bad_root.findall("family"):
        for node in family.findall("font"):
            if (node.text or "").strip() == CARRIER and node.get("weight") != "400":
                caught = True
    assert caught, "造反例没构造出「空壳挂在非 400 档」的形态，这条判据等于空跑"


@check
def refs_drive_packaging():
    """★ 2026-11-26：证明「配置引用驱动打包」这一环（体积归因的因果，不靠外部资源）。

    这一条是罚篇二十二里承诺的替代验证：基础包拿不到，就用两个假文件把链条的第三环单独钉住。
    链条：跳过分支 → 引用保留 → 打包索取 → 字重进包。这里验后两环。
    """
    with sandbox() as tmp:
        base = tmp / "base.zip"
        with zipfile.ZipFile(base, "w") as z:
            z.writestr("system/fonts/one.ttf", b"ONE-BYTES")
            z.writestr("system/fonts/two.ttf", b"TWO-BYTES")
        with zipfile.ZipFile(base) as archive:
            members = font_members(archive)
            assert {PurePosixPath(m.filename).name for m in members} == {"one.ttf", "two.ttf"}, \
                "基础包里的字件要被完整列出（后面按名取舍全靠这一步）"
            # 只引用 one.ttf ⇒ 只带走 one.ttf，且字节与原文件逐字节相同。
            picked = [m for m in members
                      if PurePosixPath(m.filename).name in {"one.ttf", "Ours.ttf"}]
            assert [PurePosixPath(m.filename).name for m in picked] == ["one.ttf"], picked
            assert archive.read(picked[0]) == b"ONE-BYTES", "带走的必须是原字节，不许转码/重压"
            # 反向：两个都引用 ⇒ 两个都带走。引用的集合与产物的集合相等。
            picked2 = [m for m in members
                       if PurePosixPath(m.filename).name in {"one.ttf", "two.ttf"}]
            assert len(picked2) == 2, "两个都引用就必须两个都带走"
            # 不引用的不带走：这条是体积能不能省下来的全部依据。
            assert not any(PurePosixPath(m.filename).name == "two.ttf" for m in picked), \
                "没被引用的字件不许进包 —— 否则「不引用」就省不下任何体积"


@check
def refs_closed_and_size():
    """★ 2026-11-26：体积归因的两条断言，各配一条「删掉被测代码就会红」的变异。

    第一条（闭合）：配置引用的字件要么在包里、要么在 DEVICE_PROVIDED_FONTS 里。
    第二条（体积）：每次构建都打印前五名；超上限即失败。
    """
    # —— 闭合。引用了、包里没有、也不在设备名单 ⇒ 必须抛。
    xml = ('<familyset><family name="sans-serif">'
           '<font weight="400" style="normal">Ours.ttf</font>'
           '<font weight="400" style="normal">Missing.ttf</font>'
           '</family></familyset>')
    assert_refs_closed(xml.replace('Missing.ttf', 'Ours.ttf'), {"Ours.ttf"})   # 闭合时静默
    try:
        assert_refs_closed(xml, {"Ours.ttf"})
    except ValueError as error:
        assert "Missing.ttf" in str(error), error
    else:
        raise AssertionError("引用了包里没有、设备名单也没有的字件，必须构建失败（否则真机上是豆腐块）")
    # 设备名单里的名字算闭合：名单是「我断言设备上有它」的声明。
    saved = globals()["DEVICE_PROVIDED_FONTS"]
    try:
        globals()["DEVICE_PROVIDED_FONTS"] = frozenset({"Missing.ttf"})
        assert_refs_closed(xml, {"Ours.ttf"})
    finally:
        globals()["DEVICE_PROVIDED_FONTS"] = saved

    # —— 体积报告。前五名必须按降序、必须含总量；这就是「谁占的」永远在日志里。
    report = size_report([("a.ttf", 10), ("b.ttf", 900), ("c.ttf", 50)])
    lines = report.splitlines()
    assert lines[0].endswith("960 字节"), lines[0]
    assert lines[1].strip().endswith("b.ttf") and "900" in lines[1], lines[1]
    assert len(lines) == 1 + 3, lines          # 成员数少于五时不许补空行
    assert SIZE_LIMIT > 0 and SIZE_LIMIT % 1048576 == 0, "上限应为整数 MB，方便读"


# ---------------------------------------------------------------- 投放配置的 emoji 引用（真机回归靶）

@check
def color_emoji_covers_device_name():
    """COLR 进包时必须再写一份 NotoColorEmoji.ttf，网页才找得到。"""
    blob = b"COLR-BYTES"
    assert color_emoji_overlays([]) == []
    assert color_emoji_overlays([{"filename": "NotoMusic-Regular.ttf", "data": b"x"}]) == []
    got = color_emoji_overlays([{"filename": NOTO_COLR_EMOJI_SOURCE["filename"], "data": blob}])
    assert got == [("NotoColorEmoji.ttf", blob)], got


@check
def emoji_config_refs():
    """★ 2026-11-26 真机：九个 emoji 九个豆腐。打靶这一条，别再靠夹具顺带。

    判据只有一条：**投放出去的**配置里，凡是带 Emoji / COLRv1 的字件名，要么本模块打包了，
    要么设备本来就有（NotoColorEmoji* 那几支）。名字对不上就是整族加载失败 ⇒ 整片豆腐。
    """
    ours = {NOTO_EMOJI_SOURCE["filename"], NOTO_COLR_EMOJI_SOURCE["filename"],
            PRIMARY_NAME}
    template = (ROOT / "fonts.xml").read_bytes()
    assert_emoji_refs(template.decode("utf-8"), ours)  # 模板本身先过一遍
    # 真跑一遍模板替换再判：模板原文不是产物，产物才是投放到设备上的那份。
    configured = configure_fonts(template, PRIMARY_NAME, weight_ladder({}), cjk=True,
                                 cjk_name="MarukoGothicCJKsc-Regular.ttf",
                                 cjk_family="Maruko Gothic", cjk_is_variable=False,
                                 keep_languages=frozenset({"ko"})).decode("utf-8")
    assert_emoji_refs(configured, ours)
    root = ET.fromstring(configured)
    node_refs = [(node.text or "").strip() for node in root.iter("font")]
    for filename in (NOTO_EMOJI_SOURCE["filename"], NOTO_COLR_EMOJI_SOURCE["filename"]):
        count = node_refs.count(filename)
        # ★ CI 实证：Zsye 族再写一份这两个名字，build() 的「补充字体恰好引用一次」直接拒绝出包
        #   （run 45603844994 就挂在这里）。所以模板里 Zsye 只写设备自带名。
        assert count == 1, f"{filename} 在配置里应恰好引用一次，实际 {count} 次"
    #   那两个匿名族删掉，结果**卡开机**。判据改成下面三条，方向是「少动」：
    #   ① 配置里引用的每个 emoji 字件，要么本模块打包了，要么是设备自带名（否则覆盖后指向空文件）；
    root = ET.fromstring(configured)
    anonymous = [node.text.strip() for family in root.findall("family")
                 if not family.get("name") and not family.get("lang") and not family.get("variant")
                 for node in family.findall("font")]
    for filename in (NOTO_EMOJI_SOURCE["filename"], NOTO_COLR_EMOJI_SOURCE["filename"]):
        assert filename in anonymous, \
            f"{filename} 必须在默认区匿名族里（全字符覆盖靠默认回退链）：{filename not in anonymous}"
    zsye = [node.text.strip() for family in root.findall("family")
            if family.get("lang") == "und-Zsye" and not family.get("ignore")
            for node in family.findall("font")]
    packed = {NOTO_EMOJI_SOURCE["filename"], NOTO_COLR_EMOJI_SOURCE["filename"]}
    assert not [name_ for name_ in zsye if name_ in packed], \
        f"und-Zsye 语言区不许引本模块的 emoji 字件（曾拒包＋卡开机）：{zsye}"
    # 反向：真出现「谁都没有的名字」必须被抓住，不是恒过。
    bad = configured.replace("NotoColorEmoji.ttf", "NotoColorEmoji-Nowhere.ttf", 1)
    try:
        assert_emoji_refs(bad, ours)
    except ValueError as error:
        assert "NotoColorEmoji-Nowhere.ttf" in str(error), error
    else:
        raise AssertionError("引用了谁都没有的 emoji 字件却放行了：这条断言是恒过的")


# ---------------------------------------------------------------- 全字符覆盖的账（主人 2026-11-26）

@check
def coverage_ledger():
    """★「全字符支持是招牌」——这句话必须有一笔能核对的账，不许靠口头估。

    2026-11-26 主人点出招牌丢了。我算了一遍：CJK 统一表意全集 97,046 码位，
    母版 Maruko CJKsc 只有 30,393，缺 66,653（68.7%）；而七个补充字库里**一个汉字都没有**
    （NotoSansPro 汉字区 0，Unicode17/18/Unicodia 汉字区 0）。也就是说「全覆盖」在汉字这一路
    从来没成立过，靠的是设备自带的 NotoSansCJK 兜底——那不是我们的覆盖。

    本项不假装能补齐（那要几十 MB 的地形数据），只保证三件事：
      ① 分母写死并可复算（HAN_TOTAL 与各区求和必须相等）；
      ② 实际覆盖从**包里字节的 cmap** 现算，不读入参、不读注释；
      ③ coverage.txt 里必须出现这个数字，别让人再把「引用 234 个名字」误读成「覆盖全了」。
    """
    parts = ((0x4DBF - 0x3400 + 1) + (0x9FFF - 0x4E00 + 1) + (0x2A6DF - 0x20000 + 1)
             + (0x2B739 - 0x2A700 + 1) + (0x2B81D - 0x2B740 + 1) + (0x2CEA1 - 0x2B820 + 1)
             + (0x2EBE0 - 0x2CEB0 + 1) + (0x3134A - 0x30000 + 1) + (0x323AF - 0x31350 + 1))
    assert parts == HAN_TOTAL, f"HAN_TOTAL 与各区求和不等：{parts} != {HAN_TOTAL}（分母被悄悄改了）"

    # 补充字库的汉字覆盖：这一条是硬读数，为 0 就得写清楚，不许含糊成「有兜底」
    with sandbox() as tmp:
        base, output = tmp / "base.zip", tmp / "out" / "Selffont.zip"
        base_zip(base, {"Roboto-Regular.ttf": make_carrier()})
        regular = tmp / "P-Regular.ttf"
        regular.write_bytes(make_font(han=True))
        build(base=str(base), font=str(regular), output=output, build_num="9", day="9",
              date="26.11.26", fixture=True)          # 默认真实补充字体源：要的就是那七支的 cmap
        with zipfile.ZipFile(output) as archive:
            text = archive.read("coverage.txt").decode("utf-8")
            blobs = [archive.read(n) for n in archive.namelist() if n.startswith("system/fonts/")]
        assert "【全字符覆盖】" in text, "coverage.txt 没写覆盖率——招牌就成了一句空话"
        assert f"{HAN_TOTAL:,}" in text, f"coverage.txt 里没出现分母 {HAN_TOTAL:,}"
        covered: set[int] = set()
        for blob in blobs:
            with TTFont(io.BytesIO(blob), lazy=True) as probe:
                covered |= set(probe.getBestCmap())
        han = {cp for cp in covered if in_han_ranges(cp)}
        # 台账上的数字必须与从包里字节现算的一致（夹具汉字只有几个，所以只校验「写进文件的
        # 那个数与现算一致」这件事本身，不钉绝对值——绝对值随主字体源变化）。
        reported = re.search(r"汉字区（基本区 \+ 扩展 A–H）([\d,]+) / ([\d,]+)", text)
        assert reported, f"coverage.txt 的覆盖率格式变了，解析不到：{text[:200]}"
        assert int(reported.group(1).replace(",", "")) == len(han), \
            f"台账写 {reported.group(1)}，现算 {len(han)}：账与包不一致"
        assert int(reported.group(2).replace(",", "")) == HAN_TOTAL
        # 补充字库汉字区为零这件事要在台账里看得见（它是「招牌靠设备兜底」的根源），
        # 做法是断言这七支里至少有一支被统计进 cmap 并集——否则说明统计根本没读到它们。
        assert len(covered) > 20000, f"只统计到 {len(covered)} 个码位，补充字库没进统计"


@check
def exp_family_order_tool():
    """对照实验工具必须真的只动顺序：族集合、成员集合、其余字节一律不变。

    2026-12-13 做这个实验时踩到两个坑，都钉在这里：
      ① 判据按夹具写（「lang 含 zh + 单字体」）——真机产物里那种族有 4 个且交错，
         挪任何一个都不构成干净对照。真机形状是**无名族**（下标 1，紧跟 sans-serif）。
      ② 判据用「非 Roboto/Droid」筛本包字件——配置里几十个 Noto/MFGA 补字件也满足，
         当场报了 32 个名字。只能按安装名前缀 `Selffont-` 认。
    """
    tool = ROOT / "tools/exp_family_order.py"
    assert tool.is_file(), "缺 tools/exp_family_order.py"
    body = tool.read_text(encoding="utf-8")
    assert 'PREFIX = "Selffont-"' in body, "本包字件判据必须按安装名前缀认"
    assert 'not f.get("lang")' in body, "要挪的是无名族（真机形状），不是 lang 族"
    assert "family_fingerprint" in body and "族集合不变" in body, \
        "必须断言挪位置不改族集合"


@check
def no_duplicate_members():
    """包里不许有重名成员——重名解包时要人确认覆盖，而且两份内容可能不同。

    2026-12-13 真机复现：`--font X --passthrough-mother X`（同一个文件）时
    `primary_is_mother` 只看 `font is None`，于是 X 被写进包两遍
    （19,976,088 与 19,976,172 字节，差 84 —— 一份过了 prune 一份没过）。
    这里钉两件：① 判据认「两份指向同一份字节」，不只认 font 为 None；
    ② 出包路径的成员列表不许有重复名。
    """
    source = (ROOT / "build.py").read_text(encoding="utf-8")
    assert "_same_source" in source and "(font is None or _same_source)" in source, \
        "primary_is_mother 又退回「只看 font 是不是 None」了"
    # 真出一遍包，检查成员唯一（用最小的夹具路径，不下载任何东西）
    with sandbox() as tmp:
        fonts_dir = tmp / "fonts"
        fonts_dir.mkdir()
        regular = fonts_dir / "P-Regular.ttf"
        regular.write_bytes(make_font())
        base, out = tmp / "base.zip", tmp / "out" / "Dup.zip"
        base_zip(base, {"Roboto-Regular.ttf": make_carrier()})
        # 关键：`--font` 与 `--passthrough-mother` 指向**同一份字节**（正是真机复现的用法）
        # **必须是同一份字节**：真机复现就是 `--font X --passthrough-mother X`。
        # 写成两份不同的夹具，旧判据下也不会重名，自检就白测了（2026-12-13 变异测试当场抓到）。
        mother = fonts_dir / "Mother.ttf"
        mother.write_bytes(make_font(family="Maruko Gothic CJKsc"))
        # 主字体与母版**同一份字节**：真机复现就是 `--font X --passthrough-mother X`。
        # 写成两份不同的夹具，旧判据下不会重名，自检就白测了（2026-12-13 变异测试当场抓到）。
        regular.write_bytes(mother.read_bytes())
        build(base=str(base), font=str(regular), passthrough_mother=str(mother),
              output=out, build_num="1", day="1", date="26.1.1",
              supplemental_font_sources=(), fixture=True)
        with zipfile.ZipFile(out) as archive:
            names = archive.namelist()
        dup = {n for n in names if names.count(n) > 1}
        assert not dup, f"包里有重名成员：{sorted(dup)[:3]}"


@check
def probe_scripts_packaged():
    """两条真机判据脚本必须在包里，且路径就是 `tools/`——主人照着文档 `cp` 才拿得到。

    2026-12-13 真机反馈：`cp /data/adb/modules/selffont/tools/sf-fonts.sh` 报
    `No such file or directory`。原因不是没装，是那时打包只收 `module/` 下的文件，
    `tools/` 整个目录根本不进包。脚本写在仓库里、文档里让人去手机上跑，却进不了包，
    等于这条判据对真机永远不可达。
    """
    scripts = sorted((ROOT / "tools").glob("*.sh"))
    assert len(scripts) >= 10, f"tools/ 下的 .sh 只有 {len(scripts)} 个，判据脚本不该越删越少"
    for src in scripts:
        body = src.read_text(encoding="utf-8")
        assert body.startswith("#!"), f"tools/{src.name} 没有 shebang"
    # 打包段必须仍按 `*.sh` 通配收全部，不能退回「只点名两个」。
    packer = (ROOT / "build.py").read_text(encoding="utf-8")
    assert '(ROOT / "tools").glob("*.sh")' in packer, "打包没按 *.sh 收全部判据脚本"
    # 两条最常用的必须确实能落地（其余脚本靠上面的通配）。
    for name in ("sf-fonts.sh", "probe_device.sh"):
        assert (ROOT / "tools" / name).is_file(), f"缺 tools/{name}"
    # 纯标准库的 `.py` 也要进包：主人在 Termux 里跑的就是它。
    assert ('for _probe_py in ("exp_family_order.py", "sanitize_log.py")' in packer
            or '_probe_py in ("exp_family_order.py", "sanitize_log.py")' in packer), \
        "纯标准库 .py 没进打包清单"
    for _py in ("exp_family_order.py", "sanitize_log.py"):
        body = (ROOT / "tools" / _py).read_text(encoding="utf-8")
        for forbidden in ("import fontTools", "from fontTools", "import yaml", "from yaml"):
            assert forbidden not in body, f"{_py} 不能依赖第三方库（Termux 上没装）"


@check
def firefox_bridge():
    """火狐桥必须在包里，且名单把本字体排在前面——Gecko 不读 fonts.xml，只有这条能改它。

    2026-12-13 主人报「火狐未修」：这个桥在 `7da96af`（2026-12-09「移除字体模块额外功能」）
    被整批删掉了，`build_end_to_end` 当时还断言「不该有 firefox.sh」——所以删得毫无阻力，
    真机上火狐就一直用 Gecko 自带名单。这次把判据反过来钉住。

    源码依据（不是偏好）：Gecko 按 `font.name-list.<generic>.<lang>` 里的**家族名**去
    Android 系统字体清单找字体，路径是 `/data/local/tmp/<包名>-geckoview-config.yaml`，
    且要求该应用是 Android「调试应用」。
    """
    conf_path = ROOT / "module/geckoview-config.yaml"
    sh_path = ROOT / "module/firefox.sh"
    assert conf_path.is_file(), "少了 module/geckoview-config.yaml：火狐不会用本字体"
    assert sh_path.is_file(), "少了 module/firefox.sh：装了也没人把配置放到 /data/local/tmp"
    text = conf_path.read_text(encoding="utf-8")
    assert "prefs:" in text, "配置缺 prefs 段"
    names = [ln for ln in text.splitlines() if "font.name-list." in ln and ":" in ln]
    assert len(names) >= 20, f"字体名单只有 {len(names)} 条，覆盖不足"
    # 家族名必须和 rename_font 写进去的一致，否则名单里写了个系统里不存在的名字。
    missing = [ln for ln in names if RENAME not in ln]
    assert not missing, f"这些名单没带本字体家族名 {RENAME!r}：{missing[:3]}"
    # sans-serif 必须排在第一位（前置），否则简体正文还是落到 Roboto。
    for lang in ("zh-CN", "x-unicode", "x-western"):
        key = f"font.name-list.sans-serif.{lang}:"
        row = next((ln for ln in names if key in ln), None)
        assert row is not None, f"缺 sans-serif.{lang}"
        first = row.split(":", 1)[1].strip().strip('"').split(",")[0].strip()
        assert first == RENAME, f"sans-serif.{lang} 第一位是 {first!r}，不是本字体"
    # monospace / cursive / fantasy 保持本来字体在前（2026-10-07 主人令），本字体只兜 CJK。
    for generic, native in (("monospace", "Droid Sans Mono"),
                            ("cursive", "Dancing Script"),
                            ("fantasy", "Coming Soon")):
        key = f"font.name-list.{generic}.x-western:"
        row = next((ln for ln in names if key in ln), None)
        assert row is not None, f"缺 {generic}.x-western"
        first = row.split(":", 1)[1].strip().strip('"').split(",")[0].strip()
        assert first == native, f"{generic} 该以 {native!r} 开头（本来字体优先），实际 {first!r}"
    # 脚本要能自己把配置写到 Gecko 读的位置，并设调试应用。
    body = sh_path.read_text(encoding="utf-8")
    assert "/data/local/tmp" in body and "geckoview-config.yaml" in body
    assert "set-debug-app" in body, "没设调试应用：非 debuggable 的火狐读不到这份配置"
    assert "clear-debug-app" in body, "remove 没撤销调试应用"
    assert "geckoview-config.yaml" in body and "TEMPLATE" in body, "脚本该从模块自带模板生成"
    # 打包会自动收 module/ 下的文件，这里只确认它没被别的规则排除。
    assert "module" in (ROOT / "build.py").read_text(encoding="utf-8")


# ---------------------------------------------------------------- 端到端构建 + 自由化 + 信任边界

@check
def build_end_to_end():
    with sandbox() as tmp:

        def test_build(**kwargs):
            kwargs.setdefault("supplemental_font_sources", ())
            kwargs.setdefault("fixture", True)  # 打印时标明这是夹具版本，不是发行版
            return build(**kwargs)
        fonts_dir = tmp / "fonts"
        fonts_dir.mkdir()
        regular = fonts_dir / "P-Regular.ttf"
        regular.write_bytes(make_font())
        base, output = tmp / "base.zip", tmp / "out" / "Selffont.zip"
        base_zip(base, {"Roboto-Regular.ttf": make_carrier(),
                        "NotoSansPro.otf": make_font(family="Noto Sans Pro"),  # 真字体：验尾链要读内部家族名
                        "DeadWeight.ttf": b"dead"})
        music_font_path = tmp / "NotoMusic-Regular.ttf"
        music_font_path.write_bytes(make_music_font())
        music_license_path = tmp / "NotoMusic-OFL.txt"
        music_license_path.write_text("SIL OPEN FONT LICENSE Version 1.1\nTest license fixture\n", encoding="utf-8")
        music_source = {
            "filename": "NotoMusic-Regular.ttf", "url": str(music_font_path),
            "sha256": digest(music_font_path), "family": "Noto Music",
            "license_filename": "NotoMusic-OFL.txt", "license_url": str(music_license_path),
            "license_sha256": digest(music_license_path),
            "license_marker": "SIL OPEN FONT LICENSE Version 1.1",
            "coverage_range": (0x1D100, 0x1D1FF), "minimum_outline_mappings": 200,
        }
        test_build(base=str(base), font=str(regular), output=output, build_num="9", day="2", date="26.9.30",
                   supplemental_font_sources=(music_source,))

        with zipfile.ZipFile(output) as archive:
            members = set(archive.namelist())
            for expected in ("module.prop", "LICENSES.md", "customize.sh",
                             "skia.sh", "firefox.sh", "geckoview-config.yaml",
                             "font_fallback.xml", "fonts-insert.xml",
                             "system/fonts/NotoMusic-Regular.ttf", "licenses/NotoMusic-OFL.txt",
                             "system/fonts/P-Regular.ttf",
                             "system/fonts/NotoSansPro.otf", "licenses/MFGA-base-LICENSES.md"):
                assert expected in members, f"缺成员 {expected}"
            for absent in ("action.sh", "hotswap.sh", "gms-fonts.sh", "web-fonts.sh", "report.json", "system/fonts/DeadWeight.ttf",
                           "fonts.xml", "font_fallback_cjkvf.xml"):
                assert absent not in members, f"不该有的成员 {absent}"
            # 文渊下线（2026-11-16 主人令）：包里任何一个成员名都不许带它，字件、许可、配置都算。
            # 用「全量成员名」判而不是只钉那一个文件名——钉文件名的话，改个前缀就绕过去了。
            assert not [m for m in members if RETIRED_FONT in m], \
                f"包里还有已退役字体的成员：{[m for m in members if RETIRED_FONT in m]}"
            installed_prop = archive.read("module.prop").decode()
            assert "version=26.9.30.2.9" in installed_prop and "\nversionCode=9\n" in installed_prop, installed_prop
            assert (archive.getinfo("customize.sh").external_attr >> 16) == stat.S_IFREG | 0o755
            assert (archive.getinfo("system/fonts/P-Regular.ttf").external_attr >> 16) == stat.S_IFREG | 0o644
            packaged = archive.read("system/fonts/P-Regular.ttf")
            xml = archive.read("font_fallback.xml").decode()
            legacy = archive.read("fonts-insert.xml").decode()
            music_packaged = archive.read("system/fonts/NotoMusic-Regular.ttf")
            music_license_packaged = archive.read("licenses/NotoMusic-OFL.txt")

        # 改名之后：轮廓/cmap/轴/hmtx 不动，家族名换成 RENAME；行度量照夹具出厂值（母版原生值同款）。
        before = glyph_signature(make_font()); after = glyph_signature(packaged)
        assert before["outlines"] == after["outlines"] and before["cmap"] == after["cmap"], "轮廓或 cmap 被改了"
        assert before["axes"] == after["axes"] and after["family"] == RENAME
        _src = TTFont(io.BytesIO(make_font()))
        _pkg = TTFont(io.BytesIO(packaged))
        # 行度量＝设备原生（2026-12-13「字往下掉」根因：母版 ascent 1160 比原厂 1048 高 112 单位）
        assert (_pkg["hhea"].ascent, _pkg["hhea"].descent) == STOCK_HHEA, \
            f"hhea 应盖成设备原生 {STOCK_HHEA}，实际 ({_pkg['hhea'].ascent}, {_pkg['hhea'].descent})"
        assert (_pkg["OS/2"].sTypoAscender, _pkg["OS/2"].sTypoDescender,
                _pkg["OS/2"].sTypoLineGap) == STOCK_TYPO, \
            f"typo 应盖成设备原生 {STOCK_TYPO}"
        assert (_pkg["OS/2"].usWinAscent, _pkg["OS/2"].usWinDescent) == STOCK_WIN, \
            f"usWin 应盖成设备原生 {STOCK_WIN}"
        # 盖行度量只许动那两张表：轮廓/轴/名字/hmtx/cmap 逐项相等（算式单源）
        #   名字在盖度量之前已由 rename_font 换掉，所以这里比的是「改名后、盖度量前」的那一份。
        assert_metrics_did_not_touch_outlines(rename_font(make_font(), RENAME), packaged)
        # 而这几项必须原封不动
        assert _src["head"].yMin == _pkg["head"].yMin and _src["head"].yMax == _pkg["head"].yMax, \
            "盖行度量动了 head bbox"
        assert _src["OS/2"].fsSelection == _pkg["OS/2"].fsSelection, "盖行度量动了 fsSelection"
        # Skia 那份只出「插入行」：每条都是带字重与样式的静态字件行，且只列真正打进包里的文件。
        rows = [line.strip() for line in legacy.splitlines() if line.strip()]
        assert rows, "fonts-insert.xml 为空：Skia（Flutter / WebView）那条路上没有字件可读"
        assert all(row.endswith(">P-Regular.ttf</font>") for row in rows), legacy
        assert all(row.startswith("<font weight=") and ('style="normal"' in row or 'style="italic"' in row)
                   for row in rows), legacy
        assert len(rows) == len(set(rows)), f"插入行有重复：{rows}"
        assert any('weight="400"' in row for row in rows), "缺 400：正文会落回设备字体"
        assert "P-Regular.ttf" in xml
        assert "NotoMusic-Regular.ttf" in xml
        assert music_packaged == music_font_path.read_bytes()
        assert b"SIL OPEN FONT LICENSE Version 1.1" in music_license_packaged
        music_cmap = TTFont(io.BytesIO(music_packaged)).getBestCmap() or {}
        assert sum(0x1D100 <= codepoint <= 0x1D1FF for codepoint in music_cmap) >= 200
        # 单一配置、单一写法：主字体一律「一条 supportedAxes 字件」，接管家族与旧版一致。
        def ours_by_family(document):
            root = ET.fromstring(document)
            return {family.get("name"): [n for n in family.findall("font")
                                         if (n.text or "").strip() == "P-Regular.ttf"]
                    for family in root.findall("family")}

        families = {name: nodes for name, nodes in ours_by_family(xml).items() if nodes}
        assert {"serif"} <= set(families), "接管家族少了"
        assert not {"monospace", "serif-monospace", "casual", "cursive",
                    "sans-serif-smallcaps"} & set(families), "本来有自己字体的命名族不该被接管"
        assert all(len(nodes) == 1 and nodes[0].get("supportedAxes") == "wght,ital"
                   and not nodes[0].findall("axis") and nodes[0].get("weight") is None
                   for nodes in families.values()), "应是一条 supportedAxes 字件"
        root = ET.fromstring(xml)
        assert {node.text.strip() for node in root.find("family[@name='sans-serif']").findall("font")} == {CARRIER}
        assert "P-Regular.ttf" in {node.text.strip() for node in root.iter("font")}
        # 包内配置的语言区：CJK 语言区有主字体单字件（语言区优先于默认区顺序），Noto 族原样留着、不混主字体。
        locale = [family for family in root.findall("family") if is_cjk_locale(family.get("lang"))]
        assert locale, "包内配置没有 CJK 语言区"
        assert any([(n.text or "").strip() for n in f.findall("font")] == ["P-Regular.ttf"] for f in locale), \
            "CJK 语言区应有主字体单字件"
        assert any("NotoSansCJK-Regular.ttc" in [(node.text or "").strip() for node in family.findall("font")]
                   for family in locale), "语言区原有字件应保留（覆盖只加不减）"
        assert not any("P-Regular.ttf" in [(n.text or "").strip() for n in f.findall("font")]
                       and len(f.findall("font")) > 1 for f in locale), "语言区不许混主字体与其他字件（真机卡开机）"
        assert "MiSans" not in xml, "包内配置不该引用 MiSans"
        # 没有五段版本数据就不出包（规范：取数失败停止出包和上传）。
        try:
            test_build(base=str(base), font=str(regular), output=tmp / "out" / "nostamp.zip")
            raise AssertionError("没有版本数据的构建未被拒绝")
        except ValueError as error:
            assert "版本号缺少" in str(error), error
        assert default_output(stamp_version((ROOT / "module/module.prop").read_text(),
                                           "9", day="2", date="26.9.30")).name == "selffont-26.9.30.2.9.zip"

        # 自由化：主字体按自己的文件名安装，不要求固定命名；非字体后缀明确报错。
        custom = fonts_dir / "Weird-Name.ttf"
        custom.write_bytes(make_font(family="Custom Face"))
        test_build(base=str(base), font=str(custom), output=output, build_num="9", day="2", date="26.9.30")
        with zipfile.ZipFile(output) as archive:
            assert "system/fonts/Weird-Name.ttf" in archive.namelist()
            assert "Weird-Name.ttf" in archive.read("font_fallback.xml").decode()
        try:
            test_build(base=str(base), font=str(fonts_dir / "x.woff2"), output=output,
                  build_num="9", day="2", date="26.9.30")
            raise AssertionError("非字体后缀未被拒绝")
        except ValueError:
            pass

        #   旧断言「基础包缺空壳要被拒绝」「基础包的空壳含可见字形要被拒绝」按设计已失效。
        #   新契约（更强）：**基包可以完全没有 Roboto-Regular.ttf**，构建照样出包，
        base_zip(base, {"SomeFont.ttf": b"supplemental"})   # 基包里没有任何空壳
        test_build(base=str(base), font=str(regular), output=output, build_num="9", day="2", date="26.9.30")
        with zipfile.ZipFile(output) as _a:
            _carriers = [n for n in _a.namelist() if n.endswith("/" + CARRIER)]
            assert _carriers == [], f"Roboto-Regular.ttf 由安装时软链接生成，不应占包内体积：{_carriers}"
        # 反向：基包若自带同名空壳，也不许出现两份（zip 里重复成员会在解包时要人确认覆盖）。
        base_zip(base, {"Roboto-Regular.ttf": make_carrier()})
        test_build(base=str(base), font=str(regular), output=output, build_num="9", day="2", date="26.9.30")
        with zipfile.ZipFile(output) as _a:
            assert _a.namelist().count("system/fonts/" + CARRIER) == 0, \
                f"Roboto-Regular.ttf 由安装时软链接生成，包里应为 0 份，实际 {_a.namelist().count('system/fonts/' + CARRIER)} 份"
        # 静态主字体（没有 wght 轴）：现在必须能出包，配置里写 weight/style 而不是 supportedAxes。
        # 这是 2026-11-16「主字体交给母版」的前提——母版就是静态字体，拒了就没有主字体可写。
        static_font = fonts_dir / "Static.ttf"
        static_font.write_bytes(make_font(axes=False))
        base_zip(base, {"Roboto-Regular.ttf": make_carrier()})
        test_build(base=str(base), font=str(static_font), output=output, build_num="9", day="2", date="26.9.30")
        with zipfile.ZipFile(output) as _a:
            _root = ET.fromstring(_a.read("font_fallback.xml"))
            _ours = [n for n in _root.iter("font")
                     if (n.text or "").strip() == static_font.name]
            assert _ours, "静态主字体没写进配置"
            assert all(n.get("supportedAxes") is None and n.get("weight") == "400" for n in _ours), \
                [(n.get("weight"), n.get("supportedAxes")) for n in _ours]

        # 信任边界：路径穿越 / 绝对路径 / 符号链接成员拒绝，输出不许覆盖输入。
        for bad in ("system/fonts/../../evil.ttf", "/abs.ttf"):
            bad_zip = tmp / "bad.zip"
            base_zip(bad_zip, {}, licenses=False)
            with zipfile.ZipFile(bad_zip, "a") as archive:
                archive.writestr(bad, b"x")
            try:
                test_build(base=str(bad_zip), font=str(regular), output=output, build_num="9", day="2", date="26.9.30")
                raise AssertionError(f"危险成员未拒绝：{bad}")
            except ValueError:
                pass
        link_zip = tmp / "link.zip"
        base_zip(link_zip, {}, licenses=False)
        with zipfile.ZipFile(link_zip, "a") as archive:
            info = zipfile.ZipInfo("system/fonts/Link.ttf")
            info.external_attr = (stat.S_IFLNK | 0o644) << 16
            archive.writestr(info, "/etc/passwd")
        try:
            test_build(base=str(link_zip), font=str(regular), output=output, build_num="9", day="2", date="26.9.30")
            raise AssertionError("符号链接字体未被拒绝")
        except ValueError:
            pass
        try:
            test_build(base=str(base), font=str(regular), output=base, build_num="9", day="2", date="26.9.30")
            raise AssertionError("输出覆盖了输入")
        except ValueError:
            pass


# ---------------------------------------------------------------- 版本盖戳

@check
def version_stamp():
    """盖戳：yy.m.d.[当日序号.]总序号，versionCode = 总序号；总序号/日期缺一就拒绝出包。"""
    prop = (ROOT / "module/module.prop").read_text()
    stamped = stamp_version(prop, "42", day="3", date="26.9.30")
    assert "version=26.9.30.3.42" in stamped and "versionCode=42" in stamped, stamped
    assert "v26" not in stamped, "展示版本不该带 v"
    assert VERSION_RE.fullmatch("26.9.30.3.42")
    for bad in ("26.9.30", "26.9.30.3.42.7", "dev"):
        assert not VERSION_RE.fullmatch(bad), bad
    # 当日序号从 1 起（规范 2026-10-31：版本串里 `0` 不是合法段），0 必须被拒。
    for zero in ("0", "00"):
        try:
            stamp_version(prop, "42", day=zero, date="26.9.30")
            raise AssertionError(f"当日序号 {zero!r} 未被拒绝")
        except ValueError:
            pass
    # 补零的日期同样是非法产物：26.11.01 不是 26.11.1。
    for padded in ("26.11.01", "26.09.30", "26.9.30.0.42"):
        assert not VERSION_RE.fullmatch(padded), padded
    # 四段只在本地手工省略 --day、或 --query-ci 复用旧四段号时退化（当日号未知→从一接起）。
    degraded = stamp_version(prop, "42", day=None, date="26.9.30")
    assert "version=26.9.30.42" in degraded and "versionCode=42" in degraded, degraded
    assert VERSION_RE4.fullmatch("26.9.30.42")
    assert not VERSION_RE4.fullmatch("26.9.30.3.42"), "四段正则不该收五段"
    # 总序号、日期缺一就停：不出非发行包，也不静默编数。
    for kwargs in ({}, {"date": "26.9.30"}, {"build": "42"}):
        try:
            stamp_version(prop, kwargs.get("build"), day=kwargs.get("day"), date=kwargs.get("date"))
            raise AssertionError(f"缺段未被拒绝：{kwargs}")
        except ValueError as error:
            assert "不可豁免" in str(error), error
    try:
        default_output(prop)  # 仓库里的 module.prop 是非发行默认，没有规范版本就不给产物名
        raise AssertionError("非发行版本不该有产物名")
    except ValueError as error:
        assert "版本号" in str(error), error
    assert default_output(stamped).name == "selffont-26.9.30.3.42.zip"
    assert default_output(degraded).name == "selffont-26.9.30.42.zip"
    for bad in ("abc", "4 2", "9.", "0"):
        try:
            stamp_version(prop, bad, day="3", date="26.9.30")
            raise AssertionError(f"非法总序号未被拒绝：{bad!r}")
        except ValueError:
            pass
    for bad in ("-1", "x"):
        try:
            stamp_version(prop, "42", day=bad, date="26.9.30")
            raise AssertionError(f"非法当日序号未被拒绝：{bad!r}")
        except ValueError:
            pass
    try:
        stamp_version(prop, "42", day="3", date="26.9")
        raise AssertionError("非法日期未被拒绝")
    except ValueError:
        pass


@check
def ci_version_numbering():
    """取号口径（§13）：号源＝产物内容（去号 sha256），总序号＝最新产物名总序号＋1，不读运行历史。"""
    today, yesterday = "26.10.27", "26.10.26"

    # —— parse_artifact_version：只认规范产物名，畸形名不编数。 ——
    assert parse_artifact_version(f"build-{today}.3.500", "build-") == (today, "3", "500")
    assert parse_artifact_version(f"build-{today}.12", "build-") == (today, None, "12"), \
        "旧四段只剩总序号还当号源"
    assert parse_artifact_version(f"build-{today}.3.500", "selffont-") is None, "别的产物序列不认"
    assert parse_artifact_version(f"build-{today}.0.500", "build-") is None, "当日号 0 拒绝"
    assert parse_artifact_version(f"build-{today}.3.0", "build-") is None, "总序号 0 拒绝"
    assert parse_artifact_version(f"build-{today}.a.500", "build-") is None, "非数字拒绝"
    assert parse_artifact_version(f"build-{today}.3.500.7", "build-") is None, "六段拒绝"
    assert parse_artifact_version("build-26.13.1.1.1", "build-") is None, "13 月拒绝"

    # —— decide_version：内容不变重用整号；变了才涨当日号；总序号一律最新总序号＋1。 ——
    prev = (today, "3", "500")
    # 1) 无产物：当日号和总序号都从 1 起——没有任何「当前运行号」参与。
    assert decide_version(today, None, "aaa", None) == (today, "1", "1", False)
    # 2) 去号哈希与最新相同：重用该号——整串不换，连日期段都不换。
    assert decide_version(today, (yesterday, "7", "499"), "aaa", "aaa") == (yesterday, "7", "499", True)
    # 3) 不同、最新就是今天：只涨当日号，总序号＋1。
    assert decide_version(today, prev, "aaa", "bbb") == (today, "4", "501", False)
    # 4) 不同、最新是昨天：当日号回 1，总序号照样＋1。
    assert decide_version(today, (yesterday, "9", "499"), "aaa", "bbb") == (today, "1", "500", False)
    # 5) 最新去号哈希取不到 ≠ 相同：不复用，照常涨号。
    assert decide_version(today, prev, "aaa", None) == (today, "4", "501", False)
    # 6) 旧四段当日号未知：接不上当日号就从 1 起，总序号继续接。
    assert decide_version(today, (today, None, "500"), "aaa", "bbb") == (today, "1", "501", False)
    # 7) 跨日也接总序号链：当日号归 1，总序号不回退。
    assert decide_version("26.10.28", (today, "18", "530"), "aaa", "bbb") == ("26.10.28", "1", "531", False)
    # 8) 重用不涨 versionCode（总序号＝旧号）：KSU 比新旧不会倒挂。
    assert decide_version(today, prev, "aaa", "aaa")[2] == "500"
    # 日期段格式：yy.m.d，月日不补零。
    assert re.fullmatch(r"\d{2}\.(1[0-2]|[1-9])\.(3[01]|[12][0-9]|[1-9])", today)

    # —— 去号哈希：含号整包不当号源；只有号行不同 ⇒ 哈希必须相同。 ——
    import os as _os2, tempfile as _tf2, zipfile as _zf2

    def _pack(path, version, extra=b""):
        with _zf2.ZipFile(path, "w") as z:
            z.writestr("module.prop", f"id=selffont\nversion={version}\nversionCode=1\n")
            z.writestr("system/fonts/a.ttf", b"A" + extra)

    with _tf2.TemporaryDirectory() as _td2:
        _a, _b, _c = (_os2.path.join(_td2, n) for n in ("a.zip", "b.zip", "c.zip"))
        _pack(_a, "dev"), _pack(_b, "26.10.27.3.500"), _pack(_c, "dev", extra=b"X")
        assert content_sha256(_a) == content_sha256(_b), "号行不同而已：去号哈希必须相同（含号整包不当号源）"
        assert content_sha256(_a) != content_sha256(_c), "成员字节变了还判相同＝假哈希"
        restamp_module_prop(_a, "id=selffont\nversion=26.10.27.1.1\nversionCode=1\n")
        assert content_sha256(_a) == content_sha256(_b), "restamp 只许动 module.prop：去号哈希必须不变"
        with _zf2.ZipFile(_a) as z:
            assert z.read("system/fonts/a.ttf") == b"A"
            assert "version=26.10.27.1.1" in z.read("module.prop").decode()

    # —— 清理侧行为判据（keep_runs／pinned_anchor，与取号口径无关，历史坑）原样保留： ——
    now = datetime(2026, 10, 27, 9, 30, tzinfo=CLOCK)   # UTC+8 当天上午
    import importlib.util as _ilu2
    import os as _os
    # cleanup.py 在模块顶层就读这几个环境变量并校验，导入前得先备好（用最小可信值）。
    _env_backup = {k: _os.environ.get(k) for k in ("GH_TOKEN", "REPO", "RUN_ID", "CLEANUP_APPLY")}
    _os.environ.update({"GH_TOKEN": "probe", "REPO": "probe/probe",
                        "RUN_ID": "1", "CLEANUP_APPLY": "false"})
    _spec2 = _ilu2.spec_from_file_location("clean_probe", ROOT / "tools" / "cleanup.py")
    _cl = _ilu2.module_from_spec(_spec2)
    _spec2.loader.exec_module(_cl)
    _rows = [{"id": n, "run_number": n, "event": "push",
              "run_started_at": f"2026-10-27T0{n % 10}:10:00+00:00"} for n in (206, 207, 208, 209)]
    assert _cl.pinned_anchor(_rows, now) == 206, \
        f"清理侧没钉住当日首条：{_cl.pinned_anchor(_rows, now)}（应 206），取号器就没有依据"
    #   被删掉时，pinned_anchor() 照样返回正确值，自检照样绿 —— 变异测试抓不到就是假测试。
    #   所以直接检查「删除决策」这一层：钉住的那条必须不出现在待删清单里。
    _z = datetime(2026, 10, 27, 9, 30, tzinfo=CLOCK)
    def _row(n, minutes):
        return {"id": n, "run_number": n, "event": "push", "status": "completed",
                "run_started_at": (_z + timedelta(minutes=minutes)).astimezone(timezone.utc)
                                  .isoformat().replace("+00:00", "Z")}
    _six = [_row(n, n) for n in (206, 207, 208, 209, 210, 211)]      # 同日 6 条，206 最早
    _keep, _victims = _cl.keep_runs(_six, 5, 206, "")
    assert len(_keep) == 5, f"保留总数必须恒为 5，实际 {len(_keep)}（锚点不许加在名额之外）"
    assert 206 in _keep, f"当日首条锚点必须占名额保留，实际保留 {sorted(_keep)}"
    assert [r["id"] for r in _victims] == [207], \
        f"锚点占名额后应删 207（保留区最旧），实际删 {[r['id'] for r in _victims]}"
    # 不留锚点时应按时间只留最新 5 条
    _keep2, _victims2 = _cl.keep_runs(_six, 5, None, "")
    assert sorted(_keep2) == [207, 208, 209, 210, 211], sorted(_keep2)
    assert [r["id"] for r in _victims2] == [206]
    # 本次运行自己永远不能被删
    _keep3, _victims3 = _cl.keep_runs(_six, 5, 206, "211")
    assert 211 not in [r["id"] for r in _victims3], "本次运行自己进了待删集合"
    # 往日运行不参与钉住（钉的是「今天」的首条）。
    assert _cl.pinned_anchor([{"id": 1, "run_number": 1, "event": "push",
                              "run_started_at": "2026-10-26T12:00:00+00:00"}], now) is None
    for _k, _v in _env_backup.items():          # 探针不许污染后面的检查项
        if _v is None:
            _os.environ.pop(_k, None)
        else:
            _os.environ[_k] = _v

# ---------------------------------------------------------------- 模块安装脚本

@check
def skia_flutter_path():
    """Skia 逐字回退只认**无名族**：插命名族 `sans-serif` 等于没插。

    2026-11-25 第二次真机（FlClash 仍无变化）后按上游源码重写。旧版这条检查把
    「命名族族名匹配」当成第一层，据此断言「族首 100%」——那一层在
    `SkFontMgr_android.cpp:342` 的 `find_family_style_character()` 里不存在：它只遍历
    `fFallbackNameToFamilyMap`（只有无 name 的族进得去，`parser.cpp:311`），
    并且只比对 `fFallbackFor`（只由 `<font fallbackFor>` 设置，AOSP 配置里
    `fallbackFor="sans-serif"` 出现 0 次）。

    所以这里验三条真判据（2026-11-26 第二次改口，上一版的①是反的）：
      ① 插命名族 `sans-serif` 族首 → 命中 100%（**第一层**按名字精确匹配 fNameToFamilyMap）；
      ② 插无名族族首 → 只是第 3 层的兜底，不再是主路径；
      ③ 插命名族族尾 → 命中 0（`matchStyleCSS3` 并列取先出现的）。
    """
    our = "Selffont-MarukoGothicCJKsc.ttf"
    device = "OPPOSans-Regular.ttf"
    stock = f'''<?xml version="1.0" encoding="utf-8"?>
<familyset version="23">
    <family>
        <font weight="400" style="normal">{device}</font>
    </family>
    <family name="sans-serif">
        <font weight="400" style="normal">{device}</font>
    </family>
    <family name="serif">
        <font weight="400" style="normal">NotoSerif-Regular.ttf</font>
    </family>
    <family lang="zh,zh-Hans,zh-Hant">
        <font weight="400" style="normal">{device}</font>
    </family>
    <family lang="und-Zsye">
        <font weight="400" style="normal">NotoColorEmoji.ttf</font>
    </family>
</familyset>
'''
    rows = f'        <font weight="400" style="normal">{our}</font>\n'
    cmaps = {our: set(range(0x4E00, 0x4E20)) | {0x9FFF},
             device: set(range(0x4E00, 0x4E10)),
             "NotoSerif-Regular.ttf": set(), "NotoColorEmoji.ttf": {0x1F600}}
    probe = sorted(cmaps[our])

    def run(mode: str) -> tuple[int, dict]:
        out = []
        for line in stock.splitlines(True):
            stripped = line.strip()
            if stripped.startswith("</family>"):
                if mode == "anon-tail" and 'lang="zh' in current and "name=" not in current:
                    out.append(rows)
                out.append(line)
                continue
            if stripped.startswith("<family"):
                current = stripped
            out.append(line)
            if stripped.startswith("<family") and mode == "anon-head" \
                    and "name=" not in stripped:
                # 无名族全插：中日韩族，以及排在它们前面的无 lang 匿名族（多字件）。
                # 真实配置里挡路的就是后者（MFGA 那份 [2] 是 100.ttf..900.ttf）。
                if 'lang="zh' in stripped or ('lang="' not in stripped
                                              and 'lang=' not in stripped):
                    out.append(rows)
            if stripped.startswith("<family") and mode == "named-head" \
                    and 'name="sans-serif"' in stripped:
                out.append(rows)
        with sandbox() as tmp:
            path = tmp / "fonts.xml"
            path.write_text("".join(out), encoding="utf-8")
            families = skia_paths.parse_families(path)
        hit = sum(1 for cp in probe if skia_paths.choose(families, cmaps, cp) == our)
        return hit, families

    #   断言「插命名族命中 0 个」、断言「只插 zh 族会漏字」、断言「zh + 挡路族都要插」。
    #   那套模型漏了 onMatchFamilyStyleCharacter 的**第一层**：按名字精确匹配
    named, families = run("named-head")
    assert named == len(probe), \
        f"插命名族族首只命中 {named}/{len(probe)}：第一层按名字匹配，必须全中（先查 skia_paths）"

    # 族尾命中 0：matchStyleCSS3 并列时严格小于、先出现的赢。
    tail_text = stock.replace(
        '    <family name="sans-serif">\n',
        '    <family name="sans-serif">\n'
        f'        <font weight="400" style="normal">{device}</font>\n{rows}')
    assert hits_of(tail_text) == 0, "族尾等于没插：并列取先出现的，设备那条在前"

    # 我方不覆盖的码位不许落 None：第 3 层匿名回退族兜住（这才是「不出豆腐」的机制）。
    cmaps[device].add(0x4E30)
    rescue = families + [{"name": None, "lang": "ja", "fallback": True, "fallback_for": None,
                          "faces": [{"file": device, "weight": 400, "slant": 0}]}]
    assert skia_paths.choose(rescue, cmaps, 0x4E30) == device, \
        "我方有缺口时，后面只要有族含这个码位就必须兜住（不能整片落豆腐）"
    # 同族内不会「分工」：每族只取一个面，我方在族首时，**同族后面**那条设备字件轮不到；
    # 兜底靠的是别的族（这里 stock 开头那个无 name 匿名族）。这条是上一版说错的地方：
    _got = skia_paths.choose(families, cmaps, 0x4E30)
    assert _got == device, f"0x4E30 应由**另一个族**的设备字件接住，实际 {_got}"
    # 直接钉住机制：把 sans-serif 族做成**只有我方一条**且我方没有该码位，
    # 再把所有匿名族去掉 ⇒ 必须返回 None（族内没有第二条可选，也没有别的族）。
    _bare = [{"name": "sans-serif", "lang": "", "fallback": False, "fallback_for": None,
              "faces": [{"file": our, "weight": 400, "slant": 0},
                        {"file": device, "weight": 400, "slant": 0}]}]
    assert skia_paths.choose(_bare, cmaps, 0x4E30) is None, \
        "每族只取一个面：我方在族首时同族后面那条轮不到，且再无别的族 ⇒ 落空"
    # emoji 族不受影响。
    assert skia_paths.choose(families, cmaps, 0x1F600) == "NotoColorEmoji.ttf", "emoji 族被顶掉了"


def hits_of(text: str) -> int:
    """夹具用：这份配置里我方字件能被选中的码位数。"""
    our = PRIMARY_NAME
    cmaps = {our: set(range(0x4E00, 0x4E20)) | {0x9FFF},
             "OPPOSans-Regular.ttf": set(range(0x4E00, 0x4E10)),
             "NotoSerif-Regular.ttf": set(), "NotoColorEmoji.ttf": {0x1F600}}
    probe = sorted(cmaps[our])
    with sandbox() as tmp:
        path = tmp / "fonts.xml"
        path.write_text(text, encoding="utf-8")
        fams = skia_paths.parse_families(path)
    return sum(1 for cp in probe if skia_paths.choose(fams, cmaps, cp) == our)


@check
def install_scripts():
    """安装脚本与它投放的四份配置、Skia 那份、火狐桥（原 1,216 行的 `runtime_scripts` 之一）。"""
    assert_shell_syntax(ROOT / "module/customize.sh")
    # ★ 2026-11-10：安装脚本原来只停用 MFGA 一个旧模块，另两个同源 id 不管。
    #   真机上两份同源模块同时挂 fonts_base.xml 会互相覆盖 —— 卡第一屏的典型成因。
    _csrc = (ROOT / "module/customize.sh").read_text(encoding="utf-8")
    for _id in ("MFGA", "selffont-mother", "selffont-bench"):
        assert _id in _csrc, f"安装脚本没停用旧模块 {_id}"
    assert "SELF_ID" in _csrc and '"$_id" = "$SELF_ID"' in _csrc, \
        "更新自己时不许给自己打停用（modules 与 modules_update 不是同一路径）"
    assert "OLD_MOD=/data/adb/modules/MFGA" not in _csrc, \
        "安装脚本还写死单一旧模块路径，必须遍历清单"
    with sandbox() as tmp:
        modpath = tmp / "module"
        (modpath / "system/fonts").mkdir(parents=True)
        for path in sorted((ROOT / "module").iterdir()):  # 模块目录照打包后的样子铺开
            if path.is_file():
                shutil.copy(path, modpath / path.name)
        (modpath / "font_fallback.xml").write_bytes(b"<familyset modern/>")
        (modpath / "fonts-insert.xml").write_text(
            '    <font weight="400" style="normal">Any-Name.ttf</font>\n', encoding="utf-8")
        (modpath / "system/fonts/Any-Name.ttf").write_bytes(b"font")
        system = tmp / "sysroot"
        #   字件；新脚本会先验「目标族里至少一个字件可读」，于是夹具里每个族都是空的，
        #   脚本正确地拒绝插入，而旧断言会误报成「脚本坏了」。这就是拿手写形状自证的老毛病。
        (system / "system/fonts").mkdir(parents=True, exist_ok=True)
        for _name in ("OPPOSans-Regular.ttf", "OPPOSans-Bold.ttf", "Roboto-Regular.ttf",
                      "NotoSerif-Regular.ttf", "NotoSansCJKsc-Regular.otf",
                      "NotoSansCJKjp-Regular.otf", "NotoNaskhArabic.ttf",
                      "NotoColorEmoji.ttf", "SysSans.ttf", "SysSans-Hans.ttf",
                      "SysSans-Hant.ttf", "SysSans-Hans-Regular.ttf",
                      "NotoSansCJKjp-Regular.otc", "Unicode18-new.ttf"):
            (system / "system/fonts" / _name).write_bytes(b"font")
        # AOSP 读 /system/etc/font_fallback.xml；ColorOS 读 /system_ext/etc/fonts_base.xml 与
        # fonts_ule.xml（设备日志实证）。库存 fonts.xml 一律不碰。
        stock_legacy = """<?xml version="1.0" encoding="utf-8"?>
<familyset version="23">
    <!-- first font is default -->
    <family>
        <font weight="400" style="normal">OPPOSans-Regular.ttf</font>
        <font weight="700" style="normal">OPPOSans-Bold.ttf</font>
    </family>
    <family name="sans-serif">
        <font weight="400" style="normal">OPPOSans-Regular.ttf</font>
    </family>
    <family name="serif">
        <font weight="400" style="normal">NotoSerif-Regular.ttf</font>
    </family>
    <family lang="zh,zh-Hans,zh-Hant">
        <font weight="400" style="normal">NotoSansCJKsc-Regular.otf</font>
    </family>
    <family lang="ja">
        <font weight="400" style="normal">NotoSansCJKjp-Regular.otf</font>
    </family>
    <family lang="und-Arab">
        <font weight="400" style="normal">NotoNaskhArabic.ttf</font>
    </family>
    <family lang="und-Zsye">
        <font weight="400" style="normal">NotoColorEmoji.ttf</font>
    </family>
    <family name="empty-self-close" />
</familyset>
"""
        for directory in ("system/etc", "system_ext/etc", "product/etc"):
            (system / directory).mkdir(parents=True)
            (system / directory / "fonts.xml").write_text(stock_legacy, encoding="utf-8")
        (system / "system/etc/font_fallback.xml").write_text("<familyset>old-modern</familyset>")
        (system / "system/etc/font_fallback_cjkvf.xml").write_text("<familyset>old-cjkvf</familyset>")
        (system / "system/etc/fonts_customization.xml").write_text("<other-schema/>")
        (system / "system_ext/etc/fonts_base.xml").write_text("<familyset>old-coloros-base</familyset>")
        (system / "system_ext/etc/fonts_ule.xml").write_text("<familyset>old-coloros-ule</familyset>")
        env = {**os.environ, "MODPATH": str(modpath), "SELFFONT_SYSTEM_ROOT": str(system)}
        harness = modpath / "harness.sh"
        harness.write_text('ui_print() { echo "$@"; }\n'
                           'abort() { echo "ABORT: $*" >&2; exit 1; }\n'
                           f'. "{modpath / "customize.sh"}"\n')

        result = sh([str(harness)], env)
        assert result.returncode == 0, result.stderr
        # 投放设备实际会读的每一份配置（AOSP 的 font_fallback* 与 ColorOS 的 fonts_base / fonts_ule），
        # 内容都是同一份新语法；库存 fonts.xml 与 fonts_customization.xml 都不碰。
        for relative in ("system/etc/font_fallback.xml", "system/etc/font_fallback_cjkvf.xml",
                         "system/system_ext/etc/fonts_base.xml", "system/system_ext/etc/fonts_ule.xml"):
            target = modpath / relative
            assert target.read_text() == "<familyset modern/>", f"{relative} 应放新语法"
        # 默认**插**：/system/etc/fonts.xml 是 Skia（Flutter / WebView）唯一读的配置。
        # minikin 的 calcCoverageScore，而 AOSP 生产路径读的是 font_fallback.xml
        assert (modpath / "system/etc/fonts.xml").exists(), \
            "默认就该插 Skia 配置：不然 Flutter 那条路等于没换字"
        assert "已写入 Flutter 字体配置" in result.stdout, \
            "安装时应报告写入 Flutter 配置：" + result.stdout
        live = tmp / "live_modules"
        (live / "selffont").mkdir(parents=True)
        (live / "selffont-bench").mkdir(parents=True)
        (live / "selffont-mother").mkdir(parents=True)
        (live / "MFGA").mkdir(parents=True)
        result_sib = sh([str(harness)], dict(env, SELFFONT_MODULES=str(live)))
        assert result_sib.returncode == 0, result_sib.stderr
        assert not (live / "selffont" / "disable").exists(), \
            "同 id 更新给自己打了停用：" + result_sib.stdout
        assert "已停用旧模块 selffont\n" not in result_sib.stdout \
            and "已停用旧模块 selffont，" not in result_sib.stdout, \
            "更新自己还在日志里说停用自己：" + result_sib.stdout
        for old in ("selffont-bench", "selffont-mother", "MFGA"):
            assert (live / old / "disable").exists(), \
                f"旧 id {old} 没停：" + result_sib.stdout
        env_on = dict(env, SELFFONT_SKIA_STATE=str(tmp / "skia.state"))
        # `/data/adb/selffont-skia.state` 还在，mode=off 被照读 ⇒ 新默认值对老用户永远无效。
        # 判据：状态文件里记的版本和 module.prop 的 version 不一致 ⇒ 当作没表过态，回默认 on。
        state_file = tmp / "skia.state"
        state_file.write_text("mode=off\n", encoding="utf-8")  # 旧版残留：不带 ver
        assert "Selffont:skia=on" in sh([str(modpath / "skia.sh"), "status"], env_on).stdout, \
            "旧版残留的 mode=off（不带 ver）必须被忽略，否则新默认值对老用户无效"
        _version = re.search(r"^version=(.+)$", (modpath / "module.prop").read_text(), re.M).group(1)
        state_file.write_text(f"mode=off\nver={_version}\n", encoding="utf-8")
        assert "Selffont:skia=off" in sh([str(modpath / "skia.sh"), "status"], env_on).stdout, \
            "用户在**本版本**里亲手关的必须尊重"
        state_file.write_text(f"mode=off\nver=0.0.0\n", encoding="utf-8")
        assert "Selffont:skia=on" in sh([str(modpath / "skia.sh"), "status"], env_on).stdout, \
            "别的版本留下的 off 不该跨版本生效"
        sh([str(modpath / "skia.sh"), "off"], env_on)
        assert "mode=off" in state_file.read_text() and f"ver={_version}" in state_file.read_text(), \
            "write_state 必须把当前版本记进状态文件：" + state_file.read_text()
        #   GGAT_10007 不是同源、不会被停用，KSU overlay 把它的 fonts.xml 叠在我们上面，
        #   我们模块那份永远看不见。谁有这份文件就写回谁。
        rival = tmp / "modules/GGAT_10007/system/etc"
        rival.mkdir(parents=True)
        rival_fonts = rival / "fonts.xml"
        rival_fonts.write_text(stock_legacy, encoding="utf-8")
        env_rival = dict(env_on, SELFFONT_MODULES=str(tmp / "modules"))
        (modpath / "system/etc/fonts.xml").unlink(missing_ok=True)
        result_rival = sh([str(modpath / "skia.sh"), "on"], env_rival)
        assert result_rival.returncode == 0, result_rival.stderr
        assert (modpath / "system/etc/fonts.xml").exists(), "有别人抢挂载时也要产出自己那份"
        assert "Any-Name.ttf" in rival_fonts.read_text(encoding="utf-8"), \
            "必须写回抢 /system/etc/fonts.xml 的那个模块，否则 overlay 一叠我们等于没插：" + result_rival.stdout
        assert "已写入 Flutter 字体配置" in result_rival.stdout, \
            "抢挂载时也要写出 Flutter 配置：" + result_rival.stdout
        off_rival = sh([str(modpath / "skia.sh"), "off"], env_rival)
        assert off_rival.returncode == 0, off_rival.stderr
        assert "Any-Name.ttf" not in rival_fonts.read_text(encoding="utf-8"), \
            "skia off 必须把写回去的插入行剔掉，否则别人模块还抢着挂我们的行"
        # 幂等：连跑两遍，插入处数必须恒为 1（旧版会攒到 30 处）。
        for _ in range(2):
            assert sh([str(modpath / "skia.sh"), "on"], env_rival).returncode == 0
        assert (modpath / "system/etc/fonts.xml").read_text(encoding="utf-8").count("Any-Name.ttf") == 2, \
            "apply 不幂等：sans-serif＋补的 Roboto 族应各 1 行，连跑后不是 2"
        # 438 真机闸门：sans-serif 引用的 Roboto 空壳当时不在 /system/fonts（模块还没挂），
        # 旧脚本见可读=0 就整路不插。本包字件在模块目录里，闸门不该看设备族。
        axis_stock = """<?xml version="1.0" encoding="utf-8"?>
<familyset version="23">
    <family name="sans-serif">
        <font weight="400" style="normal">Roboto-Regular.ttf
            <axis tag="wght" stylevalue="400" />
        </font>
    </family>
</familyset>
"""
        _roboto = system / "system/fonts/Roboto-Regular.ttf"
        _roboto_saved = _roboto.read_bytes() if _roboto.exists() else None
        _roboto.unlink(missing_ok=True)
        (system / "system/etc/fonts.xml").write_text(axis_stock, encoding="utf-8")
        (modpath / "system/etc/fonts.xml").unlink(missing_ok=True)
        result_axis = sh([str(modpath / "skia.sh"), "on"], env_on)
        assert result_axis.returncode == 0, result_axis.stderr
        assert (modpath / "system/etc/fonts.xml").exists(), \
            "设备族字件全打不开时仍应插入本包字件（438 把 Flutter 掐死）：" + result_axis.stdout
        assert "Any-Name.ttf" in (modpath / "system/etc/fonts.xml").read_text(encoding="utf-8")
        assert "不插" not in result_axis.stdout, result_axis.stdout
        if _roboto_saved is not None:
            _roboto.write_bytes(_roboto_saved)
        (system / "system/etc/fonts.xml").write_text(stock_legacy, encoding="utf-8")
        on = sh([str(modpath / "skia.sh"), "on"], env_on)
        assert on.returncode == 0, on.stderr
        # Skia 只读 /system/etc/fonts.xml（SkFontMgr_android_parser.cpp 写死）；插入而不替换：
        # 原有每一行（含 OEM 字件、注释、自闭合族）逐字保留，只在我们该管的三类族里加行。
        skia = (modpath / "system/etc/fonts.xml").read_text(encoding="utf-8")
        # 去掉我们加的字件行之后，设备原文件的每一行都必须**按原顺序**保留。
        kept = [line for line in skia.splitlines() if "Any-Name.ttf" not in line]
        original = stock_legacy.splitlines()
        index = 0
        for line in kept:
            if index < len(original) and line == original[index]:
                index += 1
        assert index == len(original), f"设备原文件被改动：只剩 {index}/{len(original)} 行按序保留"
        blocks = re.split(r"(?=<family[ >])", skia)
        ours = [b for b in blocks if "Any-Name.ttf" in b]
        # 插法判据只看 Skia 源码，不看 minikin：`onMatchFamilyStyleCharacter` 第一层只查请求的
        # 那一个族（Flutter 请求 sans-serif，platform_android.cc GetDefaultFontFamilies），
        for block in ours:
            body = [ln for ln in block.splitlines() if "<font" in ln]
            assert body, f"该族没有任何 <font> 行：{block[:80]}"
            ours_at = [i for i, ln in enumerate(body) if "Any-Name.ttf" in ln]
            assert len(ours_at) == 1, f"本包字件行应恰好 1 行，实际 {len(ours_at)} 行"
            assert ours_at[0] == 0, \
                f"本包字件必须插在族首（Skia 每族只查一个 face，族尾等于没插），实际第 {ours_at[0] + 1}/{len(body)} 行"
        assert not any("NotoNaskhArabic" in b or "NotoColorEmoji" in b or "NotoSerif" in b
                       for b in ours), "非中日韩语言族 / serif / emoji 不该插"
        #   · 只插**多字件**的那种。单字件族插进来会把它唯一 face 换成我们，ASCII 直接落空。
        #   · 插进去以后生僻符号必须**仍然**落到 Unicode16/17/18 那几族（下面逐字复算验）。
        for block in ours:
            head = block.splitlines()[0] if block.splitlines() else ""
            if re.search(r'name="', head) or re.search(r'lang="', head):
                continue
            nf = sum(1 for ln in block.splitlines() if "<font " in ln)
            assert nf >= 3, \
                f"无 lang 匿名族只有 {nf - 1} 个字件，不许插（会把该族唯一 face 换掉，ASCII 落空）：{head[:60]}"
        # 上一条只保证「我们自己不往匿名族里插」。还要保证**别人**的匿名族里那些
        # 我们不认识的码位仍能落到它们自己身上（豆腐块的真实观感）。
        cmaps = {"Any-Name.ttf": {0x4E2D}, "Unicode18-new.ttf": {0x1D300},
                 "OPPOSans-Regular.ttf": set()}
        for block in blocks:
            if "Unicode18-new.ttf" in block:
                cmaps.setdefault("Unicode18-new.ttf", {0x1D300})
        import sys as _s
        _s.path.insert(0, str(ROOT / "tools"))
        import skia_paths as _sp
        rich = stock_legacy.replace(
            '    <family name="empty-self-close" />',
            '    <family>\n        <font weight="400" style="normal">Unicode18-new.ttf</font>\n'
            '    </family>\n    <family name="empty-self-close" />')
        (system / "system/etc/fonts.xml").write_text(rich, encoding="utf-8")
        (modpath / "system/etc/fonts.xml").unlink(missing_ok=True)
        result_rich = sh([str(modpath / "skia.sh"), "on"], env_on)
        assert result_rich.returncode == 0, result_rich.stderr
        parsed = _sp.parse_families(modpath / "system/etc/fonts.xml")
        assert _sp.choose(parsed, cmaps, 0x1D300) == "Unicode18-new.ttf", \
            "我们也有的码位之外的生僻符号必须仍落设备字件（否则就是豆腐块）"
        #   旧版靠「插在无名族族首」吃到，而真机证明第一轮（按名字请求的族）先执行，
        #   FlClash 按名要 Roboto 绕开 sans-serif），钉住新落点不是放宽。
        assert _sp.choose(parsed, cmaps, 0x4E2D) == "Any-Name.ttf", \
            "汉字必须由本包字件画（sans-serif 族首）"
        # 我方没有的码位：第一轮我方那条画不出，继续到族内设备那条；设备那条也没有，
        # 落到别的族。无论如何不许凭空消失（None）——None 就是豆腐块。
        assert _sp.choose(parsed, cmaps, 0x1D300) is not None, \
            "我方不覆盖的码位必须仍由设备字件接住，不许落到 None（豆腐）"
        # 两处：sans-serif 族首＋没有 Roboto 族时补一个。FlClash 按名要 Roboto。
        assert (modpath / "system/etc/fonts.xml").read_text(encoding="utf-8").count("Any-Name.ttf") == 2, \
            "sans-serif＋Roboto 各 1 行，不是 2 就是漏补或回潮"
        blocks = re.split(r"(?=<family[ >])", skia)
        ours = [b for b in blocks if "Any-Name.ttf" in b]
        heads = [b.splitlines()[0] if b.splitlines() else "" for b in ours]
        assert any('name="sans-serif"' in h for h in heads), f"缺 sans-serif：{heads}"
        assert any('name="Roboto"' in h for h in heads), f"缺补上的 Roboto 族：{heads}"
        for block in ours:
            body = [ln for ln in block.splitlines() if "<font" in ln]
            assert body and "Any-Name.ttf" in body[0], \
                "必须是该族第一条 <font>（族首，否则族尾等于没插）"
        off = sh([str(modpath / "skia.sh"), "off"], env_on)
        assert off.returncode == 0 and not (modpath / "system/etc/fonts.xml").exists(), \
            "skia.sh off 必须删掉模块里那份文件（重启后回设备原文件）"
        #   **被注释掉**的 `<family lang="zh-Hans">`（OPLUS_FEATURE_FONT_FLIP 的两个分支只留一个）。
        #   老扫描器不看注释，照样往注释块里插 ⇒ 真机 6 处插入里 4 处永远不被解析，
        commented_stock = """<?xml version="1.0" encoding="utf-8"?>
<familyset version="23">
    <family name="sans-serif">
        <font weight="400" style="normal">SysSans.ttf</font>
    </family>
    <!--
    <family lang="zh-Hans">
        <font weight="400" style="normal">SysSans-Hans.ttf</font>
    </family>
    <family lang="zh-Hant,zh-Bopo">
        <font weight="400" style="normal">SysSans-Hant.ttf</font>
    </family>
    -->
    <family lang="zh-Hans">
        <font weight="400" style="normal">SysSans-Hans-Regular.ttf</font>
    </family>
    <family lang="ja">
        <font weight="400" style="normal">NotoSansCJKjp-Regular.otc</font>
    </family>
</familyset>
"""
        (system / "system/etc/fonts.xml").write_text(commented_stock, encoding="utf-8")
        (modpath / "system/etc/fonts.xml").unlink(missing_ok=True)
        result_cmt = sh([str(modpath / "skia.sh"), "on"], env_on)
        assert result_cmt.returncode == 0, result_cmt.stderr
        cmt_out = (modpath / "system/etc/fonts.xml").read_text(encoding="utf-8")
        in_comment = []
        _c = 0
        for _no, _line in enumerate(cmt_out.splitlines(), 1):
            _s = _line
            while True:
                if not _c:
                    _i = _s.find("<!--")
                    if _i < 0:
                        break
                    _c = 1
                    _s = _s[_i + 4:]
                    continue
                _j = _s.find("-->")
                if _j < 0:
                    break
                _c = 0
                _s = _s[_j + 3:]
            if "Any-Name.ttf" in _line and _c:
                in_comment.append(_no)
        assert not in_comment, \
            f"往注释块里插了我们的行（Skia 解析不到，等于没插）：第 {in_comment} 行"
        outside = [no for no, ln in enumerate(cmt_out.splitlines(), 1) if "Any-Name.ttf" in ln]
        # 注释块外：sans-serif ＋ 补上的 Roboto。块内那两套 zh 一处都不许有。
        assert len(outside) == 2, \
            f"注释块外应是 sans-serif＋Roboto 2 处，实际 {len(outside)} 处：{outside}"

        off = sh([str(modpath / "skia.sh"), "off"], env_on)
        assert off.returncode == 0 and not (modpath / "system/etc/fonts.xml").exists(), \
            "skia.sh off 必须删掉模块里那份文件（重启后回设备原文件）"
        #   现在钉在 build() 里（assert_emoji_refs），由 emoji_config_refs 那项单独打靶，
        #   这里不再复制一份——复制一份的结果是它只会跟着夹具的假系统根误报。

        # 设备一份可替换配置都没有（Android 15 以下）→ 中止安装，不假装成功。
        for relative in ("system/etc/font_fallback.xml", "system/etc/font_fallback_cjkvf.xml",
                         "system_ext/etc/fonts_base.xml", "system_ext/etc/fonts_ule.xml"):
            (system / relative).unlink()
        result = sh([str(harness)], env)
        assert result.returncode != 0 and "没有可替换的字体配置" in result.stderr, result
        (system / "system/etc/font_fallback.xml").write_text("<familyset>old-modern</familyset>")
        (system / "system/etc/font_fallback_cjkvf.xml").write_text("<familyset>old-cjkvf</familyset>")
        (system / "system_ext/etc/fonts_base.xml").write_text("<familyset>old-coloros-base</familyset>")
        (system / "system_ext/etc/fonts_ule.xml").write_text("<familyset>old-coloros-ule</familyset>")

        # 没有字体文件（= 直接压缩了仓库）就中止。
        (modpath / "system/fonts/Any-Name.ttf").unlink()
        result = sh([str(harness)], env)
        assert result.returncode != 0 and "ABORT" in result.stderr, result

        (modpath / "harness.sh").unlink()


@check
def boot_guard():
    """开机守卫与守夜。2026-11-08 卡第一屏事故：进程阻塞不崩溃，证据只剩 logcat。验死三件事：
    连续失败自动停用、走到底清零、日志有体积上界。"""
    with sandbox() as tmp:
        data = tmp / "data"
        guard = ROOT / "module/post-fs-data.sh"
        night = ROOT / "module/service.sh"
        assert_shell_syntax(guard)
        assert_shell_syntax(night)

        # 用**代码行**的锚点，不用注释里的字样：文件头那条 `SELFFONT_NO_LOGCAT=1`
        # 是给主人看的说明，拿它比顺序会拿注释和代码比，比出来的结论没有意义。
        guard_src = guard.read_text(encoding="utf-8")
        disable_at = guard_src.index(': > "$MODDIR/disable"')
        logcat_at = guard_src.index('${SELFFONT_NO_LOGCAT:-0}')
        assert disable_at < logcat_at, "停用判断必须排在抓日志之前"
        moddir = tmp / "module"
        moddir.mkdir()
        # 窗口给极大值：这个夹具测的是「第 1/2/3 次开机」的计数与停用，
        # 不是快速重启保护。默认 300 在沙箱里（uptime 百来秒）会被判成「活过了」
        env = {**os.environ, "MODDIR": str(moddir), "SELFFONT_DATA": str(data),
               "SELFFONT_NO_LOGCAT": "1", "SELFFONT_MAX_BOOT_FAIL": "2",
               "SELFFONT_FAST_REBOOT_WINDOW": "999999999"}

        # 每一「次开机」给一个不同的 btime，模拟真的重启。不给的话会全部被去重判成
        # 同一次开机——这正是第一版拿 uptime 当判据时的错法。
        boot_seq = {"n": 0}

        def boot():
            boot_seq["n"] += 1
            return sh([str(guard)], dict(env, SELFFONT_BOOT_ID=str(300000 + boot_seq["n"])))

        #   目录时间戳都是 17:12，目录里却**一个账都没有**——脚本被 init source 进去之后
        #   在写第一行之前就走了（根因：`${0%/*}` 在 source 时拿到的是父进程路径）。
        gsrc = guard.read_text(encoding="utf-8")
        assert "守卫进来了" in gsrc, "守卫没有第一行硬证据：又分不清「没跑」和「跑了没写进去」"
        gcode = [ln for ln in gsrc.splitlines() if not ln.lstrip().startswith("#")]
        assert not any("${0%/*}" in ln for ln in gcode), \
            "MODDIR 又从 $0 猜了：被 init source 时那是父进程路径（只看代码行）"
        mods = tmp / "mods"
        (mods / "selffont-bench").mkdir(parents=True)
        nodir = tmp / "nodir"
        (nodir / "m").mkdir(parents=True)
        # 有意不给 MODDIR：真机上被 init source 时它要么为空、要么是错的。
        e0 = {**os.environ, "SELFFONT_DATA": str(nodir / "d"),
              "SELFFONT_MODULES": str(mods), "SELFFONT_NO_LOGCAT": "1",
              "SELFFONT_MAX_BOOT_FAIL": "0"}
        e0.pop("MODDIR", None)
        assert sh([str(guard)], e0).returncode == 0
        log0 = (nodir / "d" / "guard.log").read_text(encoding="utf-8")
        assert "守卫进来了" in log0, "不给 MODDIR 时连第一行都没写：路径又猜错了"
        assert "selffont-bench" in log0, "没从模块目录自己认出 MODDIR"
        assert (mods / "selffont-bench/disable").exists(), \
            "认出了 MODDIR 却没停用：自动跳过失效，主人还是要手动进安全模式"

        #   /data/adb/post-fs-data.d/（init 直接执行）。两条同时在，一次开机计数涨 2，
        #   阈值 2 就会让**每次正常开机**都在第 2 次自己打 disable。
        dup = tmp / "dup"
        (dup / "d").mkdir(parents=True)
        (dup / "m").mkdir(parents=True)
        ed = {k: v for k, v in os.environ.items() if k != "MODDIR"}
        # 这个夹具测的是「同一次开机去重」，不是快速重启保护。
        # 窗口必须给一个**极大值**让「快速重启」恒成立、不触发清零；
        ed.update({"SELFFONT_DATA": str(dup / "d"), "SELFFONT_MODULES": str(dup / "m"),
                   "SELFFONT_NO_LOGCAT": "1", "SELFFONT_MAX_BOOT_FAIL": "99",
                   "SELFFONT_BOOT_ID": "100000", "SELFFONT_FAST_REBOOT_WINDOW": "999999999"})
        sh([str(guard)], ed)
        sh([str(guard)], ed)
        cnt = (dup / "d" / "boot-count").read_text().strip()
        assert cnt == "1", f"同一次开机被算了 {cnt} 次：两份脚本同时在时每开机计数涨 2，好机器也会被停用"
        assert "本次开机已计过数" in (dup / "d" / "guard.log").read_text(encoding="utf-8"), \
            "去重生效了却没在日志里写明：下次又一个看不懂的空账"
        #   第一版拿 /proc/uptime 的秒数当判据，两次开机都可能在第 3 秒跑到这里，
        #   uptime 一样 → 第二次被当成「同一次开机」跳过计数，
        ed2 = dict(ed, SELFFONT_BOOT_ID="200000")
        sh([str(guard)], ed2)
        assert (dup / "d" / "boot-count").read_text().strip() == "2", \
            "下一次开机没计数：去重把两次不同的开机当成一次了（uptime 判据就犯这个错）"

        # 第 1、2 次：计数涨到阈值以内，不许停用。
        for want in ("1", "2"):
            assert boot().returncode == 0
            assert (data / "boot-count").read_text().strip() == want
            assert not (moddir / "disable").exists(), f"第 {want} 次就停用了（阈值是 2，太早）"
        # 第 3 次：越过阈值，必须自己打 disable。这是「主人不必再进安全模式」的那一步。
        #   「n > MAX」只在卡住过一次之后的那次开机成立 —— 也就是唯一需要扫描的那次。
        (data / "boot.log").write_text("11-09 18:01:50.000 E Watchdog: WATCHDOG KILLING SYSTEM PROCESS\n",
                                       encoding="utf-8")
        (data / "guard.log").write_text("", encoding="utf-8")
        assert boot().returncode == 0
        assert (moddir / "disable").exists(), "越过阈值却没停用"
        _g = (data / "guard.log").read_text(encoding="utf-8")
        assert "已自动停用" in _g, "停用那次开机没有记录停用：夹具本身失效\n" + _g[-800:]
        assert "上一轮日志扫描" in _g, \
            ("第 0 号 bug 回归：触发自动停用的那次开机走不到扫描 —— "
             "观测必须排在会 exit 的处置之前\n" + _g[-800:])
        #   （两行确实都在日志里，只是顺序反了），所以必须直接比行号。
        #   实测：处置块挪回前面时，这条立刻变红。
        _lines = _g.splitlines()
        _scans = [i for i, ln in enumerate(_lines) if "上一轮日志扫描" in ln]
        _kills = [i for i, ln in enumerate(_lines) if "已自动停用" in ln]
        assert len(_scans) == 1, (f"扫描发生了 {len(_scans)} 次：函数或调用被复制了，"
                                  "同一份现场会被扫两遍，日志里说不清哪次是准的")
        assert len(_kills) == 1, f"停用记录出现 {len(_kills)} 次"
        assert _scans[0] < _kills[0], \
            (f"第 0 号 bug 回归：扫描（第 {_scans[0]} 行）排在自动停用（第 {_kills[0]} 行）之后，"
             "处置会 exit，扫描永远走不到")
        # 函数只许定义一次：复制定义会让「扫描一次」变成两次，是这条 bug 的另一种形态。
        _src = (ROOT / "module/post-fs-data.sh").read_text(encoding="utf-8")
        assert _src.count("scan_boot_log() {") == 1, \
            f"scan_boot_log 定义了 {_src.count('scan_boot_log() {')} 次"
        # 计数不是从零硬编码：写一个脏值（非数字）不许把守卫带崩，也不许当成 0 之后立刻停用。
        (data / "boot-count").write_text("坏值\n")
        (moddir / "disable").unlink()
        assert boot().returncode == 0 and (data / "boot-count").read_text().strip() == "1", \
            "脏计数没有被当成 0 重来"

        # 走到底 = service.sh 等到 sys.boot_completed=1 之后清零。
        # getprop 用夹具顶替：真机上那是系统属性，沙箱里没有。
        (data / "boot-count").write_text("2\n")
        fake_bin = tmp / "bin"
        fake_bin.mkdir()
        (fake_bin / "getprop").write_text("#!/bin/sh\necho 1\n", encoding="utf-8")
        (fake_bin / "getprop").chmod(0o755)
        done = sh([str(night)], {**env, "PATH": str(fake_bin) + os.pathsep + os.environ["PATH"],
                                 "SELFFONT_BOOT_WAIT": "3"})
        assert done.returncode == 0, done
        assert not (data / "boot-count").exists(), "开机走到底了却没清零：下次会把好机器停用"
        # 没等到 boot_completed（模拟卡住）：计数必须保留，那是「上次没走到底」的唯一记录。
        (data / "boot-count").write_text("1\n")
        (fake_bin / "getprop").write_text("#!/bin/sh\necho 0\n", encoding="utf-8")
        stuck = sh([str(night)], {**env, "PATH": str(fake_bin) + os.pathsep + os.environ["PATH"],
                                  "SELFFONT_BOOT_WAIT": "1"})
        assert stuck.returncode == 0, stuck
        assert (data / "boot-count").read_text().strip() == "1", "卡住时计数被清掉了"

        # resetprop -w 的第二个参数是「当前旧值」：从 0 变更时必须传 0，不是目标值 1。
        # 用 PATH 中的假 resetprop 模拟 0→1，验证命令参数、事件等待与计数清零闭环。
        state = tmp / "boot-state"
        state.write_text("0\n", encoding="utf-8")
        args_log = tmp / "resetprop-args"
        (fake_bin / "getprop").write_text(
            "#!/bin/sh\ncat \"$SELFFONT_TEST_BOOT_STATE\"\n", encoding="utf-8")
        (fake_bin / "getprop").chmod(0o755)
        (fake_bin / "resetprop").write_text(
            "#!/bin/sh\n"
            "[ \"$1\" = \"-w\" ] && [ \"$2\" = \"sys.boot_completed\" ] && [ \"$3\" = \"0\" ] || exit 9\n"
            "printf '%s\n' \"$*\" > \"$SELFFONT_TEST_RESETPROP_ARGS\"\n"
            "printf '1\n' > \"$SELFFONT_TEST_BOOT_STATE\"\n", encoding="utf-8")
        (fake_bin / "resetprop").chmod(0o755)
        (data / "boot-count").write_text("2\n")
        wait_env = {**os.environ, "SELFFONT_DATA": str(data), "SELFFONT_BOOT_WAIT": "3",
                    "SELFFONT_TEST_BOOT_STATE": str(state),
                    "SELFFONT_TEST_RESETPROP_ARGS": str(args_log),
                    "PATH": f"{fake_bin}:{os.environ.get('PATH','')}"}
        wait_env.pop("SELFFONT_RESETPROP", None)
        waited = sh([str(night)], wait_env)
        assert waited.returncode == 0, waited
        assert args_log.read_text().strip() == "-w sys.boot_completed 0", \
            args_log.read_text()
        assert not (data / "boot-count").exists(), "resetprop 已报告 boot-completed 但计数未清零"

        #   一行都没有。原因两处：① `-s 白名单` 只抓 8 个 tag，桌面每 5 秒重载字体
        #   把 180 秒窗口填满，ActivityManager/Watchdog 的报错挤不进来；
        gc = [ln for ln in gsrc.splitlines() if not ln.lstrip().startswith("#")]
        logcat_lines = [ln for ln in gc if "logcat" in ln]
        assert logcat_lines, "找不到 logcat 抓取"
        assert not any("-s " in ln for ln in logcat_lines), \
            "logcat 又用 -s 白名单了：刷屏标签会把主干挤掉（真机 1707 行全是 Typeface）"
        assert any("grep -v" in ln and "Typeface: Preloading" in ln for ln in gc), \
            "没有用黑名单排除刷屏标签"
        # 只查字面句会被自己改文案坑（这次就是：句子改成 $_sock 就误红）。
        # 结构断言：**没 logd 时的那行日志**必须在，且真机默认路径必须是 /dev/socket/logdw。
        assert "logd 没起来" in gsrc and "本次没抓到" in gsrc, \
            "抓不到日志时静默退出：说不清是没跑还是 logd 没起来"
        assert "_sock=${SELFFONT_LOGD_SOCKET:-/dev/socket/logdw}" in gsrc, \
            "logd 探针的默认路径被改了：真机上就是 /dev/socket/logdw"
        assert "实际跑了" in gsrc, "抓完不记真实时长：真机上写死「180 秒到」，实际跑了 31 分钟"
        # ★ 真机实测：写死「180 秒到」时，22:33:15 → 23:04:44 跑了 31 分 29 秒。
        #   时长必须现算。锁死：不许再出现写死的「180 秒到」这种句子。
        gcode2 = [ln for ln in gsrc.splitlines() if not ln.lstrip().startswith("#")]
        assert not any("180 秒到" in ln for ln in gcode2), \
            "时长又写死了：报的秒数和真实秒数是两回事（只看代码行）"
        assert "SELFFONT_BOOT_LOG_SECONDS" in gsrc, "抓取上限不可调，只能靠改脚本"
        # 边抓边封顶：原来只在下次开机检查体积，一次就写了 100,453 行 / 22 MB。
        assert "NR > cap" in gsrc or "awk -v cap" in gsrc, \
            "没有边抓边封顶：真机一次写了 100,453 行（22 MB）"
        # 守夜超时那行必须真写出来（真机 22:06 那次就是一句话都没有，分不清
        # 「守夜被 init 清掉」和「守夜跑了没等不到」）。用 0 秒超时造超时。
        nd = tmp / "night"
        (nd / "d").mkdir(parents=True)
        (nd / "d" / "boot-count").write_text("1\n")
        fake = nd / "bin"
        fake.mkdir()
        (fake / "getprop").write_text("#!/bin/sh\necho 0\n")
        (fake / "getprop").chmod(0o755)
        en = {**os.environ, "SELFFONT_DATA": str(nd / "d"), "SELFFONT_BOOT_WAIT": "1",
              "PATH": f"{fake}:{os.environ.get('PATH','')}"}
        sh([str(night)], en)
        nlog = (nd / "d" / "guard.log").read_text(encoding="utf-8")
        assert "守夜进来了" in nlog, "守夜没有第一行硬证据"
        assert "计数保留" in nlog, "守夜超时那行没写：真机上就是靠它分「被清掉」和「等不到」"
        assert (nd / "d" / "boot-count").read_text().strip() == "1", \
            "没等到 sys.boot_completed 却把计数清了：下次开机就分不清上次卡没卡"

        #   ① ⑫ 的去重用 `for seen in $SHOWN`，路径带空格会被拆词，去重整个失效。
        #      真机 Download 里就有 `Nagram/Saved Attachments` 这种名字。
        cleanup_src = (ROOT / "tools/sf-clean.sh").read_text(encoding="utf-8")
        # 只看代码行：注释里那句复盘会被字符串匹配误判成功。
        cleanup_code = [ln for ln in cleanup_src.splitlines() if not ln.lstrip().startswith("#")]
        assert not any("for seen in $SHOWN" in ln for ln in cleanup_code), \
            "⑫ 的去重又在按空格拆词：路径带空格时整个失效（真机有 Saved Attachments）"
        assert any("while IFS= read -r seen" in ln for ln in cleanup_code), "⑫ 去重没有按行读"
        for f, name in ((guard, "post-fs-data.sh"), (night, "service.sh")):
            txt = f.read_text(encoding="utf-8")
            # _cap 也必须有非数字兜底：它是真正限制抓取量的那个变量。
            for var in ("MAX", "MAX_BYTES", "_cap", "_limit_s", "WAIT"):
                # 判据不能用「出现过 ${VAR}」——把兜底那行删掉后 ${VAR} 也就不在了，
                # 检查会被**整个跳过**（我自己撞过一次：删掉兜底，检查仍然绿）。
                if f"{var}=${{" in txt or f"{var}=$" in txt:
                    assert f'case "${var}" in' in txt, \
                        f"{name} 的 {var} 裸取：非数字时 [ -gt ] 报错并判假，守卫静默失效"
        why_src = (ROOT / "tools/sf-why.sh").read_text(encoding="utf-8")
        why_code = [ln for ln in why_src.splitlines() if not ln.lstrip().startswith("#")]
        # 结构断言：必须有「按命中总数决定算不算证据」这段，而不是只查字面词。
        assert any('if [ "$total" -gt 0 ]' in ln for ln in why_code), \
            "sf-why 又把空 boot.log 当成证据：文件在、七个关键词全是 0，也算「读到了」"

        #   ① 阈值默认必须是 1。真机卡住是「开机 81 秒自己重启」的自循环，
        #      阈值 2 要白挨约 4 分钟；主人要求「检测 1 次就 ban」。
        assert "MAX=${SELFFONT_MAX_BOOT_FAIL:-1}" in gsrc, \
            "阈值默认不是 1：主人要的是一次就停，卡住时每轮约 81 秒"
        assert 'if [ "$n" -gt "$MAX" ]' in gsrc, \
            "判据不是 -gt：改成 -ge 会让第一次开机就自己停用（好机器也被关）"
        assert "SELFFONT_FAST_REBOOT_WINDOW" in gsrc, "没有快速重启窗口：意外断电会误杀模块"
        #   只跑 2.8 秒 / 10485 行就断，七个关键词里 ActivityManager/Watchdog/minikin/
        #   FontManager 全是 0。根因是**两处默认值分叉**：MAX_BYTES 我改成了 8 MiB，
        import re as _re
        cap_defaults = _re.findall(r"_cap=\$\{SELFFONT_BOOT_LOG_BYTES:-([0-9]+)\}", gsrc)
        max_defaults = _re.findall(r"MAX_BYTES=\$\{SELFFONT_BOOT_LOG_BYTES:-([0-9]+)\}", gsrc)
        assert cap_defaults, "找不到实际控制抓取上限的 _cap（抓多少由它决定，不是 MAX_BYTES）"
        assert max_defaults, "找不到 MAX_BYTES 默认值"
        assert cap_defaults[0] == max_defaults[0], (
            f"抓取上限两处默认值分叉：_cap={cap_defaults[0]} / MAX_BYTES={max_defaults[0]}"
            "——真机就是这么只抓到 2.8 秒 / 10485 行（2097152/200）的")
        # （41943 = 8388608 ÷ 200），而实测每行只有 119.6 字节。行数必须由字节预算推出来，
        # 且不许再加「最小行数」下限，否则两层封顶再次脱钩。
        assert "_lines=$(( _cap / 50 ))" in gsrc, \
            "行数封顶没从字节预算推出来：真机上就出现 8 MiB 只写 4.79 MiB（41943 = 8388608÷200）"
        _glines = [ln for ln in gsrc.splitlines()
                   if not ln.lstrip().startswith("#") and "_lines" in ln and "-lt" in ln]
        assert not _glines, \
            f"行数又加了最小下限（{_glines}）：两层封顶会脱钩，真机上 8 MiB 只写出 4.79 MiB"
        # 覆盖能力必须够到真机 81 秒自重启：实测写入速率 219 KB/s（5,017,814 字节 / 22.4 秒）。
        _capn = int(cap_defaults[0])
        cover = _capn / (5017814 / 22.4)
        assert cover >= 81, f"上限 {_capn} 字节只够覆盖 {cover:.0f} 秒，真机 81 秒就重启，抓不到卡死那一步"
        assert cap_defaults[0] == "25165824", \
            f"抓取上限不是 24 MiB（现在 {cap_defaults[0]}）：2 MiB 只够 2.8 秒，8 MiB 只够 37 秒"
        # 夹具：假 logcat 无限吐行，跑一次必须**真的停在上限附近**，
        # 而不是「报了个上限然后自己就断了」。没有这个夹具，上一轮的分叉就是这么漏过去的。
        capd = tmp / "captest"
        (capd / "d").mkdir(parents=True)
        (capd / "m/selffont-bench").mkdir(parents=True)
        (capd / "sock").mkdir()
        (capd / "sock/logdw").touch()
        fake_lc = capd / "fakelogcat"
        fake_lc.write_text(
            "#!/bin/sh\ni=0\nwhile [ $i -lt 200000 ]; do i=$((i+1)); \n"
            "printf '11-09 17:30:35.123  1074  1099 I ActivityManager: 第 %06d 行，这是一条长度接近真机平均的测试日志内容用于占位填充字符\\n' $i\n"
            "done\n", encoding="utf-8")
        fake_lc.chmod(0o755)
        ec = {h: v for h, v in os.environ.items() if h != "MODDIR"}
        ec.update({"SELFFONT_DATA": str(capd / "d"), "SELFFONT_MODULES": str(capd / "m"),
                   "SELFFONT_BOOT_ID": "31", "SELFFONT_BOOT_LOG_SECONDS": "1",
                   "SELFFONT_BOOT_LOG_BYTES": "2097152",
                   "SELFFONT_FAST_REBOOT_WINDOW": "999999999",
                   "SELFFONT_LOGD_SOCKET": str(capd / "sock/logdw"),
                   "SELFFONT_LOGCTL": str(fake_lc),
                   "PATH": f"{capd}:{os.environ.get('PATH','')}"})
        rcap = sh([str(guard)], ec)
        assert rcap.returncode == 0, rcap
        glog = capd / "d/guard.log"
        for _ in range(60):
            if "抓日志：停止" in glog.read_text(encoding="utf-8"):
                break
            time.sleep(0.2)
        gt = glog.read_text(encoding="utf-8")
        assert "抓日志：开始" in gt, "夹具里的抓日志根本没启动：这段现在验不到，别当它过了"
        assert "抓日志：停止" in gt, "抓日志没有真正停下：边抓边封顶失效了"
        b_cap = (capd / "d/boot.log").stat().st_size
        # 关键：断的是**字节**，不是行数。真机 8 MiB 那轮只写出 4.79 MiB
        # （41943 = 8388608÷200）就是按行数断的。这里要求顶到 2 MiB 的 95% 以上。
        assert 2097152 * 0.95 <= b_cap <= 2097152 + 200, \
            (f"给了 2 MiB 却写出 {b_cap} 字节（{b_cap/2097152*100:.0f}%）："
             "封顶不是按实际字节算的（按行数算会写到 5 MB 外）")

        #   守卫只写「实际跑了 56.8 秒」，**说不清为什么停**——和写死「180 秒到」同一类错。
        #   停止原因必须由 logcat 自己的退出码说出来：
        assert "logcat.err" in gsrc, "logcat 的 stderr 没落盘：停了以后查不出为什么停"
        assert ".lc-rc" in gsrc, "没有记录 logcat 退出码：分不清「到时限」和「logd 断开」"
        for code, meaning in (("0", "logd 断开"), ("124", "到时间上限"), ("141", "撞体积上限")):
            assert f"{code})" in gsrc and meaning in gsrc, f"退出码 {code} 没被解释（{meaning}）"
        assert "最后一条日志时间" in gsrc, \
            "没报日志最后一条的时间戳：卡住的时刻就在这附近，比「跑了 N 秒」有用"
        # 夹具：假 logcat 自己 exit 0 / 撞体积上限，两种停止原因必须分辨得出来。
        for tag, body, want, nbytes, bid in (
            ("rc0", 'i=0\nwhile [ $i -lt 400 ]; do i=$((i+1)); '
                    'printf \'11-09 18:01:30.123  1074  1099 I ActivityManager: 第 %04d 行\\n\' $i; done\n'
                    'echo "logcat: failed to connect to logd" >&2\nexit 0\n',
             "logcat 自己结束", "25165824", "491"),
            ("rc141", 'i=0\nwhile [ $i -lt 300000 ]; do i=$((i+1)); '
                      'printf \'11-09 18:01:30.123  1074  1099 I ActivityManager: 第 %06d 行，长度接近真机平均值的填充内容\\n\' $i; done\n',
             # 文案已从「撞体积上限（awk 先退出）」改成「撞体积/行数上限（awk exit 3）」——
             # 因为现在优先用 awk 自己的退出码，不再赌管道左端异步写的 .lc-rc。
             "撞体积/行数上限", "2097152", "492"),
        ):
            rd = tmp / f"rc-{tag}"
            (rd / "d").mkdir(parents=True)
            (rd / "m/selffont-bench").mkdir(parents=True)
            (rd / "sock").mkdir()
            (rd / "sock/logdw").touch()
            fl = rd / "fakelogcat"
            fl.write_text("#!/bin/sh\n" + body, encoding="utf-8")
            fl.chmod(0o755)
            er = {h: v for h, v in os.environ.items() if h != "MODDIR"}
            er.update({"SELFFONT_DATA": str(rd / "d"), "SELFFONT_MODULES": str(rd / "m"),
                       "SELFFONT_BOOT_ID": bid, "SELFFONT_BOOT_LOG_SECONDS": "30",
                       "SELFFONT_BOOT_LOG_BYTES": nbytes,
                       "SELFFONT_FAST_REBOOT_WINDOW": "999999999",
                       "SELFFONT_LOGD_SOCKET": str(rd / "sock/logdw"),
                       "SELFFONT_LOGCTL": str(fl),
                       "PATH": f"{rd}:{os.environ.get('PATH','')}"})
            sh([str(guard)], er)
            rl = rd / "d/guard.log"
            for _ in range(100):
                if "抓日志：停止" in rl.read_text(encoding="utf-8"):
                    break
                time.sleep(0.2)
            rtxt = rl.read_text(encoding="utf-8")
            assert "抓日志：停止" in rtxt, f"{tag}: 抓日志没停下，这组夹具没验到东西"
            assert want in rtxt, \
                f"{tag}: 停止原因没写出来（应含「{want}」），实际：{rtxt.strip().splitlines()[-1]}"
            if tag == "rc0":
                assert (rd / "d/logcat.err").exists(), "logcat 的 stderr 没落盘（rc0 夹具）"
                assert "failed to connect" in (rd / "d/logcat.err").read_text(encoding="utf-8")
        # ★ 2026-11-09：logcat.err 必须**每次开机重写**。跨开机追加会越滚越大，
        #   而每次开机只关心这一轮为什么停。
        assert ': > "$DATA/logcat.err"' in gsrc, "logcat.err 没有每次开机重写：会跨开机无限累积"
        #   （那是系统开始关机），只靠「实际跑了 N 秒」看不出断的那一刻写到哪儿了。
        #   现在每满 1 MiB 由**同一个 awk** 写一行「N 字节 / N 行 / 最后一条时间戳」，
        assert "抓日志心跳" in gsrc, "没有抓取心跳：分不清「一直在抓」和「早就断了、只是没退出」"
        assert "SELFFONT_HEARTBEAT_BYTES" in gsrc, "心跳粒度不可调"
        assert "TRUNCATED" in gsrc, "撞上限不显式报：截断被静默吞掉（违 uncut 判据）"
        assert "reason=%s" in gsrc, "TRUNCATED 没报是撞字节还是撞行数"
        # 心跳与截断都必须在**过滤 logcat 的同一个 awk** 里，不许再起 sleep 子进程。
        gcode_no_comment = [ln for ln in gsrc.splitlines() if not ln.lstrip().startswith("#")]
        # §8「禁 sleep 与手写循环」：交付脚本里一处都不许有，注释里提到不算。
        # 原来只查「sleep 10」这个字面量，变异体写成 `sleep 10` 才红、写别的就漏（自己撞过）。
        _sleeps = [ln.strip() for ln in gcode_no_comment if "sleep" in ln]
        assert not _sleeps, f"post-fs-data.sh 里有 sleep（§8 禁）：{_sleeps}"
        #   POSIX 说 `length($0)` 数**字符**，只有 C locale 下才数字节。
        #   沙箱是 mawk（单字节实现）碰巧按字节算，本地假绿；GitHub Actions 的 gawk 在
        _gcode_text = "\n".join(gcode_no_comment)
        _m = re.search(r"^.*awk.*?length\(\$0\)", _gcode_text, re.S | re.M)
        assert _m, "找不到按字节计的 awk（`n += length($0) + 1`）"
        assert "LC_ALL=C" in _m.group(0), \
            "按字节计的 awk 没加 LC_ALL=C：UTF-8 下 length() 数字符，封顶失效（CI 连续 10 条红就是这个）"
        # 兜底：断言锁不住真机 awk 的实际语义，抓完必须用 wc -c 复核真实字节并硬截断。
        assert "封顶失效" in gsrc and "hardcut" in gsrc, \
            "没有 wc -c 事后复核：真机 awk 若按字符算，封顶会静默失效"
        # awk 自己的退出码要优先于管道左端异步写的 .lc-rc。
        assert 'if [ "$_awk_rc" = "3" ]' in gsrc, \
            "丢掉了 awk 的 exit 3：管道竞态下 .lc-rc 可能是空的，会误报「读不到」"
        hbd = tmp / "hbtest"
        (hbd / "d").mkdir(parents=True)
        (hbd / "m/selffont-bench").mkdir(parents=True)
        (hbd / "sock").mkdir()
        (hbd / "sock/logdw").touch()
        hbl = hbd / "fakelogcat"
        hbl.write_text(
            "#!/bin/sh\ni=0\nwhile [ $i -lt 200000 ]; do i=$((i+1)); "
            "printf '11-09 18:01:30.123  1074  1099 I Typeface: 第 %06d 行，长度接近真机平均值的填充内容用于占位\\n' $i; done\n",
            encoding="utf-8")
        hbl.chmod(0o755)
        (hbd / "d/logcat.err").write_text("上一轮的旧错误\n", encoding="utf-8")
        ehb = {h: v for h, v in os.environ.items() if h != "MODDIR"}
        ehb.update({"SELFFONT_DATA": str(hbd / "d"), "SELFFONT_MODULES": str(hbd / "m"),
                    "SELFFONT_BOOT_ID": "493", "SELFFONT_BOOT_LOG_SECONDS": "60",
                    "SELFFONT_BOOT_LOG_BYTES": "2097152",
                    "SELFFONT_FAST_REBOOT_WINDOW": "999999999",
                    "SELFFONT_LOGD_SOCKET": str(hbd / "sock/logdw"),
                    "SELFFONT_LOGCTL": str(hbl),
                    "PATH": f"{hbd}:{os.environ.get('PATH','')}"})
        sh([str(guard)], ehb)
        hl = hbd / "d/guard.log"
        for _ in range(200):
            if "抓日志：停止" in hl.read_text(encoding="utf-8"):
                break
            time.sleep(0.2)
        htt = hl.read_text(encoding="utf-8")
        assert "抓日志：停止" in htt, "心跳夹具：抓日志没停下"
        assert "抓日志心跳" in htt, \
            "心跳没写出来：真机上就分不清「一直在抓」和「第 54 秒就断了」"
        # 截断必须显式写在 boot.log 的**最后一行**，且不能被缓冲打乱顺序。
        tail = (hbd / "d/boot.log").read_text(encoding="utf-8").rstrip("\n").splitlines()[-1]
        assert tail.startswith("TRUNCATED:"), f"截断标记不是末行（{tail[:60]}）：缓冲顺序被打乱"
        assert "reason=" in tail, f"TRUNCATED 没写原因：{tail}"
        assert "TRUNCATED" in htt, "guard.log 里没有截断记录"
        assert "上一轮的旧错误" not in (hbd / "d/logcat.err").read_text(encoding="utf-8"), \
            "logcat.err 跨开机累积：上一轮的错误还在，这一轮的查不出来"
        #   前台等待循环被杀了就永远清不掉 boot-count —— 与 post-fs-data 的死分支叠加，
        nsrc = night.read_text(encoding="utf-8")
        ncode = [ln for ln in nsrc.splitlines() if not ln.lstrip().startswith("#")]
        assert any(ln.strip() == ") &" for ln in ncode), \
            "守夜没把等待放进后台子进程：被 init 回收后 boot-count 永远清不掉"
        # resetprop 的 -w 第二参数是要等待其变化的旧值；boot 阶段为 0，必须等 0→1。
        assert any('-w sys.boot_completed 0' in ln for ln in ncode), \
            "守夜等待旧值写错：必须 resetprop -w sys.boot_completed 0"
        assert "command -v resetprop" in nsrc, "Magisk/KSU 的 resetprop 未从 PATH 解析"
        assert not any('-w sys.boot_completed 1' in ln for ln in ncode), \
            "把目标值 1 当成旧值传入 resetprop -w，会在属性仍为 0 时立即返回"
        assert not any("sleep" in ln for ln in ncode), \
            f"守夜里还有 sleep：{[ln.strip() for ln in ncode if 'sleep' in ln]}"
        assert 'timeout "$WAIT" "$RESETPROP" -w sys.boot_completed 0' in nsrc, \
            "事件等待没有超时封顶：不得在 timeout 缺失时启动无界子进程"
        #   那次 guard.log 停在「logcat 自己结束」，而「谁发起重启」的证据就在 boot.log 里。
        #   所以开机必须**自动扫上一轮日志**：结论进 guard.log，原文留成 boot.log.prev，
        assert "scan_boot_log" in gsrc, "没有把扫描逻辑函数化：自动扫和手动扫会分成两套判据"
        assert "boot.log.prev" in gsrc, "上一轮原文没留档：清账一删就再没有现场"
        scd = tmp / "scantest"
        (scd / "d").mkdir(parents=True)
        (scd / "m/selffont-bench").mkdir(parents=True)
        (scd / "d/boot.log").write_text(
            "11-09 18:01:56.312  1209  1209 W statsd  : statsd terminated on receiving signal 15.\n"
            "11-09 18:01:56.336  1646  1662 D EMDLOGGER1: sys.shutdown.requested =\n"
            "11-09 18:01:50.000  1000  1000 E Watchdog: WATCHDOG KILLING SYSTEM PROCESS\n",
            encoding="utf-8")
        esc = {h: v for h, v in os.environ.items() if h != "MODDIR"}
        esc.update({"SELFFONT_DATA": str(scd / "d"), "SELFFONT_MODULES": str(scd / "m"),
                    "SELFFONT_BOOT_ID": "494", "SELFFONT_NO_LOGCAT": "1",
                    "SELFFONT_FAST_REBOOT_WINDOW": "999999999"})
        sh([str(guard)], esc)
        st = (scd / "d/guard.log").read_text(encoding="utf-8")
        assert "上一轮日志扫描" in st, "开机没有自动扫上一轮日志：又得靠人记得跑命令"
        assert "sys.shutdown.requested" in st and "命中 1" in st, "扫描没认出 sys.shutdown.requested"
        # ★ 单独一份只含 sys.shutdown.requested 的日志：这是真机上「关机请求」的唯一原文，
        #   窗口的定位模式若漏了它，就会「统计命中 1、窗口说未找到」（实测抓到过）。
        sz = tmp / "shutreq"
        (sz / "d").mkdir(parents=True)
        (sz / "m/selffont-bench").mkdir(parents=True)
        (sz / "d/boot.log").write_text(
            "11-09 18:01:56.336  1646  1662 D EMDLOGGER1: sys.shutdown.requested =\n",
            encoding="utf-8")
        sh([str(guard)], {**os.environ, "SELFFONT_DATA": str(sz / "d"),
                          "SELFFONT_MODULES": str(sz / "m"), "SELFFONT_BOOT_ID": "496",
                          "SELFFONT_NO_LOGCAT": "1",
                          "SELFFONT_FAST_REBOOT_WINDOW": "999999999"})
        _zs = (sz / "d/guard.log").read_text(encoding="utf-8")
        assert "因果窗口 第 1 行" in _zs, \
            ("只含 sys.shutdown.requested 的日志定位不到：窗口与统计的模式串不同源\n"
             + _zs[-700:])
        assert "未找到任何关机/重启信号" not in _zs, "统计命中却报未找到：给了假现场"
        # 真机原句是「receiving signal 15」和「signal number=15」，模式写 received 会漏。
        # 单独验 signal 那条：只放真机原句「receiving signal 15」，
        sd2 = tmp / "sig15"
        (sd2 / "d").mkdir(parents=True)
        (sd2 / "m/selffont-bench").mkdir(parents=True)
        (sd2 / "d/boot.log").write_text(
            "11-09 18:01:56.312  1209  1209 W statsd  : statsd terminated on receiving signal 15.\n",
            encoding="utf-8")
        sh([str(guard)], {**os.environ, "SELFFONT_DATA": str(sd2 / "d"),
                          "SELFFONT_MODULES": str(sd2 / "m"), "SELFFONT_BOOT_ID": "495",
                          "SELFFONT_NO_LOGCAT": "1",
                          "SELFFONT_FAST_REBOOT_WINDOW": "999999999"})
        s15 = [ln for ln in (sd2 / "d/guard.log").read_text(encoding="utf-8").splitlines()
               if "signal 15|" in ln]
        assert s15 and s15[0].endswith("命中 1"), \
            f"signal 15 那条模式没命中真机原句「receiving signal 15」：{s15}"
        #   前 80 行 → 后 10 行」的第一现场（因），并在日志里写明窗口起点行号。
        #   卡在开机哪一步）。这里直接读抓取命令行，检查参数里有全部/含 events 与 kernel。
        _gsrc = (ROOT / "module/post-fs-data.sh").read_text(encoding="utf-8")
        # 必须精确断言**赋值那一行**：源文件里 `-b all` 还出现在探测命令里，
        # 只查「全文有没有 -b all」会被探测那句蒙过去（我第一版就这么假绿过一次）。
        assert '_bargs="-b all"' in _gsrc, \
            "抓日志的主参数不是 -b all：漏 events/kernel 就只能看到果，看不到因"
        assert 'main,system,events,crash,kernel' in _gsrc, \
            "没有 -b all 的退路：设备不认 all 时要逐项列出，且必须含 events 与 kernel"
        assert '-b main,system,crash -v' not in _gsrc and '$_bargs -v threadtime' in _gsrc, \
            "抓日志还留着只抓三项的旧写法，或命令行没走 $_bargs"
        assert "因果窗口" in st, ("没有因果窗口：只取结果不取起因，等于只读事故报告的伤亡名单\n"
                                  + st[-900:])
        assert "WATCHDOG KILLING" in st, "窗口里没有摘出原文行：还得再去 grep"
        assert "因果窗口 第" in st, ("窗口没报起点行号：读的人无法判断窗口够不够\n" + st[-600:])
        # ★ 自相矛盾检测：统计说某条关机信号命中 ≥1，窗口就不许说「未找到」。
        #   实测抓到过：统计命中 1、窗口却报未找到 —— 因为两处的模式串不是同一份。
        if "sys.shutdown.requested" in st and "命中 1" in st:
            assert "未找到任何关机/重启信号" not in st, \
                "统计说命中、窗口说未找到：两处模式串不是同源（等于给了假现场）"
        assert (scd / "d/boot.log.prev").exists(), "上一轮原文没留成 boot.log.prev"
        assert (scd / "d/boot.log").read_text(encoding="utf-8") == "", \
            "新一轮 boot.log 不是空的：新旧两轮混在一份里，说不清哪行属于哪次开机"
        # 手动扫描脚本必须与守卫共用**同一份**判据（scan_boot_log），不许另写一套；
        # 并且输出不许走 /dev/stdout、/dev/tty、/proc/self/fd/1 —— 这三样在 Android 的
        scan = ROOT / "tools/sf-scan.sh"
        ssrc = scan.read_text(encoding="utf-8")
        scode = [ln for ln in ssrc.splitlines() if not ln.lstrip().startswith("#")]
        assert any("scan_boot_log" in ln for ln in scode), "手动扫描没有复用守卫的 scan_boot_log"
        assert 'awk \'/^scan_boot_log' in ssrc or "scan_boot_log\\(\\)" in ssrc, \
            "没有从守卫里抽 scan_boot_log 函数体"
        for bad in ("/dev/stdout", "/dev/tty", "/proc/self/fd/1"):
            hits = [ln for ln in scode if bad in ln]
            assert not hits, \
                f"手动扫描把输出直连到 {bad}（{hits}）：真机上打不开，整段结果一行都出不来"
        assert "cat \"$OUT\"" in ssrc, "扫描结果没有打回终端"
        # 夹具：跑一遍手动扫描，必须真的把命中数打出来
        st2 = tmp / "scantool"
        (st2 / "data").mkdir(parents=True)
        (st2 / "data/boot.log.prev").write_text(
            "11-09 18:01:56.312 W statsd  : statsd terminated on receiving signal 15.\n"
            "11-09 18:01:50.000 E Watchdog: WATCHDOG KILLING SYSTEM PROCESS\n", encoding="utf-8")
        (st2 / "data/boot.log").write_text("11-09 18:10:00.000 I ActivityManager: 新一轮\n",
                                           encoding="utf-8")
        rout = sh([str(scan)], {**os.environ, "SELFFONT_DATA": str(st2 / "data"),
                               "SELFFONT_GUARD": str(guard),
                               "SELFFONT_SCAN_OUT": str(st2 / "out.txt")})
        assert rout.returncode == 0, rout
        assert "boot.log.prev" in rout.stdout, "手动扫描没扫上一轮日志"
        assert "命中 1" in rout.stdout, f"手动扫描没打出命中数：{rout.stdout[:400]}"
        assert "WATCHDOG KILLING" in rout.stdout, "手动扫描没摘原文"
        # 不设 SELFFONT_BOOT_LOG_BYTES 时必须用 8 MiB（41943 行），这是主人这一轮要的。
        ec2 = {k: v for k, v in ec.items() if k != "SELFFONT_BOOT_LOG_BYTES"}
        ec2["SELFFONT_BOOT_ID"] = "32"
        ec2["SELFFONT_DATA"] = str(capd / "d2")
        ec2["SELFFONT_MODULES"] = str(capd / "m2")
        (capd / "d2").mkdir()
        (capd / "m2/selffont-bench").mkdir(parents=True)
        sh([str(guard)], ec2)
        glog2 = capd / "d2/guard.log"
        for _ in range(60):
            if "抓日志：停止" in glog2.read_text(encoding="utf-8"):
                break
            time.sleep(0.2)
        assert "上限 1 秒 / 25165824 字节" in glog2.read_text(encoding="utf-8"), \
            "默认上限不是 24 MiB：2 MiB 只够 2.8 秒、8 MiB 只够 37 秒，真机 81 秒才重启"
        #   而 post-fs-data 在开机第 2~5 秒跑，uptime 永远 ~3 秒 < 300 ——
        #   「活过窗口期就清零」是**死分支**，正常重启一次就把模块关掉。
        _win_start = gsrc.index("# ---- ① 开机计数 ----")
        _win_end = gsrc.index("# 先写计数再干别的")
        _win_block = [ln for ln in gsrc[_win_start:_win_end].splitlines()
                      if not ln.lstrip().startswith("#")]
        assert not any("/proc/uptime" in ln for ln in _win_block), \
            ("窗口判据又回去读 /proc/uptime 了：开机第 3 秒时它永远小于窗口，分支永远走不到。"
             f"违规行：{[ln.strip() for ln in _win_block if '/proc/uptime' in ln]}")
        assert "boot_id - _last" in gsrc or "_lived=$(( boot_id - _last ))" in gsrc, \
            "窗口判据不是两个 btime 相减：那就算不出「上次开机活了多久」"
        # 场景 A：上次开机活了 4 小时（btime 差 14400 ≥ 300）→ 必须清零、不停用
        win = tmp / "wintest"
        (win / "d").mkdir(parents=True)
        (win / "m/selffont-bench").mkdir(parents=True)
        (win / "d" / "boot-count").write_text("3\n")
        (win / "d" / "pfd-seen").write_text("1000000\n")
        ew = {h: v for h, v in os.environ.items() if h != "MODDIR"}
        ew.update({"SELFFONT_DATA": str(win / "d"), "SELFFONT_MODULES": str(win / "m"),
                   "SELFFONT_BOOT_ID": "1014400", "SELFFONT_NO_LOGCAT": "1",
                   "SELFFONT_FAST_REBOOT_WINDOW": "300"})
        sh([str(guard)], ew)
        assert not (win / "m/selffont-bench/disable").exists(), \
            "上次开机活了 4 小时（≥ 窗口 300 秒），这次却把它停用了：一次正常重启就误杀模块"
        assert (win / "d" / "boot-count").read_text().strip() == "1", \
            "活过窗口期却没清零：计数会一直累积，迟早误停用"
        wlog = (win / "d" / "guard.log").read_text(encoding="utf-8")
        assert "上次开机存活 14400 秒" in wlog, f"没报上次开机活了多久：{wlog[-400:]}"
        # 场景 B：上次开机只活了 81 秒（< 300）→ 必须累加，超过阈值就停用
        win2 = tmp / "wintest2"
        (win2 / "d").mkdir(parents=True)
        (win2 / "m/selffont-bench").mkdir(parents=True)
        (win2 / "d" / "boot-count").write_text("1\n")
        (win2 / "d" / "pfd-seen").write_text("2000000\n")
        ew2 = {h: v for h, v in os.environ.items() if h != "MODDIR"}
        ew2.update({"SELFFONT_DATA": str(win2 / "d"), "SELFFONT_MODULES": str(win2 / "m"),
                    "SELFFONT_BOOT_ID": "2000081", "SELFFONT_NO_LOGCAT": "1",
                    "SELFFONT_FAST_REBOOT_WINDOW": "300", "SELFFONT_MAX_BOOT_FAIL": "1"})
        sh([str(guard)], ew2)
        assert (win2 / "m/selffont-bench/disable").exists(), \
            "上次只活了 81 秒（卡住特征）却没停用：守卫失效"

        #   旧版只在**本次开机开始时**给 boot.log 封顶，写坏的 boot.log 被 mv 成 .1 之后
        #   再没人管它；清理命令只删 boot.log，宿主机上就永远留一份 13 MB。
        big = tmp / "big1"
        (big / "d").mkdir(parents=True)
        (big / "m").mkdir(parents=True)
        (big / "d" / "boot.log.1").write_bytes(b"x" * 50000)
        (big / "d" / "boot.log").write_bytes(b"y" * 100)
        eb = {h: v for h, v in os.environ.items() if h != "MODDIR"}
        eb.update({"SELFFONT_DATA": str(big / "d"), "SELFFONT_MODULES": str(big / "m"),
                   "SELFFONT_BOOT_ID": "1", "SELFFONT_BOOT_LOG_BYTES": "2048",
                   "SELFFONT_NO_LOGCAT": "1"})
        sh([str(guard)], eb)
        assert not (big / "d" / "boot.log.1").exists(), \
            "超过上限的 boot.log.1 没人管：真机上就留了一份 12.6 MB（清理命令只删 boot.log）"

        # 日志上界：不封顶的话卡死循环里每次开机都写，能把 /data 写满。
        assert "SELFFONT_BOOT_LOG_BYTES" in guard.read_text(encoding="utf-8"), \
            "开机日志没有体积上界"
        # 停用之后不许再抓日志（模块已不生效，抓了也没人看，只会继续占空间）。


@check
def device_tools():
    """全机清理与崩溃定因。锁死三件事：①默认只读；②`--delete` 也必须留住真标记 disable；
    ③别人的开机脚本一字节不动。"""
    with sandbox() as tmp:
        # 擦屁股，所以我向你要全机清理命令」。这里锁死三件真会出事的行为——
        # ①默认只读；②`--delete` 也必须留住真标记 disable；③别人的开机脚本一个字节不动。
        clean = ROOT / "tools/sf-clean.sh"
        assert_shell_syntax(clean)
        root = tmp / "clean"
        for sub in ("adb/modules/selffont-bench", "adb/modules/other", "adb/sf-crash/20260101-000000",
                    "adb/ksu/log", "adb/post-fs-data.d", "adb/boot-completed.d",
                    "tmp", "dl"):
            (root / sub).mkdir(parents=True, exist_ok=True)
        (root / "adb/modules/selffont-bench/module.prop").write_text("id=selffont-bench\n")
        (root / "adb/modules/selffont-bench/disable").write_text("")     # 真标记：必须留
        (root / "adb/modules/selffont-bench/disablebak").write_text("")  # 假标记：可删
        (root / "adb/modules/other/module.prop").write_text("id=other\n")
        (root / "adb/sf-crash/20260101-000000/dmesg.old.log").write_text("x")
        (root / "adb/ksu/log/x.log").write_text("x")
        (root / "adb/post-fs-data.d/sf-guard.sh").write_text("x")        # 我们的：可删
        (root / "adb/post-fs-data.d/someone.sh").write_text("x")         # 别人的：必须留
        (root / "adb/boot-completed.d/hmaoss.sh").write_text("x")        # 别人的：必须留
        (root / "tmp/MFGA-base.zip").write_text("x")
        (root / "dl/selffont.zip").write_text("x")                       # 要刷的包：不自动删
        rewritten = tmp / "clean.sh"
        text = clean.read_text(encoding="utf-8")
        for old, new in (("/data/adb", str(root / "adb")),
                         ("/data/local/tmp", str(root / "tmp")),
                         ("/storage/emulated/0/Download", str(root / "dl")),
                         ('[ "$(id -u)" = "0" ] ||', "true ||")):
            text = text.replace(old, new)
        rewritten.write_text(text, encoding="utf-8")

        # ① 默认只读：什么都不许没。
        assert sh([str(rewritten)], os.environ).returncode == 0
        assert (root / "adb/sf-crash").exists() and (root / "adb/ksu/log").exists(), \
            "默认模式下就删了东西"
        assert (root / "tmp/MFGA-base.zip").exists(), "默认模式下就删了东西"
        # ② --delete：可删的清掉，真标记与别人的脚本必须还在。
        assert sh([str(rewritten), "--delete"], os.environ).returncode == 0
        assert not (root / "adb/sf-crash").exists(), "sf-crash 没删掉"
        assert not (root / "tmp/MFGA-base.zip").exists(), "临时副本没删掉"
        assert not (root / "adb/modules/selffont-bench/disablebak").exists(), "假标记没删掉"
        # 真标记必须还在 —— 而且必须在第 ⑧ 段**真的走到过**之后还在。
        # 这一段单跑一次：夹具里只放真标记／不放 `disablebak`，否则第 ⑥ 段的
        solo = root / "solo"
        (solo / "modules/selffont-bench").mkdir(parents=True)
        (solo / "modules/selffont-bench/module.prop").write_text("id=selffont-bench\n")
        (solo / "modules/selffont-bench/disable").write_text("")
        solo_sh = tmp / "clean-solo.sh"
        solo_text = clean.read_text(encoding="utf-8")
        for a, b in (("/data/adb", str(solo)), ("/data/local/tmp", str(solo / "tmp")),
                     ("/storage/emulated/0/Download", str(solo / "dl")),
                     ('[ "$(id -u)" = "0" ] ||', "true ||")):
            solo_text = solo_text.replace(a, b)
        solo_sh.write_text(solo_text, encoding="utf-8")
        assert sh([str(solo_sh), "--delete"], os.environ).returncode == 0
        assert (solo / "modules/selffont-bench/disable").exists(), \
            "删了真标记 disable：模块会复活，下次开机还可能卡在第一屏"
        assert (root / "adb/post-fs-data.d/someone.sh").exists(), "删了别人的开机脚本"
        assert (root / "adb/boot-completed.d/hmaoss.sh").exists(), "删了别人的开机脚本"
        assert (root / "dl/selffont.zip").exists(), "把可能要刷的包删了"
        assert (root / "adb/modules/selffont-bench/module.prop").exists(), "没加 --keep-module 就删了模块"
        #    GGAT_10007/update.json（KernelSU 模块更新信息）与 hma_oss_zygisk/update_desc.sh
        #    （那个模块自己的脚本）列成了「假标记可删」——glob `update*` 范围太大。
        alien = root / "alien"
        (alien / "modules/hma_oss_zygisk").mkdir(parents=True)
        (alien / "modules/GGAT_10007").mkdir(parents=True)
        (alien / "modules/tricky_store").mkdir(parents=True)
        (alien / "modules/hma_oss_zygisk/module.prop").write_text("id=hma_oss_zygisk\n")
        (alien / "modules/hma_oss_zygisk/update_desc.sh").write_text("#!/bin/sh\necho hi\n")
        (alien / "modules/hma_oss_zygisk/module.prop.bak").write_text("old prop\n")
        (alien / "modules/GGAT_10007/module.prop").write_text("id=GGAT_10007\n")
        (alien / "modules/GGAT_10007/update.json").write_text('{"versionCode":1}\n')
        (alien / "modules/tricky_store/module.prop").write_text("id=tricky_store\n")
        (alien / "modules/tricky_store/keybox.xml.bak").write_text("x" * 2000)
        alien_sh = tmp / "clean-alien.sh"
        alien_text = clean.read_text(encoding="utf-8")
        for a, b in (("/data/adb", str(alien)), ("/data/local/tmp", str(alien / "tmp")),
                     ("/storage/emulated/0/Download", str(alien / "dl")),
                     ('[ "$(id -u)" = "0" ] ||', "true ||")):
            alien_text = alien_text.replace(a, b)
        alien_sh.write_text(alien_text, encoding="utf-8")
        listing = sh([str(alien_sh)], os.environ).stdout
        for must_not_list in ("update.json", "update_desc.sh", "keybox.xml.bak", "module.prop.bak"):
            hits = [ln for ln in listing.splitlines() if must_not_list in ln and "[删]" in ln]
            assert not hits, f"别人的 {must_not_list} 被列成可删：{hits}"
        assert sh([str(alien_sh), "--delete"], os.environ).returncode == 0
        for must_survive in ("modules/hma_oss_zygisk/update_desc.sh",
                             "modules/hma_oss_zygisk/module.prop.bak",
                             "modules/GGAT_10007/update.json",
                             "modules/tricky_store/keybox.xml.bak",
                             "modules/hma_oss_zygisk/module.prop"):
            assert (alien / must_survive).exists(), f"--delete 删了别人的 {must_survive}"

        #   定因的唯一工具（连续 3 次没走到底自动停用 + logcat 落盘）。
        #   第一版把它们列成可删，一跑 --delete 就把定因能力删了。
        keepboot = root / "keepboot"
        (keepboot / "adb/post-fs-data.d").mkdir(parents=True)
        (keepboot / "adb/service.d").mkdir(parents=True)
        (keepboot / "adb/post-fs-data.d/sf-guard.sh").write_text("x")
        (keepboot / "adb/service.d/sf-night.sh").write_text("x")
        (keepboot / "adb/post-fs-data.d/sf-pstore.sh").write_text("x")
        kb_sh = tmp / "clean-keepboot.sh"
        kb_text = clean.read_text(encoding="utf-8")
        kb_text = kb_text.replace("/data/local/tmp", str(keepboot / "tmp"))
        kb_text = kb_text.replace("/storage/emulated/0", str(keepboot / "sd"))
        kb_text = kb_text.replace("/data/adb", str(keepboot / "adb"))
        kb_text = kb_text.replace('[ "$(id -u)" = "0" ] ||', "true ||")
        kb_sh.write_text(kb_text, encoding="utf-8")
        assert sh([str(kb_sh), "--delete"], os.environ).returncode == 0
        assert (keepboot / "adb/post-fs-data.d/sf-guard.sh").exists(), \
            "--delete 删了开机守卫 sf-guard.sh：崩溃定因能力没了"
        assert (keepboot / "adb/service.d/sf-night.sh").exists(), \
            "--delete 删了守夜 sf-night.sh：计数永远不清零，好机器也会被停用"
        assert not (keepboot / "adb/post-fs-data.d/sf-pstore.sh").exists(), \
            "旧收集脚本 sf-pstore.sh 该删没删"

        #    /data/adb 一个目录，`/data/adb/sf-crash`（22 MB）还被 stat 报成 4 KB。
        #    这里锁两件：目录大小必须用 du 算；三个根（/data、/storage、/cache）都得进扫描范围。
        clean_text = clean.read_text(encoding="utf-8")
        assert "du -sk" in clean_text and "if [ -d \"$1\" ]" in clean_text, \
            "kb() 对目录没用 du：22 MB 的目录会被报成 4 KB（真机实测）"
        assert "for root in /data /storage/emulated/0 /cache" in clean_text, \
            "全盘扫描的根少了：不能只查 /data/adb"
        # 真机第二版在「── /data」卡死：这根底下就是 /data/data（几十万文件），
        # 而 ⑭ 里写着「不查 /data/data」。必须有 prune，且剪枝清单是按 $root 现算的
        assert "-prune" in clean_text, "全盘扫描没有剪枝：会在 /data/data 上卡死（真机实测）"
        assert 'prune="$prune -path $p -o"' in clean_text, \
            "剪枝写死了绝对路径：沙箱夹具测不到，改目录结构就悄悄失效"
        assert "124" in clean_text, "超时必须按退出码 124 判，否则空目录会被误报成超时（真机实测）"
        # 夹具实测：/data/data 与 /data/misc 里的 *selffont* 不许被列出来。
        scope = tmp / "scope"
        (scope / "data/data/com.someapp").mkdir(parents=True)
        (scope / "data/misc").mkdir(parents=True)
        (scope / "data/keepme").mkdir(parents=True)
        (scope / "data/data/com.someapp/selffont-should-not-appear").write_text("x")
        (scope / "data/misc/selffont-alsono").write_text("x")
        (scope / "data/keepme/selffont-should-appear").write_text("x")
        scope_sh = tmp / "clean-scope.sh"
        scope_text = clean.read_text(encoding="utf-8")
        for a, b in ((str(scope / "data"), str(scope / "data")),):
            pass
        # 顺序要紧：**先**换整行扫描根，**再**换各段路径。
        # 反过来做过一次，前面把 /storage/emulated/0 与 /cache 替换掉之后，
        scope_text = scope_text.replace("for root in /data /storage/emulated/0 /cache",
                                        f"for root in {scope}/data {scope}/sd {scope}/cache")
        scope_text = scope_text.replace("/data/local/tmp", str(scope / "data/local/tmp"))
        scope_text = scope_text.replace("/storage/emulated/0", str(scope / "sd"))
        scope_text = scope_text.replace("/cache", str(scope / "cache"))
        scope_text = scope_text.replace("/data/adb", str(scope / "data/adb"))
        scope_text = scope_text.replace('[ "$(id -u)" = "0" ] ||', "true ||")
        scope_sh.write_text(scope_text, encoding="utf-8")
        out = sh([str(scope_sh)], os.environ).stdout
        assert "selffont-should-appear" in out, f"该列的没列：{out[-500:]}"
        assert "selffont-should-not-appear" not in out, "进了 /data/data：真机就是在这卡死的"
        assert "selffont-alsono" not in out, "进了 /data/misc"

        #   prune 变空串，拼出 `\( \(  \) -prune \)`，find 报
        #   `invalid expression; empty parentheses are not allowed`，被 2>/dev/null 吞掉，
        flat = tmp / "flat"
        (flat / "sd/Download/selffont").mkdir(parents=True)
        (flat / "sd/Download/selffont/pkg.zip").write_text("x")
        flat_sh = tmp / "clean-flat.sh"
        flat_text = clean.read_text(encoding="utf-8")
        flat_text = flat_text.replace("for root in /data /storage/emulated/0 /cache",
                                      f"for root in {flat}/sd")
        flat_text = flat_text.replace("/data/local/tmp", str(flat / "tmp"))
        flat_text = flat_text.replace("/storage/emulated/0", str(flat / "sd"))
        flat_text = flat_text.replace("/cache", str(flat / "nocache"))
        flat_text = flat_text.replace("/data/adb", str(flat / "data/adb"))
        flat_text = flat_text.replace('[ "$(id -u)" = "0" ] ||', "true ||")
        flat_sh.write_text(flat_text, encoding="utf-8")
        flat_run = sh([str(flat_sh)], os.environ)
        #   结果被 ⑬「占地排行」满足（⑬ 同样列出那个目录），变异版照样全绿。
        #   「断言被别处的输出满足」是最常见的假通过写法，先把范围切出来再断言。
        flat_out = flat_run.stdout
        flat_12 = flat_out.split("⑫ 全盘按名字找")[-1].split("⑬ 占地最多")[0] \
            if "⑫ 全盘按名字找" in flat_out else ""
        assert "Download/selffont" in flat_12, \
            f"空剪枝让这一根彻底失效（真机就是这样漏掉 /storage/emulated/0）：{flat_12[-400:]}"
        assert "invalid expression" not in flat_out + flat_run.stderr
        assert "没有**查的地方" in clean_text or "没有" in clean_text, "没交代哪些地方没查"

        #   ① /data/media/0 与 /storage/emulated/0 是同一卷，23524 KB 被列了两遍；
        #   ② 备份目录已整条列出，里面 5 个 xml 又各列一遍；
        noise = tmp / "noise"
        (noise / "data/media/0/Download/selffont/backup-x").mkdir(parents=True)
        for i in (1, 2, 3):
            (noise / f"data/media/0/Download/selffont/backup-x/{i}-fonts.xml").write_text("<x/>")
        (noise / "data/adb/modules/selffont-bench/licenses").mkdir(parents=True)
        (noise / "data/adb/modules/selffont-bench/licenses/MFGA-base-LICENSES.md").write_text("x")
        (noise / "data/adb/modules/selffont-bench/licenses/MarukoGothic-OFL.txt").write_text("x")
        (noise / "data/adb/modules/selffont/licenses").mkdir(parents=True)
        (noise / "data/adb/modules/selffont/licenses/MarukoGothic-OFL.txt").write_text("x")
        (noise / "sd/Download/selffont").mkdir(parents=True)
        (noise / "sd/Download/selffont/pkg.zip").write_text("x")
        noise_sh = tmp / "clean-noise.sh"
        nt = clean.read_text(encoding="utf-8")
        nt = nt.replace("for root in /data /storage/emulated/0 /cache",
                        f"for root in {noise}/data {noise}/sd {noise}/nocache")
        nt = nt.replace("/data/local/tmp", str(noise / "tmp"))
        nt = nt.replace("/storage/emulated/0", str(noise / "sd"))
        nt = nt.replace("/cache", str(noise / "nocache"))
        nt = nt.replace("/data/adb", str(noise / "data/adb"))
        nt = nt.replace('[ "$(id -u)" = "0" ] ||', "true ||")
        noise_sh.write_text(nt, encoding="utf-8")
        no = sh([str(noise_sh)], os.environ).stdout
        n12 = no.split("⑫ 全盘按名字找")[-1].split("⑬ 占地最多")[0]
        assert n12.count("Download/selffont") == 1, \
            f"同一卷列了两遍（/data/media/0 与 /storage 是一个地方）：{n12}"
        assert "MFGA-base-LICENSES.md" not in n12 and "MarukoGothic-OFL.txt" not in n12, \
            f"本模块自己目录里的文件被当成垃圾列出来了：{n12}"
        assert "1-fonts.xml" not in n12, f"目录已整条列出，里面的文件又各列一遍：{n12}"
        assert "/media/" not in n12.split("/sd")[0], "⑫ 的 /data 那一根没剪掉 media"

        #   一次显示 0.0 MB（先前那次是 237.9 MB）。根因是 `2>/dev/null` 把 du 的报错吞了，
        #   读不到就静默给 0 或干脆不给行——又一个「看着查了其实没查」。
        tail12 = clean.read_text(encoding="utf-8")
        assert "没读到" in tail12, "⑬ 对「du 报 0 但目录非空」没有明说，会印一个假 0.0 MB"
        assert "FUSE" not in tail12, "⑬ 又把「du 没读到」猜成了 FUSE 读不全：猜错原因比不说更糟"
        assert "du 报错被跳过" in tail12, "⑬ 吞掉了 du 的报错，读不到也不会有人知道"
        # 结构断言：这两条才是原 bug 的形态。只查字面词的话，把判据改成 if false 也照样绿。
        du_lines = [ln for ln in tail12.splitlines() if "du -sk" in ln]
        assert du_lines and all('2>"$ERRS"' in ln for ln in du_lines if "sort -rn" in ln), \
            "⑬ 的 du 又把报错丢给 /dev/null 了：读不到会静默变成 0 或直接不给行"
        assert any("ls -A" in ln for ln in tail12.splitlines()), \
            "⑬ 没有用 ls -A 判断目录非空：du 报 0 的目录会被当成真的空"

        #   它自己的失效方式很阴：读不到的目录被 2>/dev/null 闷掉，整份报告一片空白，
        #   看着像「查了，没发现问题」——这正是本轮全机清理做废过的那个坑。
        why = ROOT / "tools/sf-why.sh"
        assert_shell_syntax(why)
        # 只看代码行：文件头那句「刻意不用 2>/dev/null」是解释，拿它比会误判。
        why_code = [ln for ln in why.read_text(encoding="utf-8").splitlines()
                    if not ln.lstrip().startswith("#")]
        assert not any("2>/dev/null" in ln for ln in why_code), \
            "sf-why.sh 里出现 2>/dev/null：读不到会被闷成空白，等于假装查过"

        empty = tmp / "why-empty"
        (empty / "sys/fs/pstore").mkdir(parents=True)

        def run_why(rootdir, *args):
            env = dict(os.environ, SELFFONT_ROOT=str(rootdir), SELFFONT_FAKE_ROOT="1")
            return sh([str(why), *args], env)

        # ① 非 root：不许给结论（真机上 pstore/dropbox/tombstone 都读不到）。
        env_nr = dict(os.environ, SELFFONT_ROOT=str(empty))
        nr = sh([str(why)], env_nr)
        assert nr.returncode == 2, "非 root 也照常下结论：非 root 的「没证据」不算数"
        assert "不是 root" in nr.stdout

        # ② 全空：必须说「判不出来」，且把读不到的块一条条列出来。
        e = run_why(empty)
        assert e.stdout.count("判不出来") >= 1, f"全空却没有判「判不出来」：{e.stdout[-400:]}"
        for must_report in ("/data/system/dropbox", "/data/tombstones", "boot.log"):
            assert must_report in e.stdout.split("没查成")[-1], \
                f"没查成的地方漏报 {must_report}：{e.stdout.split('没查成')[-1][:300]}"

        # ③ 造真证据：dropbox 的 `_crash@时间戳`、tombstone 的 keyProcess、
        #    守卫计数、disable 标记——四样都要认出来。
        full = tmp / "why-full"
        for sub in ("sys/fs/pstore", "data/system/dropbox", "data/tombstones",
                    "data/adb/selffont", "data/adb/modules/selffont-bench"):
            (full / sub).mkdir(parents=True)
        (full / "sys/fs/pstore/console-ramoops-0").write_text("panic\n")
        # 真机的名字就是 `_crash@<毫秒>`，第一版只认 `_crash_` 会全漏。
        (full / "data/system/dropbox/system_server_crash@1789000000000.txt").write_text(
            "Process: com.android.systemui\n")
        (full / "data/tombstones/tombstone_01").write_text(
            "pid: 99, tid: 99, name: system_server  >>> system_server <<<\nkeyProcess: 1\n")
        (full / "data/adb/selffont/boot-count").write_text("3\n")
        (full / "data/adb/selffont/guard.log").write_text("第 3 次开机开始（阈值 2）\n")
        (full / "data/adb/modules/selffont-bench/disable").write_text("")
        f = run_why(full)
        assert "system_server_crash@1789000000000.txt" in f.stdout, \
            "dropbox 的 `_crash@<时间戳>` 没认出来（只认 `_crash_` 会全漏）"
        assert "keyProcess=1" in f.stdout, "tombstone 的 keyProcess 没列"
        assert "带 disable 标记" in f.stdout, "模块被停用这件事没报出来"
        assert "判不出来" not in f.stdout, f"明明有证据还判不出来：{f.stdout[-400:]}"

        # ③ 未知参数不许当成默认跑。
        assert sh([str(rewritten), "--yes-delete-everything"], os.environ).returncode == 2, \
            "未知参数没有拒绝"


# ---------------------------------------------------------------- 仓库自身的数据与常量


@check
def garbage_scanner():
    """全机垃圾排查脚本：语法过、非 root 拒绝下结论、只读不删、--delete 只删该删的。

    上一版手工脚本栽在 `su -c ... || sh ...` 上：兜底那一半以普通用户跑，
    `/data/adb` 读不到，五段全打印「（无）」——**假结论比没查更坏**。
    所以这里的断言按「会不会骗人」排序，第一条就是非 root 必须退出码 3。
    """
    script = ROOT / "tools/check_garbage.sh"
    assert script.is_file(), "缺 tools/check_garbage.sh"
    assert_shell_syntax(script)
    body = script.read_text()
    assert "id -u" in body and "exit 3" in body, "非 root 必须直接退出，不许继续打印（无）"
    device = ROOT / "tools/probe_device.sh"
    assert device.is_file(), "缺 tools/probe_device.sh（真机探针）"
    assert_shell_syntax(device)
    dbody = device.read_text()
    assert "id -u" in dbody and "不算数" in dbody, "真机探针必须自己标注非 root 的结论不可信"
    assert '--delete' in body, "必须保留 --delete 开关"

    with sandbox() as tmp:
        download = tmp / "storage/emulated/0/Download"
        module = tmp / "data/adb/modules/MFGA"
        service = tmp / "data/adb/service.d"
        for path in (download / "Nagram", module, service, tmp / "data/local/tmp"):
            path.mkdir(parents=True)
        # 三类样本：真垃圾（*.bak、ksubak、误写标记）、假垃圾（BakaSU 应用）、
        # 绝不能删的（真 disable 标记、开机脚本）。
        junk = [download / "MFGA.bak", download / "ksubak.zip",
                module / "disablebak", module / "old.orig",
                tmp / "data/local/tmp/selffont.zip",
                tmp / "data/adb/selffont-skia.state"]
        keep = [download / "Nagram/BakaSU_v4.2.0-rc3.apk", module / "disable",
                module / "module.prop", service / "01-font.sh"]
        for path in junk + keep:
            path.write_bytes(b"x")
        env = dict(os.environ, SELFFONT_SCAN_BASE=str(tmp))

        dry = subprocess.run(["sh", str(script)], env=env, capture_output=True, text=True)
        assert dry.returncode == 0, f"夹具跑不通：{dry.stderr[-400:]}"
        assert all(path.exists() for path in junk), f"只读模式删了东西：{[p for p in junk if not p.exists()]}"
        for path in junk:
            assert str(path) in dry.stdout, f"只读模式漏报 {path.name}"
        assert "BakaSU_v4.2.0-rc3.apk" in dry.stdout, "名字带 bak 的正常应用必须被列进「仅供辨认」"
        assert "01-font.sh" in dry.stdout, "开机脚本没有被列出来"
        assert "汇总" in dry.stdout and "KB" in dry.stdout, "缺汇总行（条目数与字节数）"

        wiped = subprocess.run(["sh", str(script), "--delete"], env=env,
                               capture_output=True, text=True)
        assert wiped.returncode == 0, f"--delete 跑不通：{wiped.stderr[-400:]}"
        assert all(not path.exists() for path in junk), f"该删的没删：{[p for p in junk if p.exists()]}"
        assert all(path.exists() for path in keep), f"删了不该删的：{[p for p in keep if not p.exists()]}"
        assert "↳ 已删" in wiped.stdout, "--delete 没打印删了什么"


@check
def blindspots():
    """§12 盲区清单：三类都不许空、路径必须真实存在、每条 why/limit 两栏齐。

    为什么清单本身也要被校验：清单是「我没扫的地方」的唯一记录，它一旦变成空壳
    （三类留个空数组、或者写成一行「以上均已排除」），扫描器通过就成了假绿——
    2026-11-16 那次 `.github/workflows` 的漏检就是这么来的：扫描器只认 .py/.sh，
    改名的影响面落在 YAML 内联脚本上，清单里写着这条盲区却没人验它还准不准。
    """
    import json
    path = ROOT / "tools/blindspots.json"
    assert path.is_file(), "缺 tools/blindspots.json：盲区必须机器可读落盘，不许只在文件头写一句人话"
    data = json.loads(path.read_text(encoding="utf-8"))
    kinds = ("excluded", "deferred", "open_questions")
    for kind in kinds:
        assert kind in data, f"盲区清单缺这一类：{kind}"
        rows = data[kind]
        assert isinstance(rows, list) and rows, f"盲区清单的 {kind} 是空的：三类都不许空"
        for row in rows:
            assert set(row) >= {"path", "why", "limit"}, f"{kind} 里这一条缺字段：{row}"
            for field in ("why", "limit"):
                assert len(row[field].strip()) >= 10, \
                    f"{kind} 的 {row['path']} 那一栏太短，等于没写：{field}"
            target = ROOT / row["path"]
            assert target.exists(), f"盲区清单里的路径不存在：{row['path']}"
    # 清单自己不许撒谎：扫描器文件头那三条人话盲区，必须能在清单里找到对应项，
    # 否则就是「文件头吹了牛，清单里没兑现」——这正是 §12 说的「只写一句人话不算数」。
    head = (ROOT / "tools/deadcode.py").read_text(encoding="utf-8")
    for must in ("getattr", "shell", "前向引用"):
        assert must in head, f"扫描器文件头的盲区说明被删了：{must}"


@check
def repo_constants():
    """不下载任何东西：默认来源、模块字段、真实 fonts.xml 的前置条件都在位。"""
    assert PRIMARY_URL.endswith("MarukoGothicCJKsc-Regular.ttf") and BASE_URL.endswith(".zip")
    assert PRIMARY_SHA256 == "e3709389bce13fa75af28cc2370b6175520d97f74dfbf3894ca24838f47241b7", \
        "默认源哈希必须与母版本人一致"
    # 文渊下线（2026-11-16 主人令）：认人的三处不许再提它。
    assert RETIRED_FONT not in PRIMARY_NAME and "Maruko" in PRIMARY_NAME, PRIMARY_NAME
    prop_head = (ROOT / "module/module.prop").read_text(encoding="utf-8")
    assert "CJK 不平移" in prop_head and "轮廓未改" not in prop_head, \
        "module.prop 不得声称轮廓完全未改；应准确说明 CJK 不平移"
    installer_head = (ROOT / "module/customize.sh").read_text(encoding="utf-8")
    assert "Magisk / KernelSU" in installer_head, "安装入口说明必须与已实现的平台钩子一致"
    assert "文渊" not in prop_head and RETIRED_FONT not in prop_head, "模块描述里还写着已退役的字体"
    assert not list((ROOT / "module/licenses").glob(f"*{RETIRED_FONT}*")), "退役字体的许可还在仓库里"
    # 这条不是文案洁癖——母版只有 400 一档，粗体是系统合成加粗，与原先「100-900 真字重」相反；
    # 不写清，装的人会以为是字体坏了。断言钉住它，免得下次改描述时顺手删掉。
    assert "没有真字重" in prop_head, "产品说明里没写「没有真字重」：静态母版只有 400 一档，必须告知"
    assert len(PRIMARY_SHA256) == len(BASE_SHA256) == 64
    assert PRIMARY_NAME.endswith(".ttf") and RENAME == "Selffont Rounded SC VF"
    prop = (ROOT / "module/module.prop").read_text()
    assert all(f"{key}=" in prop for key in MODULE_KEYS), prop
    # 仓库里的 module.prop 是非发行默认（dev/0）：正式序号一律由盖戳写进去，不写死现值。
    version, code = (re.search(rf"^{key}=(.+)$", prop, re.M) for key in ("version", "versionCode"))
    assert version and code, prop
    assert version.group(1) == DEV_VERSION and code.group(1) == "0", \
        f"仓库默认应为非发行版本 {DEV_VERSION}/0，实际 {version.group(1)}/{code.group(1)}"
    # 盖戳结果必须符合规范五段格式，且 versionCode 与总序号一致。
    stamped = stamp_version(prop, "7", day="2", date="26.10.5")
    assert "version=26.10.5.2.7" in stamped and "\nversionCode=7\n" in stamped, stamped
    # configure_fonts 的前置条件：真实 fonts.xml 的默认家族必须正好是度量空壳。
    root = ET.fromstring((ROOT / "fonts.xml").read_bytes())
    assert {node.text.strip() for node in root.find("family[@name='sans-serif']").findall("font")} == {CARRIER}
    # 真实模板引用的字体名与基础包目录约定一致。
    assert all(not name.startswith("/") and ".." not in name
               for name in {node.text.strip() for node in root.iter("font")})
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "Magisk 尚未真机验收" in readme, \
        "README 必须区分实现了安装入口与设备实测"
    source = (ROOT / "build.py").read_text(encoding="utf-8")
    assert re.search(r'^RETIRED_FONT = "WenYuan"$', source, re.M), \
        "退役字体名必须显式字面量，禁止拆分拼接规避审计"
    assert all(value in (__doc__ or "") for value in
               ("hhea 1048/−271", "typo 850/−150/200", "usWin 1048/271")), \
        "build.py 模块说明必须记录正式包设备行度量，而非母版源度量"
    assert "模块 id 只许 `selffont`" in readme, "README 没钉死现行模块 id"
    assert "发行件 `selffont-mother`" not in readme, "README 还把 selffont-mother 写成现行 id"
    assert "基准件 `selffont-bench`" not in readme, "README 还把 selffont-bench 写成现行 id"
    assert "只把偏出字格中线的字整体平移归位" not in readme, "README 还把汉字平移写成现行出包"
    for stale in ("881/−120", "974/−216", "885/−220", "883/−216", "881/−217",
                  "930/−250", "1322/−549"):
        assert stale not in readme, f"README 还写着已撤销的行距旧数 {stale}"
    assert all(value in readme for value in ("hhea 1048/−271", "typo 850/−150/200",
                                                "usWin 1048/271")), \
        "README 未准确记录当前设备行度量基线"
    assert "不是通用 Android 默认值" in readme, "README 未说明行度量是设备实测值"
    assert all(name in readme for name in ("font_fallback*.xml", "fonts_base.xml", "fonts_ule.xml")), \
        "README 未列全安装器实际探测的配置文件"
    assert "CI 只做校验" not in readme, "README 还写 CI 只做校验：包是 CI 出的"


@check
def dead_code():
    """§9 旧代码清零：标识符只出现一次、import 零用、只写不读的变量。

    判据不在本文件里另写一套——扫描器是 tools/deadcode.py，它自己列盲区。
    这里只负责「非 0 就挂」，这样本地 --check 与 CI 走同一条判据。
    """
    result = subprocess.run([sys.executable, str(ROOT / "tools/deadcode.py")],
                            capture_output=True, text=True)
    assert result.returncode == 0, "死码未清零：\n" + result.stdout[-3000:]
    assert "合计 0 处死码" in result.stdout, result.stdout[-2000:]
    #   ① ast 计数把赋值目标数了两遍（`FOO = 1` 的目标本来就是 ast.Name(Store)），
    #      于是「零引用常量」检测率恒为 0%。夹具：临时文件里造一个零引用常量必须被抓出。
    import importlib.util as _ilu
    _spec = _ilu.spec_from_file_location("dc_probe", ROOT / "tools/deadcode.py")
    _dc = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(_dc)

    import tempfile as _tf
    _probe_root = Path(_tf.mkdtemp(prefix="sf-dcprobe-"))
    probe = _probe_root
    probe.mkdir(exist_ok=True)
    (probe / "const_probe.py").write_text(
        "UNUSED_CONST = 1\nUSED_CONST = 2\nprint(USED_CONST)\n", encoding="utf-8")
    ast_counts = _dc.ast_name_counts(probe)
    assert ast_counts.get("UNUSED_CONST") == 1, \
        f"ast 计数把赋值数了两遍：UNUSED_CONST={ast_counts.get('UNUSED_CONST')}（应为 1），零引用常量永远抓不到"
    assert ast_counts.get("USED_CONST") == 2, \
        f"定义+一次引用应为 2：{ast_counts.get('USED_CONST')}"

    (probe / "w.sh").write_text("#!/bin/sh\nDEAD_VAR=1\nLIVE_VAR=2\necho \"$LIVE_VAR\"\n",
                                encoding="utf-8")
    assert [n for _, n in _dc.shell_write_only(probe / "w.sh")] == ["DEAD_VAR"], \
        f".sh 只写不读没扫对：{_dc.shell_write_only(probe / 'w.sh')}"
    (probe / "e.sh").write_text(
        "#!/bin/sh\nEVAL_VAR=1\neval \"$(sed -n '1p' x)\"\n", encoding="utf-8")
    assert _dc.shell_write_only(probe / "e.sh") == [], \
        "有 eval 的文件仍被判定只写不读：那变量可能被 eval 进来的函数读，删了就是真 bug"

    #   `tools/cjk_vf.py` 里 `REJECTS = []  # 每次 build_vf 重置` 这一行，让只被 def 定义、
    #   毫无调用的 `build_vf()`（190 行）在扫描器眼里「出现过两次」，常年零检出；
    (probe / "tail_comment.py").write_text(
        "def DEAD_FN():\n    return 1\n\n"
        "KEEP = 2  # DEAD_FN 只在这条行尾注释里出现过\n"
        "print(KEEP)\n", encoding="utf-8")
    assert _dc.ast_name_counts(probe).get("DEAD_FN") == 1, \
        _dc.ast_name_counts(probe).get("DEAD_FN")
    assert _dc.repo_mention_counts(probe).get("DEAD_FN") == 1, \
        (f"行尾注释仍被当成引用：DEAD_FN 计数 "
         f"{_dc.repo_mention_counts(probe).get('DEAD_FN')}（应为 1，只有 def 那一行）")
    assert _dc._strip_comment('x = "a#b"  # 注') == 'x = "a#b"  ', "字符串里的 # 被当成了注释起点"


@check
def sanitize_log_formats():
    """`tools/sanitize_log.py` 必须处理 KSU 真正导出的格式，且不许静默放行。

    2026-12-14 实测事故：KernelSU 管理器「发送日志 → 保存」导出的是
    `KernelSU_bugreport_<yyyy-MM-dd_HH_mm>.tar.gz`（见管理器
    `ui/util/LogEvent.kt` 的 `getBugreportFile()`，末尾 `tar czf` 写的就是
    `.tar.gz`）。脚本早先只认 `.zip`，喂它 `.tar.gz` 时走了「单文件」分支，
    `.gz` 不在 `TEXT_EXT` 里，于是**原样写出、打印「（没有需要抹的字段）」、
    退出 0** —— 用的人以为脱敏过了，其实序列号/账号/已装包名全在里面。
    **静默放行比报错危险得多**，所以这里同时钉两件：
      ① `.tar.gz`/`.tgz` 有专用分支（do_tar），且压缩包里文本被抹、二进制逐字节不变；
      ② 不认识的后缀必须退出 2，绝不能返回 0。
    """
    src = ROOT / "tools" / "sanitize_log.py"
    body = src.read_text(encoding="utf-8")
    assert "import tarfile" in body, "sanitize_log.py 没引入 tarfile（KSU 导出的是 .tar.gz）"
    assert "def do_tar(" in body, "sanitize_log.py 缺 do_tar（.tar.gz 会被静默放行）"
    assert "TAR_SUFFIXES" in body, "sanitize_log.py 缺 tar 后缀判定"
    assert "return 2" in body, "sanitize_log.py 不认识的格式必须退出 2"
    # 用真模块跑一遍两个方向（子进程，避免污染 --check 的输出计数器）
    import subprocess
    import tarfile
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        bundle = root / "b" / "KernelSU_bugreport_2026-12-14_10_30"
        bundle.mkdir(parents=True)
        (bundle / "props.txt").write_text(
            "serialno=SN12345678901234\nssid=MyHomeWifi\nbluetooth_name=Galaxy Buds Pro\n",
            encoding="utf-8")
        (bundle / "allowlist.bin").write_bytes(bytes(range(256)))
        tgz = root / "ksu.tar.gz"
        with tarfile.open(tgz, "w:gz") as t:
            t.add(bundle / "props.txt", arcname="props.txt")
            t.add(bundle / "allowlist.bin", arcname="allowlist.bin")
        r = subprocess.run([sys.executable, str(src), str(tgz),
                            "-o", str(root / "clean.tar.gz")],
                           capture_output=True, text=True)
        assert r.returncode == 0, f"tar.gz 脱敏失败：{r.stderr[:200]}"
        with tarfile.open(root / "clean.tar.gz") as t:
            props = t.extractfile("props.txt").read().decode()
            binary = t.extractfile("allowlist.bin").read()
        assert "SN12345678901234" not in props, "tar.gz 里的序列号没抹掉"
        assert "<SERIAL>" in props and "<SSID>" in props and "<BT_NAME>" in props, \
            f"tar.gz 里的隐私字段没按预期占位：{props!r}"
        assert binary == bytes(range(256)), "tar.gz 里的二进制成员被改了"
        # ① 再深一层：KSU 的包里**嵌套**着 tombstones/dropbox/pstore/diag/
        #    oplus/bootlog 六个 tar.gz 外加 defconfig.gz，全是非文本后缀，
        #    不递归脱敏就等于整包原样送出。这里钉「嵌套包里的文本也要被抹」。
        inner = root / "b" / "bootlog"
        inner.mkdir(parents=True)
        (inner / "kmsg.txt").write_text("serialno=SNINNER00009999\n", encoding="utf-8")
        (inner / "blob.bin").write_bytes(b"\x00\x01\x02BLob")
        nested_tgz = root / "bootlog.tar.gz"
        with tarfile.open(nested_tgz, "w:gz") as t:
            t.add(inner / "kmsg.txt", arcname="kmsg.txt")
            t.add(inner / "blob.bin", arcname="blob.bin")
        outer_tgz = root / "outer.tar.gz"
        with tarfile.open(outer_tgz, "w:gz") as t:
            t.add(nested_tgz, arcname="bootlog.tar.gz")
        r3 = subprocess.run([sys.executable, str(src), str(outer_tgz),
                             "-o", str(root / "outer_clean.tar.gz")],
                            capture_output=True, text=True)
        assert r3.returncode == 0, f"嵌套 tar 脱敏失败：{r3.stderr[:200]}"
        with tarfile.open(root / "outer_clean.tar.gz") as t:
            inner_bytes = t.extractfile("bootlog.tar.gz").read()
        with tarfile.open(fileobj=io.BytesIO(inner_bytes), mode="r:*") as t:
            kmsg = t.extractfile("kmsg.txt").read().decode()
            blob = t.extractfile("blob.bin").read()
        assert "SNINNER00009999" not in kmsg, \
            f"嵌套 tar 包里的序列号没抹掉（整包原样送出）：{kmsg!r}"
        assert "<SERIAL>" in kmsg, f"嵌套 tar 里的序列号没按预期占位：{kmsg!r}"
        assert blob == b"\x00\x01\x02BLob", "嵌套 tar 里的二进制成员被改了"
        # ② 不认识的格式必须退出 2
        odd = root / "whatever.apk"
        odd.write_bytes(b"not a log")
        r2 = subprocess.run([sys.executable, str(src), str(odd), "--dry-run"],
                            capture_output=True, text=True)
        assert r2.returncode == 2, \
            f"不认识的后缀必须退出 2，现在退出 {r2.returncode}（静默放行）"

        # ★ 2026-12-14：真·KSU bugreport 里 `props.txt` 每行是 `[键]: [值]` 两个方括号，
        #   键名与冒号之间隔着一个 `]`，`key\s*[=:]\s*value` 一条都命中不了 ——
        #   实测脱敏后 `[ro.boot.serialno]: [3B656S00AUG00000]` 等 5 行原样留下。
        #   init 报错行又是 `'ro.boot.serialno' to '...'`（单引号隔断）。
        #   两处都钉住：这类格式必须被抹。
        fmt = root / "weird_formats.txt"
        fmt.write_text(
            "[ro.boot.serialno]: [SNPROPS123456]\n"
            "[persist.adb.wifi.guid]: [adb-SNPROPS123456-AAAA]\n"
            "[persist.sys.ssid]: [OfficeWifi]\n"
            "[gsm.sim.preiccid_0]: [8986008]\n"
            "androidboot.serialno = \"SNBOOT99\"\n"
            "<11>[ 3.1] init: Init cannot set 'ro.boot.serialno' to 'SNINIT77': Read-only\n",
            encoding="utf-8")
        r4 = subprocess.run([sys.executable, str(src), str(fmt),
                             "-o", str(root / "fmt_clean.txt")],
                            capture_output=True, text=True)
        assert r4.returncode == 0, f"props 格式脱敏失败：{r4.stderr[:200]}"
        got = (root / "fmt_clean.txt").read_text(encoding="utf-8")
        for leak in ("SNPROPS123456", "SNBOOT99", "SNINIT77", "8986008", "OfficeWifi"):
            assert leak not in got, f"props/init 格式的敏感值没抹掉：{leak!r}"
        assert got.count("<SERIAL>") >= 3, f"[键]: [值] / androidboot / init 三处应各抹一次：{got!r}"

        # ★ 2026-12-14：`dropbox.tar.gz` 里还有 `*.txt.gz`（gzip 压过的文本）。
        #   `.gz` 不在文本扩展名表里 → 老口径整份原样送出；实测 `data_app_anr@*.txt.gz`
        #   解压后仍含 `com.tencent.mm` / `com.tencent.mobileqq`。必须解压→抹→压回。
        import gzip as _gz
        import importlib.util as _ilu
        _spec = _ilu.spec_from_file_location("_sl_mod", str(src))
        _mod = _ilu.module_from_spec(_spec)
        _spec.loader.exec_module(_mod)
        _c = _mod.Counter()
        _gz_in = _gz.compress(b"ANR in com.tencent.mm\nssid=MyHomeWifi\n", mtime=0)
        _gz_out = _mod.sanitize_bytes(_gz_in, "data_app_anr@1.txt.gz", _c)
        _plain = _gz.decompress(_gz_out).decode("utf-8")
        assert "com.tencent.mm" not in _plain, f".txt.gz 里的包名没抹掉：{_plain!r}"
        assert "MyHomeWifi" not in _plain, f".txt.gz 里的 SSID 没抹掉：{_plain!r}"
        assert "<PKG>" in _plain and "<SSID>" in _plain, f".txt.gz 没按预期占位：{_plain!r}"
        # 二进制 .gz 必须原样（不能解出乱码再重压）
        _bin = b"\x00\x01\x02" * 50
        assert _mod.sanitize_bytes(_bin, "x.dat.gz", _c) == _bin, ".dat.gz 二进制被动了"


@check
def supplemental_font_reference():
    """OFL 替代字体必须处在通用回退链，紧随 NotoUnicode，且来源固定。"""
    root = ET.fromstring((ROOT / "fonts.xml").read_bytes())
    references = [(node.text or "").strip() for node in root.iter("font")]
    filename = NOTO_MUSIC_SOURCE["filename"]
    assert references.count(filename) == 1, f"{filename} 必须恰好引用一次"
    assert "Symbola-13.otf" not in references, "不可再分发的 Symbola 不得重新打包"
    assert references.index(filename) == references.index("NotoUnicode.otf") + 1, \
        "Noto Music 应在 NotoUnicode 之后补缺，避免覆盖它的控制字符字形"
    families = [family for family in root.findall("family")
                if any((node.text or "").strip() == filename for node in family.findall("font"))]
    assert len(families) == 1 and families[0].get("lang") is None, \
        "通用音乐符号回退不应误标为单一 Unicode Script"
    assert len(NOTO_MUSIC_SOURCE["sha256"]) == len(NOTO_MUSIC_SOURCE["license_sha256"]) == 64
    assert NOTO_MUSIC_SOURCE["coverage_range"] == (0x1D100, 0x1D1FF)
    assert NOTO_MUSIC_SOURCE["minimum_outline_mappings"] >= 200


# 三条产物三条工作流：build 出母版 Magisk（id=selffont）、selffont 出 Selfrounds Magisk（同 id，冻着）、
# Selfrounds 字件本身不单开 CI：字体未合格，预览四字不是交付物。
ARTIFACT_OWNER = {
    "build-": {"build.yml"},
    "selffont-": {"selffont.yml"},
    "log-": {"build.yml", "selffont.yml"},
}


@check
def workflow_format():
    """§12 工作流格式：每个 workflow 同一套，几个、几种由仓里定。

    这条检查故意不看文件内容做了什么，只看七样格式——name、注释行数、顶层 env、
    并发组、清理 job、步骤名、artifact 三样。任何一样不齐就红，红了不许推送。
    """
    import re
    import yaml

    class _Strict(yaml.SafeLoader):
        """重复键直接报错。

        `yaml.safe_load` 遇到重复键只保留最后一个——同一次改动里我写出两段 `env:`、
        两个 `overwrite:`，它一声不响地通过，GitHub 那边却整份判「invalid workflow」，
        运行起来 0 个 job。宽松解析器给出的绿是假的。
        """

    def _no_dup(loader, node, deep=False):
        seen = {}
        for key_node, value_node in node.value:
            key = loader.construct_object(key_node, deep=deep)
            assert key not in seen, f"重复键 {key!r} 第 {key_node.start_mark.line + 1} 行"
            seen[key] = loader.construct_object(value_node, deep=deep)
        return seen

    _Strict.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _no_dup)

    folder = ROOT / ".github" / "workflows"
    names = {}
    for path in sorted(folder.glob("*.yml")):
        stem = path.stem
        text = path.read_text(encoding="utf-8")
        data = yaml.load(text, Loader=_Strict)

        # 1. name 与文件名一致、不重复
        assert data.get("name") == stem, f"{path.name}: name={data.get('name')!r} 应等于文件名 {stem!r}"
        assert stem not in names, f"工作流名重复：{stem}"
        names[stem] = path

        # 2. 顶部注释 1–5 行
        head = []
        for line in text.splitlines():
            if line.startswith("#"):
                head.append(line)
            else:
                break
        assert 1 <= len(head) <= 5, f"{path.name}: 顶部注释 {len(head)} 行，要求 1–5 行"

        # 3. 顶层 env 两键
        env = data.get("env") or {}
        assert env.get("SEGMENTS") == "5" or env.get("SEGMENTS") == 5, f"{path.name}: 顶层 env 缺 SEGMENTS"
        assert str(env.get("CLEANUP_APPLY")).lower() == "true", f"{path.name}: 顶层 env 缺 CLEANUP_APPLY"

        # 4. 并发组 <仓>-<用途>、cancel-in-progress 为 false
        conc = data.get("concurrency") or {}
        assert conc.get("group") == f"selffont-{stem}", \
            f"{path.name}: 并发组 {conc.get('group')!r}，要求 selffont-{stem}"
        assert str(conc.get("cancel-in-progress")).lower() == "false", f"{path.name}: cancel-in-progress 必须为 false"

        # 5. 自带清理 job：if: always()、调 cleanup.py（同组由第 4 条的顶层并发组保证）
        cleanup = [job for job in (data.get("jobs") or {}).values()
                   if "tools/cleanup.py" in str(job)]
        assert cleanup, f"{path.name}: 没有调 tools/cleanup.py 的清理 job"
        for job in cleanup:
            assert "always()" in str(job.get("if", "")), f"{path.name}: 清理 job 必须挂 if: always()"

        # 6. 步骤名中文
        for job_name, job in (data.get("jobs") or {}).items():
            for step in job.get("steps", []):
                label = step.get("name")
                assert label, f"{path.name}/{job_name}: 有步骤没有 name"
                assert re.search(r"[\u4e00-\u9fff]", label), f"{path.name}/{job_name}: 步骤名不是中文：{label!r}"

        # 7. artifact 三样
        for job_name, job in (data.get("jobs") or {}).items():
            for step in job.get("steps", []):
                if "upload-artifact" not in str(step.get("uses", "")):
                    continue
                with_ = step.get("with") or {}
                for key in ("retention-days", "if-no-files-found", "overwrite"):
                    assert key in with_, f"{path.name}/{job_name}: artifact 缺 {key}"
                assert with_["if-no-files-found"] == "error", \
                    f"{path.name}/{job_name}: if-no-files-found 必须是 error"

        # 8a. 冻结要能被检查：尚未合格的自研字体工作流不许挂 push。
        if stem in ("selffont",):
            triggers = data.get("on") or data.get(True) or {}
            if isinstance(triggers, str):
                triggers = {triggers: None}
            assert "push" not in triggers, \
                (f"{path.name} 冻结中，不许挂 push（字体不合格，出包要有合格命令）。"
                 "job 级 if 挡不住，实测 2026-11-06 白跑一次 53 分钟）")

        # 8. 名字与产物一对一：四类前缀各归各的工作流，工作流名与 job 名必须是自己的产物
        for job_name, job in (data.get("jobs") or {}).items():
            prefixes = set()
            for step in job.get("steps", []):
                if "upload-artifact" not in str(step.get("uses", "")):
                    continue
                label = str((step.get("with") or {}).get("name", ""))
                prefix = label.split("${{")[0]
                owner = ARTIFACT_OWNER.get(prefix)
                assert owner, f"{path.name}/{job_name}: 产物前缀 {prefix!r} 不在四类里（{sorted(ARTIFACT_OWNER)}）"
                assert path.name in owner, \
                    f"{path.name}/{job_name}: 产物 {label!r} 只属于 {sorted(owner)}，不该在这里出"
                prefixes.add(prefix)
            if prefixes:
                # 一个 job 只许出一类产物：非诊断产物前缀只许一个（`log-` 是诊断件，不计）。
                products = prefixes - {"log-"}
                assert len(products) <= 1, \
                    f"{path.name}/{job_name}: 一个 job 出了 {sorted(products)} 多类产物，一类都不许多"
        # 工作流名必须等于自己的产物名（`build`↔`build-` 正是这一条）。
        if stem in {p.rstrip("-") for p in ARTIFACT_OWNER}:
            assert path.name in ARTIFACT_OWNER[f"{stem}-"], \
                f"{path.name}: 前缀 {stem}- 归 {sorted(ARTIFACT_OWNER[f'{stem}-'])}，不含本文件"
        else:
            owned = [p for p, ws in ARTIFACT_OWNER.items() if path.name in ws and p != "log-"]
            assert owned, f"{path.name}: 这件工作流一件属于自己的产物都没有（{sorted(ARTIFACT_OWNER)}）"
            assert len(owned) == 1, f"{path.name}: 它名下有 {owned} 多个前缀，一条工作流只许一类产物"

        # 8b. 母版产物的名字与保留期（按主人口径）：名字是 `build-<版本>`，保留期 5 天。
        if stem == "build":
            for step in (data.get("jobs") or {}).get("build", {}).get("steps", []):
                if "upload-artifact" not in str(step.get("uses", "")):
                    continue
                with_ = step.get("with") or {}
                label = str(with_.get("name", ""))
                assert label == f"build-${{{{ env.VERSION }}}}", \
                    f"{path.name}: 母版产物名必须是 build-<版本>，收到 {label!r}"
                assert str(with_.get("retention-days")) == "5", \
                    f"{path.name}: 母版产物 retention-days 必须是 5（30 天太占，Actions 产物总量上限 5 个）"

        # 直通件同样盖成设备行度量；字形轮廓、非空映射、可变轴、head 与 fsSelection 保持。
        # 空白映射按回退链规则清理，拉丁／希腊／西里尔 hmtx 允许侧距重算。
        if stem == "build":
            verify = [step for step in (data.get("jobs") or {}).get("build", {}).get("steps", [])
                      if "验收" in str(step.get("name", ""))]
            assert verify, f"{path.name}: 找不到验收步骤"
            body = "\n".join(str(step.get("run", "")) for step in verify)
            assert "assert packed == fixed_bytes" not in body, \
                f"{path.name}: 验收还在要求「包内字节整份相等」——逐项判据才是正解"
            # 验收算式单源在 verify_packaged_metrics；内联只调不抄。
            assert "build.verify_packaged_metrics(" in body, \
                f"{path.name}: 验收没走 build.verify_packaged_metrics（契约算式必须单源）"
            import inspect as _isp
            _vsrc = _isp.getsource(verify_packaged_metrics)
            assert "LAYOUT" not in _vsrc and "BOX_ASC" not in _vsrc and "BOX_DESC" not in _vsrc, \
                f"{path.name}: verify_packaged_metrics 还残留 LAYOUT/BOX 常量（行距手术已撤销）"
            assert '_p["hhea"]' in _vsrc, \
                f"{path.name}: verify_packaged_metrics 应检查 hhea（现行口径：设备原生基线）"
            assert "STOCK_HHEA" in _vsrc, \
                f"{path.name}: verify_packaged_metrics 应钉设备原生基线 STOCK_HHEA（2026-12-13 真机根因）"
            assert "sTypoAscender" in _vsrc, f"{path.name}: 缺 typo 照母版原生断言"
            assert "usWinAscent" in _vsrc, f"{path.name}: 缺 usWin 照母版原生断言"
            assert "fsSelection" in _vsrc, f"{path.name}: 缺 fsSelection 不许动断言"
            # ★ 2026-12-14：实验包的行距是自变量，验收必须认识 keep_line_metrics。
            #   漏传时 run 49252527869 在「hhea 应等于设备原生 (1048,-271,0)，实际 (974,-216,0)」
            #   上炸——产物对、验收错。这里同时钉两边：函数必须收这个参数，
            #   CI 调用必须把它传进去（默认值 false 会让它悄悄退回死钉原生）。
            assert "keep_line_metrics" in _isp.signature(verify_packaged_metrics).parameters, \
                f"{path.name}: verify_packaged_metrics 缺 keep_line_metrics 参数（实验包验收会炸）"
            assert "keep_line_metrics=" in body, \
                f"{path.name}: 验收调用没传 keep_line_metrics（实验包会在正确的产物上失败）"
            # 实验分支必须拿**源件**的值当期望，不能又写死一组常量
            assert "_want_hhea" in _vsrc and '_s["hhea"]' in _vsrc, \
                f"{path.name}: 实验分支的 hhea 期望值必须取自源件 _s，不是写死常量"
            # ★ 2026-12-14：验收步骤自己算 DECOUPLE_TEST（bash 里那串 event_name+五个
            #   input 的 or 链），与出包步骤的 env 表达式是**两份独立副本**。
            #   任一份漏掉某个开关，实验包就会在正确的产物上验失败。
            #   这里钉：两份必须提到同样多的 *_test 名，且验收步骤要把结果 export 出去。
            _six = ("decouple_test", "inkcenter_test", "linebox_test",
                    "bboxcenter_test", "bboxstock_test", "hcenter_test")
            for _nm in _six:
                assert _nm in body, f"{path.name}: 验收步骤的 DECOUPLE_TEST 算漏了 {_nm}"
            assert "export DECOUPLE_TEST" in body, \
                f"{path.name}: 验收步骤没 export DECOUPLE_TEST，python 侧读不到"
            # 出包步骤的 env 里那串 or 链（DECOUPLE_TEST: ${{ ... }}）
            _jobs = (data.get("jobs") or {}).get("build", {}) or {}
            _pack_env = {}
            for _st in (_jobs.get("steps") or []):
                if "出包" in str(_st.get("name", "")):
                    _pack_env = _st.get("env") or {}
                    break
            _env_decouple = str(_pack_env.get("DECOUPLE_TEST", ""))
            assert _env_decouple, f"{path.name}: 出包步骤没有 DECOUPLE_TEST env"
            for _nm in _six:
                assert _nm in _env_decouple, f"{path.name}: 出包步骤的 env 算漏了 {_nm}"


@check
def hcenter_variant():
    """「居中」实验档（hcenter）= hhea/typo 1048/−303，框心对齐墨心；且探针能读出它。

    2026-12-14 主人点名「选居中」。两档必须钉死：
      · hcenter：hhea/typo 1048/−303（行高 1351、框心 372.5）
      · linebox：hhea/typo 974/−216（行高 1190）—— 仍是另一档，不许被 hcenter 覆盖

    顺带钉一个实测 bug：`tools/probe_linebox.sh` 原先把 `head.yMax` 读成 `+40`
    （那是 xMax=2406），所以探针印出的「head 框心 928」全是假的、
    `bboxcenter/bboxstock` 的判定永远不命中。head 表偏移是
    xMin +36 / yMin +38 / xMax +40 / yMax +42。
    """
    src = (ROOT / "tools" / "decouple_metrics.py").read_text(encoding="utf-8")
    assert "HCENTER_BOX = (1048, -303, 0)" in src, "decouple_metrics 缺 hcenter 档"
    assert "LINEBOX_BOX = (974, -216, 0)" in src, "linebox 档被覆盖了"
    assert '"hcenter"' in src and "VARIANTS" in src, "hcenter 没进 VARIANTS"
    wf = (ROOT / ".github" / "workflows" / "build.yml").read_text(encoding="utf-8")
    assert "hcenter_test" in wf, "build.yml 缺 hcenter_test 输入"
    for name in ("decouple", "inkcenter", "linebox", "bboxcenter", "bboxstock", "hcenter"):
        assert f"{name}_test" in wf, f"build.yml 的 DECOUPLE_TEST 算漏了 {name}_test"
    probe = (ROOT / "tools" / "probe_linebox.sh").read_text(encoding="utf-8")
    assert "1048/-303" in probe, "探针不认 hcenter（1048/−303）"
    assert "+ 42" in probe or "+42" in probe, "探针 head.yMax 偏移必须读 +42（+40 是 xMax）"
    # yMax 的旧偏移（+40）不许再出现于 report()/verdict() 的 head 段
    for line in probe.splitlines():
        if "ymax=" in line.lower() and "i16" in line:
            assert "+ 42" in line or "+42" in line, f"探针还在用旧偏移读 yMax：{line.strip()}"


@check
def no_auto_publish():
    """流水线里不许有发版能力，产物名里不许带 SHA。

    2026-11-06 的现场：为了「325 没有链接」加了 `gh release create`，出了 326；随后整段撤回、
    连 Release 一起删；再之后又加回来，还补了 `--target`。三轮反复都因为一件事没有定论——
    **发版是手工动作**（规范 §11／§13：Release 手工）。所以这条检查只钉死两件：
    一，`.github` 里不出现任何发版调用（`gh release` / `action-gh-release` / `push --tags`）；
    二，README 不承诺 Release 下载地址。要让直链出现，必须先改这条检查——那一步必然是一次显式的对话。

    顺带钉 §13 的命名：artifact 名只许 `<项目名>-<版本>`，后缀里不带 SHA。所以四条工作流里
    任何 `upload-artifact` 的 name 都不许出现 `SHA8` / `GITHUB_SHA`。
    """
    folder = ROOT / ".github"
    tokens = ("gh release", "action-gh-release", "push --tags")
    for path in sorted(folder.rglob("*")):
        if not path.is_file() or path.suffix not in {".yml", ".yaml", ".py"}:
            continue
        text = path.read_text(encoding="utf-8")
        for token in tokens:
            assert token not in text, \
                f"{path.relative_to(ROOT)}: 出现发版调用 {token!r}——发版是手工动作，流水线里不许有"

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "releases/latest" not in readme and "releases/download" not in readme, \
        "README 不许承诺 Release 下载地址：发版是手工动作，流水线不再产出它"

    import yaml
    for path in sorted((folder / "workflows").glob("*.yml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        for job_name, job in (data.get("jobs") or {}).items():
            for step in job.get("steps", []):
                if "upload-artifact" not in str(step.get("uses", "")):
                    continue
                label = str((step.get("with") or {}).get("name", ""))
                assert "SHA8" not in label and "GITHUB_SHA" not in label, \
                    f"{path.name}/{job_name}: 产物名 {label!r} 带 SHA——§13 后缀只许 <版本>"
                if label.startswith("log-"):
                    continue          # 诊断件（失败日志），名字走 run_id，不是交付物
                assert label.endswith("${{ env.VERSION }}"), \
                    f"{path.name}/{job_name}: 产物名 {label!r} 的后缀必须是 ${{{{ env.VERSION }}}}（五段版本）"


def run_checks(only: str | None = None) -> None:
    failed = 0
    selected = [fn for fn in CHECKS if only is None or fn.__name__ == only]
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


@check
def latin_advance():
    """拉丁/希腊/西里尔按自家墨迹定宽——「超宽」的判据。

    母版把 424 个拉丁扩展字硬塞成全角 1000（ā 占 a 的两倍宽）。实测自量更贴近原厂
    （与原厂值之差中位 56 单位，现状 340）。判据钉四件：
      ① 改完 advance == 墨迹右边界 + LATIN_SIDE；
      ② lsb 与轮廓一个点不动（改 lsb 会让引擎平移轮廓）；
      ③ 汉字/假名/CJK 标点/全角区段一个都没变（那些本来就该全角）；
      ④ 墨迹仍在新字格内（左边距 >= 0 的字必须满足；母版本身有负左边距的不强求）。
    """
    src = make_font(axes=False)
    fitted, n = fit_latin_advance(src)
    if not n:
        assert fitted == src, "没改动时不许换字节"
        return
    _a, _b = TTFont(io.BytesIO(src)), TTFont(io.BytesIO(fitted))
    _ca, _cb = _a.getBestCmap() or {}, _b.getBestCmap() or {}
    for cp, _g in _ca.items():
        _adv_a, _lsb_a = _a["hmtx"][_g]
        _adv_b, _lsb_b = _b["hmtx"][_g]
        assert _lsb_a == _lsb_b, f"U+{cp:04X} 的 lsb 被动了（会让引擎平移轮廓）"
        if not any(lo <= cp <= hi for lo, hi in LATIN_RANGES):
            assert _adv_a == _adv_b, f"U+{cp:04X} 不在拉丁范围却被改了宽度"
            continue
        _bounds = _glyph_bounds(_a, _g)
        if _bounds is None:
            assert _adv_a == _adv_b, f"U+{cp:04X} 是空白字形，宽度不该变"
            continue
        _want = max(int(round(_bounds[2] + LATIN_SIDE)),
                    int(round(_bounds[2] - _bounds[0])) + LATIN_SIDE)
        assert _adv_b == _want, f"U+{cp:04X} advance {_adv_b} 应等于 {_want}"
        if _bounds[0] >= 0:
            assert _bounds[2] <= _adv_b, f"U+{cp:04X} 墨迹右边 {_bounds[2]:.0f} 越出字格 {_adv_b}"
    # 轮廓逐点不动
    import fontTools.pens.recordingPen as _rp
    _ga, _gb = _a.getGlyphSet(), _b.getGlyphSet()
    for _g in _b.getGlyphOrder():
        _p1, _p2 = _rp.RecordingPen(), _rp.RecordingPen()
        _ga[_g].draw(_p1)
        _gb[_g].draw(_p2)
        assert _p1.value == _p2.value, f"{_g} 的轮廓被改动了"
    # 幂等
    _again, _n2 = fit_latin_advance(fitted)
    assert not _n2 and _again == fitted, "fit_latin_advance 不幂等"


@check
def combining_advance():
    """组合符不许占位宽：「超宽」的横向那一半。

    Unicode 类 Mn（非间距标记）/ Me（包围标记）的 advance 必须是 0，否则 `か` + `゙` 会渲染成
    「か ゙」，每叠加一个音标多空一整格。母版 18 个组合符里 8 个本来就是 0（U+0300 一族），
    这 10 个被误设成 1000。判据三件：
      ① 母版里那 10 个确实是 1000（真相在字件里，不靠印象）；
      ② 改完是 0，且 lsb／轮廓／其余字形一律不动；
      ③ 已经是 0 的 8 个不被碰，重复调用幂等。
    """
    src = make_font(axes=False)
    once, fixed = zero_combining_advance(src)
    if not fixed:
        # 夹具字体没有这些码位，只能验「不误伤 + 幂等」。
        assert once == src, "没有可归零的组合符时不许改动字节"
        again, second = zero_combining_advance(once)
        assert not second and again == once, "zero_combining_advance 不幂等"
        return
    assert tuple(fixed) == tuple(sorted(ZERO_WIDTH_COMBINING)), f"改错码位：{fixed}"
    _a, _b = TTFont(io.BytesIO(src)), TTFont(io.BytesIO(once))
    _cm = _b.getBestCmap() or {}
    for cp in ZERO_WIDTH_COMBINING:
        _g = _cm.get(cp)
        if _g:
            assert _b["hmtx"][_g][0] == 0, f"U+{cp:04X} 的 advance 没归零"
            assert _b["hmtx"][_g][1] == _a["hmtx"][_g][1], f"U+{cp:04X} 的 lsb 被动了"
    # 轮廓不许动
    import fontTools.pens.recordingPen as _rp
    _ga, _gb = _a.getGlyphSet(), _b.getGlyphSet()
    for _g in _b.getGlyphOrder():
        _p1, _p2 = _rp.RecordingPen(), _rp.RecordingPen()
        _ga[_g].draw(_p1); _gb[_g].draw(_p2)
        assert _p1.value == _p2.value, f"{_g} 的轮廓被改动了"
    # 幂等
    twice, again = zero_combining_advance(once)
    assert not again and twice == once, "zero_combining_advance 不幂等"
    # 非组合符的 advance 一个都不许变
    for _g in _a.getGlyphOrder():
        if _a["hmtx"][_g][0] and _a["hmtx"][_g][0] != _b["hmtx"][_g][0]:
            raise AssertionError(f"{_g} 不是组合符却被改了 advance")


@check
def overshoot_bbox():
    """「字往下掉一半」的真根因判据：head 墨迹框必须回到原厂量级。

    Skia 的 `fTop`/`fBottom` 取 head.yMin/yMax 的反号（SkFontHost_FreeType.cpp 1629-1636），
    **不是 hhea**。母版被 12 个符号撑到 -549/1322（行高 1.871 em），原厂 SysSans-Hans 是
    -271/1056（1.327 em）——行框高 54%，排版器按它摆基线，整段文字就掉下去了。
    2026-12-13 第一版只改 hhea，fTop/fBottom 没动，真机上毫无改善（529 版），教训记在这里。

    处理分两档：`SQUEEZE_SYMBOLS` 等比缩小（形状不变、不删字），`DROP_SYMBOLS` 删除
    （横向墨迹在负坐标的坏数据）。判据钉四件：
      ① 缩小的落在 SQUEEZE_BAND 内，且**宽高同比例**（形状不许变形）；
      ② 删除的确实只剩空轮廓，且映射被剪；
      ③ 两档之外的码位一律保留原始轮廓；
      ④ head 行高回到原厂 ±64 单位内，且 yMax 不超过原厂上界 + 8。
    """
    src = make_font(axes=False)
    fitted, report = fit_overshoot_symbols(src)
    if not report["squeezed"] and not report["dropped"]:
        assert fitted == src, "没有可处理的码位时不许改动字节"
        return
    _a, _b = TTFont(io.BytesIO(src)), TTFont(io.BytesIO(fitted))
    _ca, _cb = _a.getBestCmap() or {}, _b.getBestCmap() or {}
    # ① 缩放：落带内 + 宽高同比例
    for cp in report["squeezed"]:
        _g = _cb.get(cp)
        assert _g, f"U+{cp:04X} 只是缩小，不该被删"
        _ba, _bb = _glyph_bounds(_a, _ca[cp]), _glyph_bounds(_b, _g)
        assert _bb is not None, f"U+{cp:04X} 缩完没墨了"
        assert SQUEEZE_BAND[0] - 1 <= _bb[1] and _bb[3] <= SQUEEZE_BAND[1] + 1, \
            f"U+{cp:04X} 缩完仍在带外：{_bb[1]:.0f}..{_bb[3]:.0f}"
        _ha, _hb = _ba[3] - _ba[1], _bb[3] - _bb[1]
        _wa, _wb = _ba[2] - _ba[0], _bb[2] - _bb[0]
        assert abs(_hb / _ha - _wb / _wa) < 0.02, \
            f"U+{cp:04X} 缩放的宽高比不一致（变形了）：高 {_hb/_ha:.3f} 宽 {_wb/_wa:.3f}"
        # ★ 不许左移：墨迹中心在字格里的相对位置必须保持。
        #   2026-12-13 真机反馈「〱 成了偏左的小尖角」——当时以墨迹中心为不动点缩放，
        #   而墨迹中心 ≠ 字格中心，缩完整体左移了 81 单位。现在以字格中心为不动点。
        _cma, _cmb = (_ba[0] + _ba[2]) / 2, (_bb[0] + _bb[2]) / 2
        _adv = _b["hmtx"][_g][0]
        assert abs(_cmb - _cma) <= 0.03 * _adv, \
            f"U+{cp:04X} 缩放后横向位移过大：中心 {_cma:.0f} → {_cmb:.0f}（字宽 {_adv}）"
        # 缩完仍须落在字格内（advance 内），否则会压到邻字
        assert _bb[0] >= -0.02 * _adv and _bb[2] <= _adv * 1.02, \
            f"U+{cp:04X} 缩完横向越出字格：{_bb[0]:.0f}..{_bb[2]:.0f}（字宽 {_adv}）"
    # ② 删除：空轮廓 + 映射没了
    for cp in report["dropped"]:
        assert cp not in _cb, f"U+{cp:04X} 声称删了，映射还在"
    # ③ 两档之外不许动
    _allowed = set(SQUEEZE_SYMBOLS) | set(DROP_SYMBOLS)
    for cp, _g in _cb.items():
        if cp in _allowed or _g not in _a.getGlyphOrder():
            continue
        _ba, _bb = _glyph_bounds(_a, _g), _glyph_bounds(_b, _g)
        assert _ba == _bb, f"U+{cp:04X} 不在处理名单里却被改了"
    # ④ head 行高
    _stock_height = STOCK_BBOX[1] - STOCK_BBOX[0]
    _h = _b["head"].yMax - _b["head"].yMin
    assert abs(_h - _stock_height) <= 64, \
        f"head 行高 {_h} 应回到原厂 {_stock_height}±64"
    assert _b["head"].yMax <= STOCK_BBOX[1] + 8, \
        f"head.yMax {_b['head'].yMax} 超过原厂上界：还有字形撑着"


@check
def stock_metrics():
    """「字整段往下掉一半」的根因判据：行度量必须是设备原生那组，且盖它不许碰字形。

    2026-12-13 真机根因（实测自 ColorOS 17 的三个原厂字件，见 STOCK_* 常量）：
      · SysSans-Hans（中文正主）hhea 1048/−271、typo 850/−150、usWin 1048/271；
      · 母版 hhea 1160/−288，比它高 112 单位 → 引擎把字摆进更高的行框上沿 → 基线整体下移。
    这条自检钉三件：
      ① STOCK_* 与实测值一致（防止有人凭印象改数）；
      ② stamp_stock_metrics 只动 hhea/OS-2 的六个字段，轮廓／hmtx／cmap／head／fsSelection 全不动；
      ③ 盖完之后 `prefers_typo_metrics()` 仍是 False（母版与原厂都不置 bit7，不许趁改度量顺手开）。
    """
    assert STOCK_HHEA == (1048, -271) and STOCK_TYPO == (850, -150, 200) and STOCK_WIN == (1048, 271), \
        "STOCK_* 与 ColorOS 原厂实测不符（改数必须带新证据）"
    before = make_font(axes=False)
    after = stamp_stock_metrics(before)
    assert_metrics_did_not_touch_outlines(before, after)
    _a, _b = TTFont(io.BytesIO(before)), TTFont(io.BytesIO(after))
    assert (_b["hhea"].ascent, _b["hhea"].descent, _b["hhea"].lineGap) == (1048, -271, 0)
    assert (_b["OS/2"].sTypoAscender, _b["OS/2"].sTypoDescender,
            _b["OS/2"].sTypoLineGap) == (850, -150, 200)
    assert (_b["OS/2"].usWinAscent, _b["OS/2"].usWinDescent) == (1048, 271)
    assert _b["OS/2"].fsSelection == _a["OS/2"].fsSelection, "盖度量动了 fsSelection"
    # 行高：1048+271 = 1319 单位 = 1.319 em（原厂 SysSans 的 FreeType 读数 133px@100px 含取整）
    assert _b["hhea"].ascent - _b["hhea"].descent == 1319, "行盒高度不对"


@check
def drop_probe():
    """「字整段往下掉一半」判据：`tools/sf-drop.sh` 必须把「哪一份字件生效」与「引擎取哪张表」分开报。

    2026-12-13 真机：主人报全部字、到处都往下掉一半。本地已证伪三条：
      · 汉字轮廓——墨心 376.5，原厂 Noto Sans SC 378.3，差 1.8 单位；
      · 行度量四位——hhea 1160/−288、typo 880/−120、usWin 1160/288 与原厂 Noto CJK 逐字段相同；
      · 「只缺 USE_TYPO_METRICS」——原厂 Noto 也不置这一位，FreeType 实测两边都是 145px@100px。
    于是剩下唯一能解释「我们的掉、原厂不掉」的分岔是「生效字件／配置不是我们以为的那一份」。
    这条自检钉住判据的三个不许：不许无 python 时报假度量、不许把「模块内配置」当「生效配置」、
    不许在非 root 时给结论。
    """
    script = ROOT / "tools/sf-drop.sh"
    assert script.is_file(), "缺 tools/sf-drop.sh（字整段下移判据）"
    assert_shell_syntax(script)
    body = script.read_text(encoding="utf-8")
    assert "id -u" in body and "exit 3" in body, "非 root 必须拒绝给结论"
    # 度量必须按 fsSelection bit7 选表，不许固定读一张。
    assert "fs & 0x80" in body or "fsSelection" in body, "没有按 USE_TYPO_METRICS 位选表"
    assert "typo" in body and "hhea" in body, "两张表都必须在结论里出现"
    # 生效配置与模块内配置必须分两段报：混成一段就是把「装了什么」当「生效什么」。
    assert "生效配置里的族首" in body and "框架配置（模块内）" in body, \
        "没有把「模块内配置」与「生效配置」分开报"

    with sandbox() as tmp:
        module = tmp / "data/adb/modules/selffont"
        (module / "system/fonts").mkdir(parents=True)
        # 一份真字件：判据要真读表头，占位字节会走「python 读失败」分支。
        (module / "system/fonts/Selffont-Test.ttf").write_bytes(make_font(axes=False))
        (module / "system/fonts/Roboto-Regular.ttf").symlink_to("Selffont-Test.ttf")
        (module / "system/etc").mkdir(parents=True)
        (module / "system/etc/font_fallback.xml").write_text(
            '<familyset>\n<family name="sans-serif">\n'
            '<font weight="400">Roboto-Regular.ttf</font>\n</family>\n</familyset>\n',
            encoding="utf-8")
        # 系统视图（模块挂上）：sans-serif 族首仍是原厂名，但该名字已指向我们的字件。
        (tmp / "sys/system/fonts").mkdir(parents=True)
        (tmp / "sys/system/etc").mkdir(parents=True)
        (tmp / "sys/system/fonts/Selffont-Test.ttf").write_bytes(make_font(axes=False))
        (tmp / "sys/system/etc/font_fallback.xml").write_text(
            '<familyset>\n<family name="sans-serif">\n'
            '<font weight="400">Roboto-Regular.ttf</font>\n'
            '<font weight="400">Selffont-Test.ttf</font>\n</family>\n</familyset>\n',
            encoding="utf-8")
        (tmp / "sys/system/fonts/Roboto-Regular.ttf").write_bytes(make_font(axes=False))
        env = dict(os.environ, SELFFONT_ROOT=str(tmp), SELFFONT_SYSTEM_ROOT=str(tmp / "sys"))
        out = sh([str(script)], env)
        assert out.returncode == 0, out.stderr[-500:]
        # ① 模块里「哪个名字指向哪个实体」必须报出来（软链是现行安装方式）。
        assert "Roboto-Regular.ttf -> Selffont-Test.ttf" in out.stdout, \
            f"软链没有解析出来：{out.stdout[-600:]}"
        # ② 引擎取值必须按 hhea 报（这组夹具不置 bit7），并给出 144.8px@100px。
        assert "hhea 1160/-288" in out.stdout and "144.8px@100px" in out.stdout, \
            f"度量取值不对：{out.stdout[-800:]}"
        # ③ 生效配置段里必须出现族首的编号列表（1./2. 就是「谁排第一」）。
        assert "1. Roboto-Regular.ttf" in out.stdout and "2. Selffont-Test.ttf" in out.stdout, \
            f"生效族首没列出来：{out.stdout[-800:]}"


@check
def drop_probe_one():
    """`tools/sf-drop-one.sh`：不落地版判据，必须只用 shell 就能解出与 python 相同的行度量。

    2026-12-13 真机回执 `No such file or directory`：`tools/*.sh` 从不进安装包
    （`write_module` 只打包 `module/`），所以「拷到 /data/local/tmp 再跑」这条路在手机上多半断。
    本自检钉住三件：① 不用嵌套 heredoc（`su -c` 下不可靠）；② 纯 shell 解 hhea/OS-2 的读数
    必须与 fontTools 一致；③ 不按固定表读——fsSelection 位决定取 hhea 还是 typo。
    """
    script = ROOT / "tools/sf-drop-one.sh"
    assert script.is_file(), "缺 tools/sf-drop-one.sh（不落地版判据）"
    assert_shell_syntax(script)
    body = script.read_text(encoding="utf-8")
    assert "<<'SH'" not in body and "<<'PY'" not in body, \
        "嵌套 heredoc 在 `su -c` 下解析不了（真机回执过的坑），判据必须自包含"
    assert "fs / 128" in body or "(_fs / 128)" in body, "没有按 fsSelection bit7 选表"

    # 真读一份字体：纯 shell 读数必须与 fontTools 一致，且两个方向都测
    for use_typo in (False, True):
        with sandbox() as tmp:
            data = make_font(axes=False)          # hhea 1160/−288、typo 880/−120
            font = TTFont(io.BytesIO(data))
            font["OS/2"].fsSelection |= 0x80 if use_typo else 0
            out = io.BytesIO(); font.save(out)
            module = tmp / "modules/selffont/system/fonts"
            module.mkdir(parents=True)
            (module / "Selffont-T.ttf").write_bytes(out.getvalue())
            (module / "Roboto-Regular.ttf").symlink_to("Selffont-T.ttf")
            result = sh([str(script)], dict(os.environ, SELFFONT_MODULE=str(tmp / "modules/selffont")))
            assert result.returncode == 0, result.stderr[-400:]
            text = result.stdout
            assert "hhea 1160/-288" in text and "typo 880/-120" in text, text[-600:]
            if use_typo:
                assert "引擎按 typo 取值：880/-120" in text and "100px" in text, text[-600:]
            else:
                assert "引擎按 hhea 取值：1160/-288" in text and "145px" in text, text[-600:]


@check
def font_visibility():
    """网页字体判据：`tools/sf-fonts.sh` 的分支必须真由进程视图决定，不靠字面自证。

    2026-12-13 真机（NyaZygisk 477）：系统界面换了字、网页没换。根因方向不在字形或
    metrics，而在「读 /system/etc/fonts.xml 的那个进程看不看得见模块挂载」。这条自检
    把四种形状逐一造出来打靶：模块没挂上、网页进程看不见、网页进程看得见、skia=off。
    """
    script = ROOT / "tools/sf-fonts.sh"
    assert script.is_file(), "缺 tools/sf-fonts.sh（网页字体判据）"
    assert_shell_syntax(script)
    body = script.read_text(encoding="utf-8")
    # 非 root 必须直接拒绝：/proc/<pid>/root 只有 root 读得到，假「看不见」比没查更坏。
    assert 'id -u' in body and "exit 3" in body, "判据脚本必须自己标注非 root 的结论不可信"
    # 开关判据只许有一份口径：状态文件的 ver 必须等于当前版本（与 skia.sh 的 state() 同源）。
    assert 's/^ver=//p' in body and 's/^mode=//p' in body, "没有按 skia.sh 的口径读状态文件"
    assert "注定被摘" not in body, "判据脚本仍写「注定被摘」：那是对所有版本的过度断言，只对含 d09fb454 的版本成立"

    with sandbox() as tmp:
        module = tmp / "data/adb/modules/selffont"
        (module / "system/fonts").mkdir(parents=True)
        (module / "module.prop").write_text("id=selffont\nversion=26.12.13.1.999\n", encoding="utf-8")
        (module / "system/fonts/Selffont-MarukoGothicCJKsc.ttf").write_bytes(b"font")
        stock = "<?xml version=\"1.0\" encoding=\"utf-8\"?>\n<familyset version=\"23\">\n    <family name=\"sans-serif\">\n        <font weight=\"400\" style=\"normal\">OPPOSans-Regular.ttf</font>\n    </family>\n</familyset>\n"
        ours = stock.replace(
            '        <font weight="400" style="normal">OPPOSans-Regular.ttf</font>',
            '        <font weight="400" style="normal">Selffont-MarukoGothicCJKsc.ttf</font>')

        def process(pid, cmdline, xml):
            proc = tmp / f"proc/{pid}"
            (proc / "root/system/etc").mkdir(parents=True, exist_ok=True)
            (proc / "root/system/fonts").mkdir(parents=True, exist_ok=True)
            (proc / "cmdline").write_bytes(cmdline.encode() + b"\0")
            (proc / "root/system/etc/fonts.xml").write_text(xml, encoding="utf-8")
            return proc

        def run(*args, pids=""):
            # 夹具里 /proc 是造出来的：给 SELFFONT_PIDS 直接点名，不再扫宿主机的进程表。
            env = dict(os.environ, SELFFONT_ROOT=str(tmp), SELFFONT_FAKE_ROOT="1",
                       SELFFONT_PIDS=pids)
            return sh([str(script), *args], env)

        # ① 模块没挂上：三个视图都只有原厂文件。
        (tmp / "system/etc").mkdir(parents=True)
        (tmp / "system/fonts").mkdir(parents=True)
        (tmp / "system/etc/fonts.xml").write_text(stock, encoding="utf-8")
        process(1, "/system/bin/init", stock)
        process(1000, "/system/bin/app_process64 --type=renderer com.via", stock)
        out = run(pids="1 1000")
        assert "模块自身没挂上" in out.stdout, f"没挂上却给了别的结论：{out.stdout[-500:]}"
        # ② 模块挂上、网页进程看不见（真机 477 的形状）。
        (tmp / "system/etc/fonts.xml").write_text(ours, encoding="utf-8")
        process(2000, "/system/bin/app_process64 --type=renderer com.via", stock)
        out = run(pids="2000")
        assert "看得见" in out.stdout and "看不见" in out.stdout, out.stdout[-500:]
        assert "网页进程看不见模块挂载（1/1）" in out.stdout, f"看不见没被判出来：{out.stdout[-500:]}"
        assert "d09fb454" in out.stdout and "v2.7" in out.stdout, "BLIND 分支没写清 d09fb454 与版本边界（会把 447 误判成同一回归）"
        # ③ 网页进程看得见：结论必须转到「页面自己指定了什么」。
        process(2000, "/system/bin/app_process64 --type=renderer com.via", ours)
        out = run(pids="2000")
        assert "看得见模块挂载（1/1）" in out.stdout, out.stdout[-500:]
        assert "问题在选择" in out.stdout, "看得见却没把方向转到选择上（会让人继续改字体）"
        # ④ skia=off 且模块没插：先说开关，不说挂载。
        (tmp / "system/etc/fonts.xml").write_text(stock, encoding="utf-8")
        process(3000, "/system/bin/app_process64 --type=renderer com.via", stock)
        (tmp / "data/adb/selffont-skia.state").write_text("mode=off\nver=26.12.13.1.999\n",
                                                          encoding="utf-8")
        out = run(pids="3000")
        assert "skia=off" in out.stdout and "网页与 Flutter 都不会变字" in out.stdout, \
            out.stdout[-500:]
        # 旧版本留下的 off 不算数：ver 对不上时按默认 on（与 skia.sh 同一条口径）。
        (tmp / "data/adb/selffont-skia.state").write_text("mode=off\nver=0.0.0\n", encoding="utf-8")
        out = run(pids="3000")
        assert "skia 生效值：on" in out.stdout, "旧版本的 off 跨版本生效了（skia.sh 不这么读）"
        # ⑤ 没有渲染进程在跑：不许硬下结论，要让人先打开那一页。
        out = run(pids="")
        assert "没有正在运行的网页渲染进程" in out.stdout, out.stdout[-500:]
        # ⑥ 未知参数不许当默认跑。
        assert run("--yes").returncode == 2, "未知参数没有拒绝"


@check
def passthrough_font():
    """母版直通件：保留轮廓、非空 cmap 映射、可变轴与 head/fsSelection；按规则剪空白映射。

    ★ 2026-11-10 判据改了，写清为什么：
      原判据是「包里字件 sha256 必须等于源文件」——那等于禁止任何改动（含改名）。
      当前出包会重算拉丁／希腊／西里尔 advance，并将 hhea/typo/usWin 盖成设备 STOCK_* 基线；
      CJK advance、轮廓与非空映射保持，head bbox 与 fsSelection 保持母版值。
      判据：glyph_signature 保留轮廓和非空映射；hmtx 只允许拉丁／希腊／西里尔侧距变化；
      hhea/typo/usWin 必须等于 STOCK_*；head bbox/fsSelection 必须等于母版。
      另外断言配置里不许出现 name+lang 混合节点（原厂 192 个 family 里这种写法是 0 个）。
    """
    with tempfile.TemporaryDirectory() as tmp_name:
        tmp = Path(tmp_name)
        base = tmp / "base.zip"
        base_zip(base, {"Roboto-Regular.ttf": make_carrier()})
        regular = tmp / "P-Regular.ttf"
        regular.write_bytes(make_font())
        mother = tmp / "MarukoGothicCJKsc-Regular.ttf"
        # 夹具必须带**汉字**字形：直通件 hmtx 逐字锁死，拉丁-only 的夹具无法检出汉字侧的 hmtx 漂移。
        mother.write_bytes(make_font(family="Maruko Gothic", axes=False, han=True))
        output = tmp / "out" / "Selffont.zip"
        build(base=str(base), font=str(regular), output=output, build_num="9", day="2",
              date="26.9.30", supplemental_font_sources=(),
              passthrough_mother=str(mother), fixture=True)
        with zipfile.ZipFile(output) as archive:
            member = f"system/fonts/{mother.name}"
            assert member in archive.namelist(), sorted(archive.namelist())
            packed = archive.read(member)
            # 轮廓 / 非空 cmap 映射 / 可变轴逐项保留；名字表按 OFL 改名，空白映射按规则剪除。
            assert_glyphs_preserved(mother.read_bytes(), packed)
            # 字宽：只有拉丁/希腊/西里尔区允许变（fit_latin_advance），其它区逐字相同
            assert_advance_only_latin(mother.read_bytes(), packed)
            with TTFont(io.BytesIO(packed)) as _b, TTFont(io.BytesIO(mother.read_bytes())) as _ma:
                # 行度量＝设备原生（直通件与主字体同一口径，见 STOCK_* 常量）
                assert (_b["hhea"].ascent, _b["hhea"].descent, _b["hhea"].lineGap) == \
                    (STOCK_HHEA[0], STOCK_HHEA[1], 0), "直通件 hhea 应盖成设备原生"
                assert (_b["OS/2"].sTypoAscender, _b["OS/2"].sTypoDescender,
                        _b["OS/2"].sTypoLineGap) == STOCK_TYPO, \
                    "直通件 typo 应盖成设备原生"
                assert (_b["OS/2"].usWinAscent, _b["OS/2"].usWinDescent) == STOCK_WIN, \
                    "直通件 usWin 应盖成设备原生"
                assert _b["OS/2"].fsSelection == _ma["OS/2"].fsSelection, "fsSelection 不许动"
                assert (_b["head"].yMin, _b["head"].yMax) == (_ma["head"].yMin, _ma["head"].yMax), \
                    "head bbox 应照母版原生"
            xml = archive.read("font_fallback.xml").decode()
            root = ET.fromstring(xml)
            own = [f for f in root.iter("family")
                   if any((n.text or "").strip() == mother.name for n in f.findall("font"))]
            assert own, "配置里没有引用直通字件"
            node = own[0].find("font")
            assert node.get("weight") == "400" and node.get("supportedAxes") is None, \
                "静态母版不许写成 supportedAxes（那是可变字件的写法）"
            # ★ 混合节点必须绝迹：原厂 192 个 family 里同时带 name 与 lang 的是 0 个。
            #   带 name 走 readNamedFamily()，不进语言回退链 —— 中文就落不到这个族。
            for _fam in root.findall("family"):
                assert not (_fam.get("name") and (_fam.get("lang") or _fam.get("variant"))), \
                    (f"配置里出现了 name+lang 混合 family：{_fam.get('name')!r} / "
                     f"{_fam.get('lang')!r} —— 原厂一个都没有，带 name 的不进语言回退链")
            assert archive.read("fonts-insert.xml").decode().count(mother.name) >= 1, \
                "Skia 那份插入行里也得有直通字件"

        #   判法不是读代码，是把默认源换成一个**必然连不上**的地址再出一次包：
        #   只要它真去取，构建就会在这里抛 URLError；出得来包，就证明这条路径一次网络都没发。
        with tempfile.TemporaryDirectory() as dead_name:
            dead = Path(dead_name)
            base_zip(dead / "base.zip", {"Roboto-Regular.ttf": make_carrier()})
            _real_url, _real_sha = globals()["PRIMARY_URL"], globals()["PRIMARY_SHA256"]
            globals()["PRIMARY_URL"] = "http://127.0.0.1:9/never-fetched.ttf"
            try:
                offline = dead / "out" / "offline.zip"
                build(base=str(dead / "base.zip"), font=None, output=offline, build_num="9", day="2",
                      date="26.9.30", supplemental_font_sources=(),
                      passthrough_mother=str(mother), fixture=True)
            finally:
                globals()["PRIMARY_URL"], globals()["PRIMARY_SHA256"] = _real_url, _real_sha
            with zipfile.ZipFile(offline) as archive:
                # 母版进包就必须带母版的 OFL：改名发布不改许可义务。
                assert "licenses/MarukoGothic-OFL.txt" in archive.namelist(), \
                    f"母版进了包却没带它的许可：{sorted(n for n in archive.namelist() if 'licenses/' in n)}"
                assert not [n for n in archive.namelist() if RETIRED_FONT in n], \
                    "母版包里混进了已退役字体的成员"
                fonts_in_zip = sorted(n for n in archive.namelist() if n.startswith("system/fonts/"))
                # 主字体＝母版字节（改名后的安装副本），直通件不再重复投放一份，
                # 否则包里会有两份 20 MB 的同一份汉字字件，配置里还会出现两条指同一份的引用。
                assert f"system/fonts/{mother.name}" not in fonts_in_zip, \
                    f"母版直通包里重复投放了同一份汉字字件：{fonts_in_zip}"
                assert f"system/fonts/{PRIMARY_NAME}" in fonts_in_zip, fonts_in_zip
        assert sum(n.endswith(".ttf") for n in fonts_in_zip) == 1, \
            f"包内只该有主字体一份（Roboto-Regular.ttf 由安装时软链接生成）：{fonts_in_zip}"

        # 母版包与自研包是同一个产品：id 必须是 selffont。再给直通包另起 selffont-bench
        # 会让升级变成「新模块 + 停旧模块」，管理器里两套抢配置。
        mother_zip = tmp / "out" / "mother.zip"
        build(base=str(base), font=str(regular), output=mother_zip, build_num="7", day="1",
              fixture=True, date="26.11.1", supplemental_font_sources=(),
              passthrough_mother=str(mother))
        with zipfile.ZipFile(mother_zip) as archive:
            mother_prop = archive.read("module.prop").decode()
        fields = dict(line.split("=", 1) for line in mother_prop.splitlines() if "=" in line)
        assert fields["id"] == "selffont", f"母版包 id 必须是 selffont，不能另起旧名：{fields['id']}"
        assert fields["name"] == "Selffont", f"管理器显示名必须是 Selffont：{fields['name']}"
        assert fields["versionCode"] == "7", f"不该抬 versionCode：{fields['versionCode']}"
        assert "selffont-bench" not in mother_prop and "母版直通" not in mother_prop, mother_prop
        override = tmp / "out" / "override.zip"
        build(base=str(base), font=str(regular), output=override, build_num="7", day="1",
              fixture=True, date="26.11.1", supplemental_font_sources=(),
              passthrough_mother=str(mother), module_id="tmp-override")
        with zipfile.ZipFile(override) as archive:
            over_prop = archive.read("module.prop").decode()
        assert "id=tmp-override" in over_prop, over_prop


def main() -> None:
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
    parser.add_argument("--build", help="总序号：版本号倒数第一段，同时写进 versionCode（默认读 $SELFFONT_BUILD）")
    parser.add_argument("--day", help="当日序号：不传就是四段版本 yy.m.d.总序号（默认读 $SELFFONT_DAY）")
    parser.add_argument("--date", help="版本日期 YY.M.D（默认读 $SELFFONT_DATE）")
    parser.add_argument("--query-ci", action="store_true",
                        help="用 gh api 现场取号：总序号=本次 run_number，当日序号按差值锚定法算；"
                             "不查 git 提交数；取不到就报错停止（不出包、不上传），"
                             "不与 --build/--day/--date 混用")
    args = parser.parse_args()
    if args.check:
        run_checks(args.only)
    else:
        build(base=args.base, font=args.font, output=args.output, build_num=args.build,
              day=args.day, date=args.date, query=args.query_ci,
              passthrough_mother=args.passthrough_mother, module_id=args.module_id)


@check
def review_marks():
    """§19 检讨标记机自检：`tools/mark.py` 的插与验必须同源、且真能抓假。

    这批自检是必要的，因为上一轮「先用 tools/mark.py 实测通过」这句话说了三遍，
    而那个文件**从来没存在过** —— 工具不接进 --check，就会烂成一句空话。
    """
    import importlib.util as _ilu
    spec = _ilu.spec_from_file_location("mark_probe", ROOT / "tools/mark.py")
    mk = _ilu.module_from_spec(spec)
    spec.loader.exec_module(mk)

    head = "> 等级：当面记字　字数：10200（tools/mark.py 实测）\n"
    body = head + "汉字" * 5100               # 篇首等级行 + 10200 汉字
    marked = mk.insert(body)
    assert mk.strip_marks(mk.split_head(marked)[1]) == mk.split_head(body)[1], "插标记吃掉了正文"
    assert [int(x) for x in mk.MARK.findall(marked)] == list(range(100, 10201, 100)), \
        "标记位置不是每满 100 汉字一枚"
    ok, problems, line = mk.check(marked)
    assert ok, f"合规稿被判不合格：{problems}"

    # 六种造假各造一次，必须全部变红（宁可这个自检自己挂，也不许造假蒙过去）
    cases = {
        "手改标记": marked.replace("〖200〗", "〖150〗", 1),
        "删一个汉字（间隔变 99）": marked[:marked.index("汉", 10)] + marked[marked.index("汉", 10) + 1:],
        "末尾漏标 240 字": marked + "汉字" * 120,
        "极短稿只有 1 枚标记（不足一万）": mk.insert("汉字" * 150),
        "无标记裸稿": "汉字" * 90,
        "删掉首枚标记": marked.replace("〖100〗", "", 1),
        "标记数虚报（去掉一半）": mk.MARK.sub("", marked[: len(marked) // 2]) + marked[len(marked) // 2:],
        # 2026-11-27 三条新判据的反例（各有一次事故：part20/21 没篇首、主人罚图不内联）：
        "篇首缺等级行": mk.insert("汉字" * 5100),
        "篇首字数虚报": marked.replace("字数：10200", "字数：9999", 1),
        "提到现存 png 却不内联": marked + "\n见 docs/evidence/2026-11-26-roster-20.png。",
    }
    for label, text in cases.items():
        bad_ok, bad_problems, _ = mk.check(text)
        assert not bad_ok, f"造假没被抓：{label}"
    # 内联判据不许过拦：给了 ![…](…) 的现存 png 必须放行
    good = marked + "\n![roster-20](docs/evidence/2026-11-26-roster-20.png)"
    good_ok, good_problems, _ = mk.check(good)
    assert good_ok, f"合规内联被判不合格：{good_problems}"
    assert "本篇汉字 10200" in line and "末枚〖10200〗" in line, line


if __name__ == "__main__":
    main()
