#!/usr/bin/env python3
"""日志脱敏：把隐私字段抹成占位符，保留排障真正需要的那几行。

为什么要有这个文件：2026-12-14 主人要往 NyaZygisk 提 issue，必须附日志
（没有日志附件会被自动关闭），但整份 bugreport 里有大量与本问题无关的私人信息
（设备序列号、账户、已装应用清单、网络标识）。**整份交上去是过度披露，
不交又提不了 issue**，所以要在中间加一道过滤。

设计口径：**只抹值、不抹行**。行数、行序、时间戳、模块名、内核版本、
挂载点、SELinux 状态一律保留——那些是维护者判断问题所需的，且不涉及隐私。
被抹掉的只有「能指认到具体这台设备或这个人」的字段。

用法（手机上：脚本在 /data/local/tmp/，文件一律放 Download，别丢进 Termux 家目录，
家目录是要清掉的地方）：
    python3 /data/local/tmp/sanitize_log.py /sdcard/Download/log.zip --dry-run
    python3 /data/local/tmp/sanitize_log.py /sdcard/Download/log.zip -o /sdcard/Download/log-clean.zip

    # KernelSU 管理器「发送日志 → 保存」导出的是 .tar.gz，不是 zip：
    python3 /data/local/tmp/sanitize_log.py /sdcard/Download/KernelSU_bugreport_*.tar.gz --dry-run
    python3 /data/local/tmp/sanitize_log.py /sdcard/Download/KernelSU_bugreport_*.tar.gz -o /sdcard/Download/ksu-clean.tar.gz

输入可以是单个文本日志、一个 .zip、一个 .tar.gz／.tgz（KSU 管理器「保存日志」导出的就是它）、
或一个目录。不给 -o 时输出到 <输入名>.sanitized.<原扩展名>，仍与输入同目录。

★ 不认识的后缀一律**报错退出 2**，绝不静默原样拷过去：
   2026-12-14 实测过这件事——KernelSU 管理器导出的是
   `KernelSU_bugreport_2026-12-14_10_30.tar.gz`（见 manager 的 LogEvent.kt
   `getBugreportFile()`），早先的版本只认 `.zip`，喂它 `.tar.gz` 时走了
   「单文件」分支、`.gz` 不在文本后缀表里、于是原样写出还打印
   「（没有需要抹的字段）」退出 0 —— 用的人以为脱敏过了，其实序列号、
   账号、已装应用清单全在。**静默放行比报错危险得多。**

`/sdcard/Download` 与 `/storage/emulated/0/Download` 是同一个地方，写哪个都行。
先跑 `--dry-run` 看一眼「会抹掉什么」，确认后再实跑。

━━ 2026-12-14 第二轮复核（同一份真日志，逐项扫残留后又补的）━━
① IPv6 正则改「8 段全式 或 含 :::」，并跳过纯数字短组。老正则
   `(?:[0-9A-Fa-f]{1,4}:){2,7}...` 把**时间戳** `18:57:22` 也当 IPv6 吃了
   （logcat 37,534 行、dmesg 11,920 行变成 `12-14 <IPv6>.925`），压缩写法
   `2409:8057:2000::8` 又只替掉前半截，留下 `<IPv6>::8`。
② chipid / UFS 序列号 / UFS 型号 / 面板序列号 / `SerialNum:` 都不叫 serialno，
   老规则认不出：实测 props.txt、boot_config.txt、pl_lk、kernel_boot.log 里
   原样留着。各加一条 KEYED。
③ 包名：老正则要「前缀 + 至少两段」（`com.tencent.mobileqq`），两段包名
   （`mark.via`、`com.discord`）与**被日志列宽截断的尾巴**（`weishu.kernelsu`、
   `nt.mobileqq`）、带 `_uid` 后缀的（`fork.risin42.nagramx_10323`）、下划线
   包着的（`beacon_db_com.tencent.mobileqq`）全漏。现在从输入自带的
   `packages.txt` 学一份「已装第三方包名表」，再用它按整词/后缀/前缀/尾数字/
   下划线切分判定，见到就换成 `<PKG>`（系统包照旧保留）。
④ 二进制（`.pb`、`.bin`、allowlist.bin、无后缀 protobuf）不再原样送出：
   只做**包名**字节替换（学到的名单 + 静态正则），别的字节不动。
   `*.dat.gz` 这类 gzip 过的二进制也一样解压→抹包名→压回；内容没变就不重压。

退出码：0 正常；1 输入不存在；2 读不了的格式。
"""
from __future__ import annotations

import argparse
import gzip
import io
import re
import sys
import tarfile
import zipfile
from pathlib import Path

# ───────────────────────── 保留名单 ─────────────────────────
# 系统包名保留：维护者要看 WebView 是哪一版，而系统包名不透露用户装了什么。
KEEP_PKG = (
    "android",
    "com.android.",
    "com.google.android.",
    "com.google.android.webview",
    "com.google.android.trichromelibrary",
    "com.termux",
)

