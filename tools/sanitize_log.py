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

# 不用关键词、全篇照抹的：格式本身足够特征，不会误伤。
GLOBAL = (
    # ★ 顺序即优先级：MAC 必在 IPv6 之前。6 组两位十六进制同样匹配 IPv6 的
    #   {1,4} 段写法，实测 a4:...:7f 被 IPv6 规则先吃掉，报表里显示成 <IPv6>，
    #   看着像"没抹干净"。占位符不同也算抹对了，但读数会误导人，所以定死顺序。
    ("MAC", re.compile(r"\b(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}\b"), "<MAC>"),
    ("IPv6", re.compile(r"\b(?:[0-9A-Fa-f]{1,4}:){2,7}[0-9A-Fa-f]{0,4}\b"), "<IPv6>"),
    ("IPv4", re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"), "<IP>"),
    ("邮箱", re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b"), "<EMAIL>"),
    ("手机号", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"), "<PHONE>"),
)

# 包名：保留系统包，其余抹成 <PKG>。放在最后一步，避免前面的规则把占位符再吃掉。
PKG = re.compile(r"\b((?:com|org|net|io|cn|me|tv|app|xyz)\.[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+)\b")

# 只看扩展名判断要不要处理，二进制一律原样拷贝（图片、字体、db）
TEXT_EXT = {
    ".txt", ".log", ".md", ".json", ".xml", ".prop", ".conf", ".cfg", ".ini",
    ".sh", ".yaml", ".yml", ".csv", ".html", ".htm", "", ".dump",
}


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


def sanitize_text(text: str, cnt: Counter) -> str:
    out = text
    for label, pat, repl in KEYED:
        out, n = pat.subn(repl, out)
        cnt.add(label, n)
    for label, pat, repl in GLOBAL:
        out, n = pat.subn(repl, out)
        cnt.add(label, n)

    def pkg_sub(m: re.Match) -> str:
        name = m.group(1)
        if keep_pkg(name):
            return name
        cnt.add("包名", 1)
        return "<PKG>"

    out = PKG.sub(pkg_sub, out)
    return out


def sanitize_bytes(data: bytes, name: str, cnt: Counter) -> bytes:
    """按成员名决定怎么处理。

    ★ 2026-12-14 第三道漏（真日志实测出来的）：`dropbox.tar.gz` 里有一堆
    `*.txt.gz` / `*.dat.gz` —— **gzip 压过的文本**。`.gz` 不是文本后缀，
    按老口径整份原样拷出去；实测 `data_app_anr@*.txt.gz` 解压后仍含
    `com.tencent.mm` / `com.tencent.mobileqq` 等**已装应用包名**（就是主人
    最不想公开的那类东西）。所以：`.gz` 先解压、按去掉 `.gz` 的后缀判类型、
    抹完再压回去。
    """
    low = name.lower()
    if low.endswith(".gz"):
        try:
            plain = gzip.decompress(data)
        except (OSError, EOFError):
            return data          # 不是合法 gzip：原样，不乱动二进制
        inner = name[:-3]        # 去掉 .gz，用内层后缀判类型
        if Path(inner).suffix.lower() not in TEXT_EXT:
            return data          # 二进制（.dat / 镜像）：原样
        try:
            text = plain.decode("utf-8")
        except UnicodeDecodeError:
            return data
        return gzip.compress(sanitize_text(text, cnt).encode("utf-8"), mtime=0)
    ext = Path(name).suffix.lower()
    if ext not in TEXT_EXT:
        return data
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        try:
            text = data.decode("utf-8", "replace")
        except Exception:
            return data
    return sanitize_text(text, cnt).encode("utf-8")


def do_zip(src: Path, dst: Path, cnt: Counter, dry: bool) -> None:
    with zipfile.ZipFile(src) as zin:
        items = [(i, zin.read(i.filename)) for i in zin.infolist()]
    buf = []
    for info, data in items:
        new = sanitize_bytes(data, info.filename, cnt)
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


def do_tar(src: Path, dst: Path, cnt: Counter, dry: bool) -> None:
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
    buf: list[tuple[tarfile.TarInfo, bytes]] = []
    with tarfile.open(src, "r:*") as tin:
        members = tin.getmembers()
        for info in members:
            if info.isdir():
                continue
            fh = tin.extractfile(info)
            if fh is None:
                continue
            data = fh.read()
            low = info.name.lower()
            if low.endswith((".tar.gz", ".tgz", ".tar")):
                nested = sanitize_nested_tar(data, info.name, cnt)
                if nested is not None:
                    buf.append((info, nested))
                    continue
            new = sanitize_bytes(data, info.name, cnt)
            buf.append((info, new))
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


def sanitize_nested_tar(data: bytes, name: str, cnt: Counter) -> bytes | None:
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
                    deeper = sanitize_nested_tar(sub, info.name, cnt)
                    if deeper is not None:
                        items.append((info, deeper))
                        continue
                items.append((info, sanitize_bytes(sub, info.name, cnt)))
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
        for p in files:
            rel = p.relative_to(src)
            out = dst_root / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            new = sanitize_bytes(p.read_bytes(), p.name, cnt)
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
        new = sanitize_bytes(src.read_bytes(), src.name, cnt)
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