# 只在「这一行出现了关键词」时才抹的字段：脱离上下文容易误伤（比如 16 位纯数字
# 可能是时间戳 20261214153000），所以先认关键词再认值。
KEYED = (
    # (标签, 正则, 替换)——标签是给人看的，计数报表直接用
    ("序列号",
     re.compile(r"(serialno|serial_no|ro\.serial|boot\.serial|device_serial)\s*[=:]\s*(\S+)", re.I),
     r"\1=<SERIAL>"),
    ("IMEI/IMSI/ICCID",
     re.compile(r"\b(imei|meid|imsi|iccid)\d*\s*[=:]\s*(\S+)", re.I), r"\1=<ID>"),
    ("android_id",
     re.compile(r"(android_id|gsf_id|advertising_id)\s*[=:]\s*(\S+)", re.I), r"\1=<ANDROID_ID>"),
    ("WiFi 名字",
     re.compile(r"(ssid|wifi_name|network_ssid)\s*[=:]\s*(\S+)", re.I), r"\1=<SSID>"),
    ("口令/密钥",
     re.compile(r"(token|secret|password|passwd|api[_-]?key|apikey|auth[_-]?token)\s*[=:]\s*(\S+)", re.I),
     r"\1=<SECRET>"),
    # 蓝牙名字常带空格（「Galaxy Buds」），\S+ 只吃掉第一段，实测留下「 Buds」。
    # 该字段在 Android 日志里独占一行，所以抹到行尾是安全的。
    ("蓝牙名字",
     re.compile(r"(bluetooth_name|bt_name)\s*[=:]\s*(.+)$", re.I | re.M), r"\1=<BT_NAME>"),
    # ★ 2026-12-14 真实 bug：`props.txt`（KernelSU bugreport 里的那份）每行是
    #   `[键]: [值]` 两个方括号，键名与冒号之间隔着一个 `]`，所以上面那套
    #   `key\s*[=:]\s*value` 一条都命中不了。实测把整份 bugreport 脱敏后，
    #   `[ro.boot.serialno]: [3B656S00AUG00000]` 等 5 行**原样留在输出里**。
    #   下面这组就是为这种格式写的：键含关键词、值在方括号里。
    ("prop 序列号",
     re.compile(r"^(\[[^\]]*serial[^\]]*\]\s*:\s*)\[[^\]]*\]", re.I | re.M), r"\1[<SERIAL>]"),
    ("prop IMEI/ICCID",
     re.compile(r"^(\[[^\]]*(?:imei|meid|imsi|iccid)[^\]]*\]\s*:\s*)\[[^\]]*\]", re.I | re.M),
     r"\1[<ID>]"),
    ("prop android_id",
     re.compile(r"^(\[[^\]]*(?:android_id|gsf_id|advertising_id)[^\]]*\]\s*:\s*)\[[^\]]*\]",
                re.I | re.M), r"\1[<ANDROID_ID>]"),
    ("prop WiFi 名字",
     re.compile(r"^(\[[^\]]*(?:ssid|wifi_name)[^\]]*\]\s*:\s*)\[[^\]]*\]", re.I | re.M),
     r"\1[<SSID>]"),
    ("prop 蓝牙名字",
     re.compile(r"^(\[[^\]]*bluetooth_name[^\]]*\]\s*:\s*)\[[^\]]*\]", re.I | re.M),
     r"\1[<BT_NAME>]"),
    ("prop 口令/密钥",
     re.compile(r"^(\[[^\]]*(?:token|secret|password|passwd|api[_-]?key)[^\]]*\]\s*:\s*)\[[^\]]*\]",
                re.I | re.M), r"\1[<SECRET>]"),
    ("prop 设备标识 guid",
     re.compile(r"^(\[[^\]]*(?:wifi\.guid|\.guid)[^\]]*\]\s*:\s*)\[[^\]]*\]", re.I | re.M),
     r"\1[<GUID>]"),
    # ★ 2026-12-14 第二轮复核（同一份真日志）：chipid / UFS 序列号 / 面板序列号
    #   不叫 serialno，上面一条也认不出——实测脱敏后的 props.txt、boot_config.txt、
    #   pl_lk、kernel_boot.log 里原样留着它们的值。
    ("prop chipid",
     re.compile(r"^(\[[^\]]*chipid[^\]]*\]\s*:\s*)\[[^\]]*\]", re.I | re.M), r"\1[<CHIPID>]"),
    ("androidboot chipid",
     re.compile(r"(androidboot\.chipid\s*=\s*)\"?[^\"\s,]+\"?"), r'\1"<CHIPID>"'),
    ("UFS 序列号",
     re.compile(r"(ufs[ _]serial(?:\s+number)?\s*[:=]\s*)(\S+)", re.I), r"\1<UFS_SERIAL>"),
    ("UFS 型号 id",
     re.compile(r"(ufs[ _]id\s*[:=]\s*)(\S+)", re.I), r"\1<UFS_ID>"),
    ("面板序列号",
     re.compile(r"(panel serial number\s*[:=]?\s*)([0-9A-Za-z]{6,})", re.I), r"\1<PANEL_SERIAL>"),
    ("SerialNum 值",
     re.compile(r"(\bSerialNum\s*[:=]\s*)(\S+)"), r"\1<CHIPID>"),
    ("存储颗粒型号",
     re.compile(r"\b(MICRON|SAMSUNG|SKHYNIX|KIOXIA|YMTC|WDC)([- ]+)([A-Z0-9]{8,})\b"),
     r"\1\2<UFS_ID>"),
    ("model 后的存储型号",
     re.compile(r"(\bmodel\s+)(MT[0-9A-Z]{8,})\b"), r"\1<UFS_ID>"),
    # 还有 bootstrap 的 `androidboot.serialno = "..."` 这种（boot_config.txt）
    ("androidboot 序列号",
     re.compile(r"(androidboot[.\w]*serial\w*\s*=\s*)\"?[^\"\s]+\"?"), r'\1"<SERIAL>"'),
    # ★ 2026-12-14：init 的报错行把序列号放在单引号里，`serialno' to 'XXXX'` ——
    #   `key=value` 规则匹配不到它。实测「脱敏后」的 bootlog/dmesg.log 里
    #   这一行仍在：`init: Init cannot set 'ro.boot.serialno' to '3B...'`。
    ("init 报错里的序列号",
     re.compile(r"(serialno'\s+to\s+')([^']+)(')", re.I), r"\1<SERIAL>\3"),
    ("init 报错里的 IMEI",
     re.compile(r"((?:imei|meid|imsi|iccid)'\s+to\s+')([^']+)(')", re.I), r"\1<ID>\3"),
)

# IPv6：**只认 8 段全式或含 `::` 的写法**。老正则 `(?:[0-9A-Fa-f]{1,4}:){2,7}...`
# 把时间戳 `18:57:22` 也吃了（logcat 37,534 行 / dmesg 11,920 行变成
# `12-14 <IPv6>.925`），压缩写法 `2409:8057:2000::8` 又只替到前半截、
# 留下 `<IPv6>::8`。判定在 `_sub_ipv6()` 里做（纯数字短组跳过）。
IPV6_RE = re.compile(
    r"(?<![0-9A-Za-z_:])"
    r"(?:(?:[0-9A-Fa-f]{1,4}:){7}[0-9A-Fa-f]{1,4}"
    r"|(?:[0-9A-Fa-f]{1,4}:){1,7}:(?:[0-9A-Fa-f]{1,4}(?::[0-9A-Fa-f]{1,4})*)?"
    r"|::(?:[0-9A-Fa-f]{1,4}(?::[0-9A-Fa-f]{1,4})*)?)"
    r"(?![0-9A-Za-z_:])")


def _sub_ipv6(text: str) -> tuple[str, int]:
    hits = 0

    def sub(m: re.Match) -> str:
        nonlocal hits
        tok = m.group(0)
        groups = [g for g in tok.split(":") if g]
        if not groups:
            return tok                            # 裸 `::`：unspecified，不指认设备
        if "::" not in tok and tok.count(":") != 7:
            return tok
        if all(g.isdigit() and len(g) <= 2 for g in groups):
            return tok                            # 纯数字短组：`1:30:12:` 之类
        hits += 1
        return "<IPv6>"

    return IPV6_RE.sub(sub, text), hits


# 不用关键词、全篇照抹的：格式本身足够特征，不会误伤。
GLOBAL = (
    # ★ 顺序即优先级：MAC 必在 IPv6 之前。6 组两位十六进制同样匹配 IPv6 的
    #   {1,4} 段写法，实测 a4:...:7f 被 IPv6 规则先吃掉，报表里显示成 <IPv6>，
    #   看着像"没抹干净"。占位符不同也算抹对了，但读数会误导人，所以定死顺序。
    ("MAC", re.compile(r"\b(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}\b"), "<MAC>"),
    # IPv4 映射地址（`::ffff:1.2.3.4`）单独一条：IPV6_RE 只吃到 `::ffff:1`，
    # 后面 `.2.3.4` 会漏（实测这份日志里 0 处，便宜就补上）。
    ("IPv6 映射 IPv4", re.compile(r"(?<![0-9A-Za-z_:])(?:::ffff:|::)(?:\d{1,3}\.){3}\d{1,3}(?![0-9A-Za-z_:.])"),
     "<IPv4>"),
    ("IPv6", IPV6_RE, "<IPv6>"),
    ("IPv4", re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"), "<IP>"),
    ("邮箱", re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b"), "<EMAIL>"),
    ("手机号", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"), "<PHONE>"),
)

# 包名：保留系统包，其余抹成 <PKG>。放在最后一步，避免前面的规则把占位符再吃掉。
PKG = re.compile(r"\b((?:com|org|net|io|cn|me|tv|app|xyz)\.[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+)\b")
# 同一形状但起点只要求「前面不是字母数字/点/下划线」：`xcom.foo.bar` 里也能认。
# 静态兜底的前缀：com/cn/tv/org 两段就认（`com.whatsapp` 这种名单外的常见写法）；
# 其余反向域名前缀要三段以上。允许前面紧跟「.」（`oplus.video.beauty.com.whatsapp`
# 这种嵌在属性名里的也要抹），只排除前面紧跟字母数字的（那是别的单词的一部分）。
_STATIC_TLD2 = r"(?:com|cn|tv|org)"
_STATIC_TLD3 = r"(?:net|io|me|app|xyz|jp|ru|de|kr|tw|fr|uk|eu|moe|bin|fork|zed|top|fun|dev|one|ai)"
PKG_SEARCH = re.compile(
    rf"(?<![A-Za-z0-9_])((?:{_STATIC_TLD2}|{_STATIC_TLD3})\.[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*)")
# 常见的「长得像包名、其实不是第三方包」的内核/框架名，静态兜底不抹。
STATIC_DENY = ("de.robv.", "dev.", "net.ipv", "net.tcp", "net.core", "net.unix")


def static_deny(name: str) -> bool:
    low = name.lower()
    return any(low.startswith(k) for k in STATIC_DENY)

# 只看扩展名判断要不要处理，二进制一律原样拷贝（图片、字体、db）
TEXT_EXT = {
    ".txt", ".log", ".md", ".json", ".xml", ".prop", ".conf", ".cfg", ".ini",
    ".sh", ".yaml", ".yml", ".csv", ".html", ".htm", "", ".dump",
}

# 包名扫查用的令牌：含点才可能是包名。`:`、`/`、`<`、`>`、`-` 不在类里，
# 所以 `com.tencent.mobileqq:MSF` 只扫到 `com.tencent.mobileqq`，`:MSF` 留着。
WORD = re.compile(r"[A-Za-z0-9_.]*\.[A-Za-z0-9_.]*")
BIN_WORD = re.compile(rb"[A-Za-z0-9_.]*\.[A-Za-z0-9_.]*")
# 应用清单的一行：`包名 uid ...`（packages.txt 的格式，535 行都长这样）
PKG_LINE = re.compile(r"^\s*([A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+)+)\s+(\d+)(?:\s|$)")
# 只把长度 ≥10 的后缀当碎片：Linux 的 comm 字段截断到末 14 字符（实测
# `encent.mobileqq` = `com.tencent.mobileqq` 末 14 字符）；再短会误伤英文单词。
MIN_FRAG = 10


class NameBook:
    """已装第三方包名表：**从输入自带的 `packages.txt` 学**，不写死。

    为什么不能只靠格式正则：两段包名（`mark.via`、`com.discord`）、日志列宽
    截断的尾巴（`encent.mobileqq`、`nt.mobileqq`）、带 `_uid` 后缀的
    （`fork.risin42.nagramx_10323`）、下划线包着的（`beacon_db_com.tencent.mobileqq`）
    在真日志里到处都是，靠格式认不全。有了这份表就能按「整词 / 后缀 / 前缀 /
    尾数字 / 下划线切段」判，而不用把规则放宽到误伤 Java 类名和字段名。
    """

    def __init__(self) -> None:
        self.full: set[str] = set()           # 小写全名
        self.frags: set[str] = set()          # 小写后缀碎片（≥ MIN_FRAG 且含点）

    def add(self, name: str) -> None:
        if "." not in name or keep_pkg(name):
            return
        low = name.lower()
        if low in self.full:
            return
        self.full.add(low)
        for i in range(1, len(low)):
            suf = low[i:]
            if len(suf) >= MIN_FRAG and "." in suf:
                self.frags.add(suf)

    def learn_lines(self, text: str) -> int:
        seen = 0
        for line in text.splitlines():
            m = PKG_LINE.match(line)
            if m:
                self.add(m.group(1))
                seen += 1
        return seen

    def bin_pattern(self) -> re.Pattern[bytes] | None:
        """二进制里按**字面**找整包名（长的在前）。protobuf 里字符串紧挨着
        二进制 tag（`\x14com.tencent.mobileqqR\x1e`），文本那套边界判定用不上。"""
        cache = getattr(self, "_bpat", None)
        if cache is None:
            alts = sorted((n for n in self.full if len(n) >= 5), key=len, reverse=True)
            if alts:
                cache = re.compile(b"|".join(re.escape(a.encode("ascii")) for a in alts))
            else:
                cache = b""
            self._bpat = cache
        return cache or None

    def trie(self) -> dict:
        """按 `.` 分段的字典树（整名 + 后缀碎片）；终结点用 `""` 标记。

        为什么不用大交替正则：名单里有三千多个碎片，`re` 那样匹配一次全量
        日志要 10 分钟（实测），字典树每步只是几次 dict 查找。
        """
        cache = getattr(self, "_trie", None)
        if cache is None:
            root: dict = {}
            for name in self.full | self.frags:
                node = root
                for comp in name.split("."):
                    node = node.setdefault(comp, {})
                node[""] = True
            cache = root
            self._trie = cache
        return cache


_DEFAULT_NAMES = NameBook()


class Counter:
    def __init__(self) -> None:
        self.hits: dict[str, int] = {}

    def add(self, name: str, n: int = 1) -> None:
        if n:
            self.hits[name] = self.hits.get(name, 0) + n

    def merge(self, other: "Counter") -> None:
        for k, v in other.hits.items():
            self.hits[k] = self.hits.get(k, 0) + v

    def lines(self) -> list[str]:
        if not self.hits:
            return ["（没有需要抹的字段）"]
        return [f"  {k:<14} {v} 处" for k, v in sorted(self.hits.items(), key=lambda kv: -kv[1])]


def keep_pkg(name: str) -> bool:
    low = name.lower()
    return any(low == k or low.startswith(k) for k in KEEP_PKG)


def _boundary_ok(low: str, end: int) -> bool:
    """包名到此为止吗：后面是句点 / 段尾 / 非字母数字 / `_数字` / 纯数字尾巴。

    `com.tencent.mobileqq.mmap3` 后面是句点 → 认（只抹包名本体）；
    `fork.risin42.nagramx_10323` 后面是 `_数字` → 认（uid 尾巴留着）；
    `me.weishu.kernelsu10035` 后面是纯数字到段尾 → 认（同上）；
    `com.foo.barx` 后面是字母 → 不认（只是巧合前缀，接着往后找）。
    """
    nxt = low[end:end + 1]
    if not nxt or nxt == "." or not nxt.isalnum():
        return True
    if nxt.isdigit():
        tail = low[end:]
        return not tail.rstrip("0123456789")
    if nxt == "_":
        return bool(re.match(r"_\d+(?![A-Za-z0-9_])", low[end:]))
    return False


def _first_ok(pat: re.Pattern[str], text: str, pos: int,
              low: str) -> tuple[int, int] | None:
    """从 pos 起找第一个「边界合格」的匹配（不相交地往后挪）。"""
    while True:
        m = pat.search(text, pos)
        if m is None:
            return None
        start, end = m.span()
        if start == end:
            pos = start + 1
            continue
        if _boundary_ok(low, end):
            return start, end
        pos = start + 1


def _match_at(trie: dict, low: str, pos: int) -> int:
    """low[pos:] 开头有没有名单里的包名（最长）；返回结束下标，没有返回 0。"""
    node = trie
    i = pos
    n = len(low)
    best = 0
    while i < n:
        j = low.find(".", i)
        if j < 0:
            j = n
        comp = low[i:j]
        if not comp:
            break
        nxt = node.get(comp)
        if nxt is None or nxt is True:
            # `fork.risin42.nagramx_10323` / `me.weishu.kernelsu10035`：日志把
            # uid 直接粘在包名后面，按 `.` 切段时整段不认。去掉尾部的
            # `_数字` / 纯数字再查一次，命中就到基础名结尾为止。
            base = re.sub(r"(_\d+|\d+)$", "", comp)
            nxt = node.get(base) if base and base != comp else None
            if nxt is not None and nxt is not True:
                if "" in nxt:
                    best = i + len(base)
                break
            break
        if "" in nxt and _boundary_ok(low, j):
            best = j
        node = nxt
        if j >= n:
            break
        i = j + 1
    return best


def _mask_token(token: str, names: NameBook, cnt: Counter | None = None,
                label: str = "包名") -> str | None:
    """把一个令牌里的第三方包名换成 `<PKG>`；没碰就返回 None（逐字保留）。

    真日志里包名从不孤零零站着，而是嵌在上下文里：
      · `target=com.oplus.nhs.ril.NhsAppRILMsger`（连着键名，同一行还重复两遍）
      · `act=action.com.heytap.openid.OPEN_ID_SERVICE`（连在 `action.` 后面）
      · `databases/beacon_db_com.tencent.mobileqq-shm`（下划线包着）
      · `mProcessCreatePackme.weishu.kernelsu`（列宽截断的尾巴，连着前一个词）
      · `hap://widget/com.coloros.weather2/Card/weather`（前后是 `/`）
    所以这里不再只认「整个词就是包名」：拿已装包名表（整名 + 后缀碎片）建
    的字典树逐位置找最长匹配，边界合格就换成 `<PKG>`；系统包跳过。
    不在名单里的由 `sanitize_text` 末尾的静态正则兜底。
    """
    if "." not in token or "<" in token or ">" in token:
        return None
    low = token.lower()
    trie = names.trie()
    out: list[str] = []
    pos = 0
    n = len(low)
    changed = False
    while pos < n:
        end = _match_at(trie, low, pos)
        if end:
            matched = token[pos:end]
            if keep_pkg(matched):
                out.append(token[pos:end])
            else:
                out.append("<PKG>")
                changed = True
            pos = end
        else:
            out.append(token[pos])
            pos += 1
    if not changed:
        return None
    if cnt is not None:
        cnt.add(label, 1)
    return "".join(out)


def sanitize_text(text: str, cnt: Counter, names: NameBook | None = None) -> str:
    names = _DEFAULT_NAMES if names is None else names
    out = text
    for label, pat, repl in KEYED:
        out, n = pat.subn(repl, out)
        cnt.add(label, n)
    for label, pat, repl in GLOBAL:
        if label == "IPv6":
            out, n = _sub_ipv6(out)
        else:
            out, n = pat.subn(repl, out)
        cnt.add(label, n)

    def tok_sub(m: re.Match) -> str:
        masked = _mask_token(m.group(0), names, cnt)
        return m.group(0) if masked is None else masked

    out = WORD.sub(tok_sub, out)

    # 名单之外的第三方包（`com.foo.bar` 不在本次输入的 packages.txt 里）：
    # 静态正则兜底。系统包（com.android.* 等）照旧保留。边界判断直接看
    # `out`（`_boundary_ok` 只查数字/字母/点/下划线，大小写无关）。
    def static_sub(m: re.Match) -> str:
        cand = m.group(1)
        if keep_pkg(cand) or static_deny(cand) or not _boundary_ok(out, m.end(1)):
            return cand
        cnt.add("包名(名单外)", 1)
        return "<PKG>"

    out = PKG_SEARCH.sub(static_sub, out)
    return out


# 二进制兜底：名单外也知道形状的第三方包（要求 3 段以上、不带尾边界）。
PKG_BYTES = re.compile(
    rb"(?<![A-Za-z0-9_])((?:com|cn|tv|org|net|io|me|app|xyz|jp|ru|de|kr|tw|fr|uk|eu|moe|bin|fork|zed|top|fun|dev|one|ai)"
    rb"\.[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*)")


def _pad_pkg(n: int) -> bytes:
    """等长替换体：`<PKG>` + 右边补空格。"""
    return b"<PKG>" + b" " * (n - 5)


def _mask_binary(data: bytes, cnt: Counter, names: NameBook) -> bytes:
    """二进制里的包名：**等长**替换成 `<PKG>` + 空格补位。

    等长是有意的：tombstone 的 `.pb`、`allowlist.bin`（784 字节定长记录）、
    `*.dat.gz` 里包名是带长度前缀的 protobuf 字符串或定长槽位；改长度会把
    后面的字节全打乱。等长补空格既不泄包名，也不破坏结构。只认包名。

    匹配走**字面**：protobuf 字符串后面紧跟的是二进制 tag（低 7 位是字段号，
    正好是 ASCII 的 `R`/`J`/`N` 之类），文本那套「后面必须是边界」在这里
    不成立——`com.tencent.mobileqqR\x1e` 的 `R` 是 tag 不是包名的一部分。
    先按名单（整名）字面替换，再用静态正则兜底名单外的（`com.foo.bar`）。
    """
    out = bytearray(data)
    changed = 0

    pat = names.bin_pattern()

    def lit_sub(m: re.Match[bytes]) -> bytes:
        nonlocal changed
        text = m.group(0).decode("ascii")
        if keep_pkg(text):
            return m.group(0)
        changed += 1
        return _pad_pkg(len(m.group(0)))

    if pat is not None:
        out = bytearray(pat.sub(lit_sub, bytes(out)))

    def static_sub(m: re.Match[bytes]) -> bytes:
        nonlocal changed
        cand = m.group(0).decode("ascii")
        if keep_pkg(cand) or static_deny(cand) or len(cand) < 5:
            return m.group(0)
        changed += 1
        return _pad_pkg(len(m.group(0)))

    out = bytearray(PKG_BYTES.sub(static_sub, bytes(out)))
    if changed:
        cnt.add("包名(二进制)", changed)
    return bytes(out) if changed else data


def _sanitize_plain(data: bytes, name: str, cnt: Counter, names: NameBook) -> bytes:
    ext = Path(name).suffix.lower()
    if ext not in TEXT_EXT and ext != "":
        return _mask_binary(data, cnt, names)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = data.decode("utf-8", "replace")
        # 无后缀的成员是真二进制（`pmsg-ramoops-0`、`.temporary6`、tombstone_*）。
        # 替换符超过 5% 就按二进制办：整段当文本抹会把二进制打成乱码
        # （实测 .temporary6 变成 12% 的 U+FFFD）。反之 `pl_lk` 那种 26 万里
        # 只有 3 个 NUL 的文本日志仍按文本抹（NUL 占比 ≤0.5% 放行）。
        if text.count("\ufffd") * 20 > len(text):
            return _mask_binary(data, cnt, names)
    if ext == "" and text.count("\x00") * 200 > len(text):
        return _mask_binary(data, cnt, names)
    return sanitize_text(text, cnt, names).encode("utf-8")


def sanitize_bytes(data: bytes, name: str, cnt: Counter,
                   names: NameBook | None = None) -> bytes:
    """按成员名决定怎么处理。

    ★ 2026-12-14 第三道漏（真日志实测出来的）：`dropbox.tar.gz` 里有一堆
    `*.txt.gz` / `*.dat.gz` —— **gzip 压过的文本**。`.gz` 不是文本后缀，
    按老口径整份原样拷出去；实测 `data_app_anr@*.txt.gz` 解压后仍含
    `com.tencent.mm` / `com.tencent.mobileqq` 等**已装应用包名**（就是主人
    最不想公开的那类东西）。所以：`.gz` 先解压、按去掉 `.gz` 的后缀判类型、
    抹完再压回去；内容没变就返回原字节（不重压，`x.dat.gz` 那种不是 gzip 的
    也原样返回）。

    ★ 2026-12-14 第二轮：二进制（`.pb` / `.bin` / 无后缀 protobuf）不再原样
    送出——`tombstone_*.pb`、`allowlist.bin` 里全是包名。等长替换见 `_mask_binary`。
    """
    names = _DEFAULT_NAMES if names is None else names
    low = name.lower()
    if low.endswith(".gz"):
        try:
            plain = gzip.decompress(data)
        except (OSError, EOFError):
            return data          # 不是合法 gzip：原样，不乱动二进制
        inner = name[:-3]        # 去掉 .gz，用内层后缀判类型
        new = _sanitize_plain(plain, inner, cnt, names)
        if new == plain:
            return data
        return gzip.compress(new, mtime=0)
    return _sanitize_plain(data, name, cnt, names)


def do_zip(src: Path, dst: Path, cnt: Counter, dry: bool,
           names: NameBook | None = None) -> None:
    names = NameBook() if names is None else names
    with zipfile.ZipFile(src) as zin:
        items = [(i, zin.read(i.filename)) for i in zin.infolist()]
    # 先学名单再抹：包名表从包里的 `packages.txt`（应用清单）来。
    for info, data in items:
        if Path(info.filename).name == "packages.txt":
            names.learn_lines(data.decode("utf-8", "replace"))
    buf = []
    for info, data in items:
        new = sanitize_bytes(data, info.filename, cnt, names)
        buf.append((info, new, len(new) != len(data)))
    if dry:
        return
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        for info, data, _changed in buf:
            zi = zipfile.ZipInfo(info.filename, date_time=info.date_time)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = info.external_attr
            zout.writestr(zi, data)


TAR_SUFFIXES = (".tar.gz", ".tgz", ".tar")


def strip_archive_suffix(path: Path) -> str:
    """去掉 .tar.gz / .tgz / .zip 的后缀，用来拼默认输出名。"""
    low = path.name.lower()
    for sfx in (".tar.gz", ".tgz", ".tar", ".zip"):
        if low.endswith(sfx):
            return path.name[: -len(sfx)]
    return path.stem


def do_tar(src: Path, dst: Path, cnt: Counter, dry: bool,
           names: NameBook | None = None) -> None:
    """KernelSU 管理器「发送日志 → 保存」导出的 `KernelSU_bugreport_*.tar.gz`。

    目录里有 logcat.txt / dmesg.txt / props.txt / packages.txt / mounts.txt /
    basic.txt / adb_tree.txt 等（见管理器 LogEvent.kt）；每个成员按后缀判断
    要不要抹。压缩包本身只重打包，不改目录结构。

    ★ 2026-12-14 复核对源码时发现的第二道漏：管理器还会往这个包里塞
    **六个嵌套压缩包** —— `tombstones.tar.gz`、`dropbox.tar.gz`、
    `pstore.tar.gz`、`diag.tar.gz`、`oplus.tar.gz`、`bootlog.tar.gz`，
    外加 `defconfig.gz`。它们后缀都不是文本扩展名，按老口径会被**原样拷进
    交付包**；`oplus.tar.gz` 是 OPPO 的 boot_log 目录，内容不可预期。
    所以这里改成**递归脱敏**：嵌套 tar 解进去逐个成员过同样的规则。
    """
    names = NameBook() if names is None else names
    raw_members: list[tuple[tarfile.TarInfo, bytes]] = []
    with tarfile.open(src, "r:*") as tin:
        for info in tin.getmembers():
            if info.isdir():
                continue
            fh = tin.extractfile(info)
            if fh is None:
                continue
            raw_members.append((info, fh.read()))
    # 第一遍：先学名单（`packages.txt` 是管理器导出的应用清单，535 行
    # `包名 uid ...`）。它排在 logcat.txt 之后，边读边抹就来不及用上它。
    for info, data in raw_members:
        if Path(info.name).name == "packages.txt":
            names.learn_lines(data.decode("utf-8", "replace"))
    # 第二遍：按名单抹。
    buf: list[tuple[tarfile.TarInfo, bytes]] = []
    for info, data in raw_members:
        low = info.name.lower()
        if low.endswith((".tar.gz", ".tgz", ".tar")):
            nested = sanitize_nested_tar(data, info.name, cnt, names)
            if nested is not None:
                buf.append((info, nested))
                continue
        buf.append((info, sanitize_bytes(data, info.name, cnt, names)))
    if dry:
        return
    with tarfile.open(dst, "w:gz") as tout:
        for info, data in buf:
            ni = tarfile.TarInfo(name=info.name)
            ni.size = len(data)
            ni.mtime = info.mtime
            ni.mode = info.mode
            ni.uid = info.uid
            ni.gid = info.gid
            ni.uname = info.uname
            ni.gname = info.gname
            ni.type = tarfile.REGTYPE
            tout.addfile(ni, io.BytesIO(data))


def sanitize_nested_tar(data: bytes, name: str, cnt: Counter,
                        names: NameBook | None = None) -> bytes | None:
    """嵌套 tar 包递归脱敏；读不了就返回 None（调用方退回按原字节处理）。

    `oplus.tar.gz`（OPPO boot_log）、`tombstones.tar.gz`（崩溃栈）里都会出现
    props/设备标识，不递归就等于整包原样送出。
    """
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tin:
            members = tin.getmembers()
            items: list[tuple[tarfile.TarInfo, bytes]] = []
            for info in members:
                if info.isdir():
                    continue
                fh = tin.extractfile(info)
                if fh is None:
                    continue
                sub = fh.read()
                # 再深一层（tar 里套 tar）：`oplus.tar.gz` 实际就是这么塞的
                if info.name.lower().endswith((".tar.gz", ".tgz", ".tar")):
                    deeper = sanitize_nested_tar(sub, info.name, cnt, names)
                    if deeper is not None:
                        items.append((info, deeper))
                        continue
                items.append((info, sanitize_bytes(sub, info.name, cnt, names)))
    except (tarfile.TarError, OSError, ValueError):
        return None
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tout:
        for info, sub in items:
            ni = tarfile.TarInfo(name=info.name)
            ni.size = len(sub)
            ni.mtime = info.mtime
            ni.mode = info.mode
            ni.uid = info.uid
            ni.gid = info.gid
            ni.uname = info.uname
            ni.gname = info.gname
            ni.type = tarfile.REGTYPE
            tout.addfile(ni, io.BytesIO(sub))
    return out.getvalue()


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="日志脱敏：只抹值，不抹行")
    ap.add_argument("input")
    ap.add_argument("-o", "--output")
    ap.add_argument("--dry-run", action="store_true",
                    help="只报会抹掉什么，不落盘")
    args = ap.parse_args(argv)

    src = Path(args.input)
    if not src.exists():
        print(f"找不到 {src}", file=sys.stderr)
        return 1

    cnt = Counter()

    if src.is_dir():
        files = sorted(p for p in src.rglob("*") if p.is_file())
        if not args.output:
            print("输入是目录时必须给 -o", file=sys.stderr)
            return 2
        dst_root = Path(args.output)
        names = NameBook()
        for p in files:
            if p.name == "packages.txt":
                names.learn_lines(p.read_text(encoding="utf-8", errors="replace"))
        for p in files:
            rel = p.relative_to(src)
            out = dst_root / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            new = sanitize_bytes(p.read_bytes(), p.name, cnt, names)
            if not args.dry_run:
                out.write_bytes(new)
    elif src.suffix.lower() == ".zip":
        dst = Path(args.output) if args.output else src.with_suffix(".sanitized.zip")
        try:
            do_zip(src, dst, cnt, args.dry_run)
        except zipfile.BadZipFile:
            print(f"{src} 不是有效的 zip", file=sys.stderr)
            return 2
    elif str(src).lower().endswith(TAR_SUFFIXES):
        stem = strip_archive_suffix(src)
        dst = Path(args.output) if args.output else src.with_name(stem + ".sanitized.tar.gz")
        try:
            do_tar(src, dst, cnt, args.dry_run)
        except tarfile.TarError:
            print(f"{src} 不是有效的 tar 包", file=sys.stderr)
            return 2
    elif src.suffix.lower() in TEXT_EXT:
        dst = Path(args.output) if args.output else src.with_name(src.stem + ".sanitized" + src.suffix)
        names = NameBook()
        raw = src.read_bytes()
        if src.name == "packages.txt":
            names.learn_lines(raw.decode("utf-8", "replace"))
        new = sanitize_bytes(raw, src.name, cnt, names)
        if not args.dry_run:
            dst.write_bytes(new)
    else:
        # ★ 不认识的格式一律报错退出 2，绝不原样拷出去还报「没有需要抹的字段」。
        #   2026-12-14 实测：`.tar.gz` 曾经落到这里被静默放行，用的人以为脱敏过了。
        print(f"不认识的格式：{src.name}\n"
              f"  脱敏脚本只处理 文本 / .zip / .tar.gz / .tgz / 目录。\n"
              f"  先看它到底是什么：file {src}\n"
              f"  KSU 管理器导出的是 KernelSU_bugreport_*.tar.gz，直接传给本脚本即可。",
              file=sys.stderr)
        return 2

    print("会抹掉这些字段（按出现次数）：" if args.dry_run else "已抹掉这些字段（按出现次数）：")
    for ln in cnt.lines():
        print(ln)
    if not args.dry_run:
        print(f"\n写出 {dst}")
        print("交付前请自己再打开看一遍——脚本只认它见过的写法，认不出的照样留在里面。")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
