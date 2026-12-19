#!/usr/bin/env python3
"""版本取号（纯标准库，不 import fontTools）。

`build.py` 与 `selffont.yml`／`build.yml` 共用这一份：号源只有一处，规则只有一份实现。
放在 tools/ 而不是 build.py 里，是因为取号这一步不该依赖 fontTools。

号源口径＝GLOBAL.md §13（规范只此一份，冲突以规范为准，2026-12-15 起整份重做）：
  · 号源是**产物内容**不是运行次数：内容＝去掉本轮写入的号之后当场 `sha256sum`，
    不读接口字段；含号整包不当号源。
  · 与最新去号哈希相同就**重用该号**；不同才涨当日号。构建不可复现则去号内容变、号涨。
  · 第五段总序号固定取本次 GitHub Actions 的 GITHUB_RUN_NUMBER，允许因未出包的运行形成空档。
  · 第四段当日号只在去号内容变化、且当日已有有效产物时递增；跨日或历史四段锚点后从 1 起。
  · 去号哈希与最新有效产物相同则不出包、不上传；变化时才生成五段版本。
  · 日期按 UTC+8，月日不带前导零；versionCode 必须等于第五段。
  · 为拿号空跑＝造假，按检讨计；一轮一推，一推一验。

直接跑（诊断用）：
  python3 tools/ci_version.py --workflow build.yml --content-sha <去号哈希>
打印版本串到 stdout；取号明细打到 stderr。取不到就退出，不降级、不编数。
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import zipfile
from datetime import date, datetime, timedelta, timezone

CLOCK = timezone(timedelta(hours=8))   # 版本号里的日期按 UTC+8（否则 CI 在 UTC 下会差一天）
PROJECT = "selffont"                   # 产物名的项目段：<项目名>-<版本>

# 每条工作流只认**自己**那一类产物当号源。全仓各类产物同名同段，混着读会把两条号源搅在一起：
# build.yml 出的是 `build-*`，selffont.yml 出的是 `selffont-*`。2026-11-06 之前这里写死
# `selffont-`，于是母版那条永远找不到锚点——实测踩出来的。
ARTIFACT_PREFIX = {
    "build.yml": "build-",
    "selffont.yml": "selffont-",
}

# 去号归一（“去掉本轮写入的号”）：module.prop 的这两行一律归回非发行默认。
# 同一份归一用于本轮产物与最新产物，两个哈希才可比。
STRIP_VERSION = re.compile(r"^version=.*$", re.M)
STRIP_CODE = re.compile(r"^versionCode=.*$", re.M)


def check_number(value: str, label: str, minimum: int = 0) -> str:
    if not value.isdigit() or int(value) < minimum:
        raise ValueError(f"{label}必须是 ≥{minimum} 的十进制整数，收到 {value!r}")
    return value


def gh_json(endpoint: str, key: str) -> list[dict]:
    """`gh api --paginate` 读一个分页端点，按 id 去重后返回列表。

    翻页期间若有新对象插队，同一对象会在两页里各出现一次；按 id 去重避免它被当成两条。
    取不到（无令牌、端点错、网络失败）直接抛，不用空列表冒充「没有历史」。
    """
    result = subprocess.run(["gh", "api", "--paginate", endpoint], capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"gh api {endpoint} 退出码 {result.returncode}：{result.stderr.strip()}")
    rows, seen, index, raw = [], set(), 0, result.stdout
    decoder = json.JSONDecoder()
    while True:
        while index < len(raw) and raw[index] in " \r\n\t":
            index += 1
        if index >= len(raw):
            return rows
        page, index = decoder.raw_decode(raw, index)
        for row in page.get(key, []):
            if row.get("id") not in seen:
                seen.add(row.get("id"))
                rows.append(row)


def parse_artifact_version(name: str, prefix: str) -> tuple[str, str | None, str] | None:
    """产物名 `<前缀><yy.m.d.当日号.总序号>`（五段）或 `<前缀><yy.m.d.总序号>`（旧四段）→
    (日期, 当日号|None, 总序号)；口径不合（段数、数字、日/总序号 <1）返回 None。

    四段仅作为历史锚点读取；其当日号未知，内容变化后新版本的第四段从 1 起。
    历史总序号不参与推算，新版本第五段固定取当前 workflow run_number。
    """
    if not name.startswith(prefix):
        return None
    parts = name[len(prefix):].split(".")
    if len(parts) not in (4, 5):
        return None
    if not all(part.isdigit() for part in parts):
        return None
    date_part = parts[:3]
    try:
        year, month, day_of_month = (int(part) for part in date_part)
    except ValueError:
        return None
    if not (0 <= year <= 99 and 1 <= month <= 12 and 1 <= day_of_month <= 31):
        return None
    date_str = ".".join(parts[:3])
    if len(parts) == 5:
        day, total = parts[3], parts[4]
        if int(day) < 1 or int(total) < 1:
            return None
        return date_str, day, total
    total = parts[3]
    if int(total) < 1:
        return None
    return date_str, None, total


def decide_version(today: str, prev: tuple[str, str | None, str] | None,
                   content_sha: str, prev_sha: str | None,
                   run_number: str) -> tuple[str, str | None, str, bool]:
    """返回 (日期, 当日号|None, 当前 run_number, 是否跳过出包)。

    去号哈希相同表示没有新的可交付内容，必须跳过最终出包；总序号固定使用本次
    GitHub Actions run_number，不从旧产物推算。内容变化才生成新五段号。
    """
    total = check_number(run_number, "GITHUB_RUN_NUMBER", 1)
    if prev is None:
        return today, "1", total, False
    prev_date, prev_day, _prev_total = prev
    if prev_sha is not None and prev_sha == content_sha:
        return prev_date, prev_day, total, True
    day = str(int(prev_day) + 1) if prev_date == today and prev_day is not None else "1"
    return today, day, total, False


def canonical_bytes(zip_path: str | os.PathLike) -> bytes:
    """去号内容的规范串接：成员按名排序，逐个写 `名字\\0字节`；module.prop 归一去号。

    不哈希 zip 容器字节（压缩方式、时间戳）——那是容器不是内容；同一个包两次打包
    容器字节会飘，成员字节不会。「构建不可复现则去号内容变」说的就是成员字节变。
    """
    chunks: list[bytes] = []
    with zipfile.ZipFile(zip_path) as archive:
        for entry in sorted(archive.infolist(), key=lambda item: item.filename):
            data = archive.read(entry)
            if entry.filename == "module.prop":
                text = data.decode("utf-8")
                text = STRIP_VERSION.sub("version=dev", text)
                text = STRIP_CODE.sub("versionCode=0", text)
                data = text.encode("utf-8")
            chunks.append(entry.filename.encode("utf-8") + b"\0" + data)
    return b"".join(chunks)


def content_sha256(zip_path: str | os.PathLike) -> str:
    """去号内容哈希：规范串接写临时文件，`sha256sum` 当场算，不读接口字段。"""
    payload = canonical_bytes(zip_path)
    with tempfile.NamedTemporaryFile(suffix=".bin") as handle:
        handle.write(payload)
        handle.flush()
        result = subprocess.run(["sha256sum", handle.name], capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"sha256sum 退出码 {result.returncode}：{result.stderr.strip()}")
    return result.stdout.split()[0]


def restamp_module_prop(zip_path: str | os.PathLike, prop_text: str) -> None:
    """把盖好号的 module.prop 写回包里：其余成员逐字节照抄，去号内容不变（号源＝产物内容）。"""
    zip_path = os.fspath(zip_path)
    temp_path = zip_path + ".restamp"
    with zipfile.ZipFile(zip_path) as source, \
            zipfile.ZipFile(temp_path, "w", zipfile.ZIP_DEFLATED) as target:
        for entry in source.infolist():
            data = prop_text.encode("utf-8") if entry.filename == "module.prop" else source.read(entry)
            info = zipfile.ZipInfo(entry.filename, date_time=entry.date_time)
            info.compress_type = entry.compress_type
            info.external_attr = entry.external_attr
            target.writestr(info, data)
    os.replace(temp_path, zip_path)


def latest_artifact(repo: str, prefix: str) -> dict | None:
    """号源只认产物名：取该前缀最新（created_at 最大）的一个产物，返回 {id, name, created_at}。"""
    rows = gh_json(f"repos/{repo}/actions/artifacts?per_page=100", "artifacts")
    mine = [row for row in rows
            if str(row.get("name", "")).startswith(prefix) and row.get("expired") is not True]
    if not mine:
        return None
    newest = max(mine, key=lambda row: str(row.get("created_at") or ""))
    parse = parse_artifact_version(str(newest.get("name", "")), prefix)
    if parse is None:
        raise ValueError(f"最新产物名 {newest.get('name')!r} 不是规范版本（前缀 {prefix!r}）："
                         "号源取不到就抛，不猜、不跳过、不编数")
    return newest


def download_artifact(repo: str, artifact_id: int, dest: str | os.PathLike) -> None:
    """按 id 拉产物 zip 原始字节（内容哈希要吃字节，不读接口字段）。"""
    token = (os.environ.get("GH_TOKEN") or subprocess.run(
        ["gh", "auth", "token"], capture_output=True, text=True).stdout).strip()
    if not token:
        raise RuntimeError("下载产物需要 GH_TOKEN（或 gh auth token）")
    result = subprocess.run(
        ["curl", "-fsSL", "-H", f"Authorization: token {token}",
         "-H", "Accept: application/vnd.github+json",
         f"https://api.github.com/repos/{repo}/actions/artifacts/{artifact_id}/zip",
         "-o", os.fspath(dest)], capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"下载产物 {artifact_id} 失败：{result.stderr.strip()}")


def query_ci_version(content_sha: str) -> tuple[str, str | None, str, bool]:
    """返回 (日期, 当日号|None, 当前 GITHUB_RUN_NUMBER, 是否跳过出包)。"""
    repo = (os.environ.get("REPO") or os.environ.get("GITHUB_REPOSITORY") or "").strip()
    if not repo:
        sys.exit(f"--query-ci 只在 CI 里成立：REPO/GITHUB_REPOSITORY 要取到，实际 {repo!r}")
    now = datetime.now(timezone.utc).astimezone(CLOCK)
    today = f"{now.year % 100}.{now.month}.{now.day}"
    run_number = check_number(os.environ.get("GITHUB_RUN_NUMBER", ""), "GITHUB_RUN_NUMBER", 1)
    workflow = (os.environ.get("CI_WORKFLOW") or "build.yml").strip()
    prefix = ARTIFACT_PREFIX.get(workflow, f"{PROJECT}-")
    newest = latest_artifact(repo, prefix)
    prev: tuple[str, str | None, str] | None = None
    prev_sha: str | None = None
    if newest is not None:
        name = str(newest.get("name", ""))
        prev = parse_artifact_version(name, prefix)
        try:
            with tempfile.NamedTemporaryFile(suffix=".zip") as handle:
                download_artifact(repo, int(newest["id"]), handle.name)
                prev_sha = content_sha256(handle.name)
        except (RuntimeError, ValueError, OSError, zipfile.BadZipFile) as error:
            print(f"[取号] 最新产物 {name} 的去号哈希取不到（{error}），不复用，按内容变化处理",
                  file=sys.stderr)
    date, day, total, unchanged = decide_version(today, prev, content_sha, prev_sha, run_number)
    if unchanged:
        print(f"[取号] 前缀={prefix} 最新产物={newest.get('name') if newest else '无'}；"
              f"去号 sha256 未变，跳过出包（本次 run_number={run_number}）", file=sys.stderr)
        return date, day, total, True
    print(f"[取号] 前缀={prefix} 最新产物={newest.get('name') if newest else '无'} → "
          f"{date}.{day}.{total}（UTC+8 {now:%Y-%m-%d %H:%M:%S}，内容变化）", file=sys.stderr)
    return date, day, total, False


def main(argv: list[str] | None = None) -> int:
    """输出本次版本串；内容未变化时打印 NO_CHANGE 并返回 3。"""
    args = list(sys.argv[1:] if argv is None else argv)
    workflow = content = ""
    while args:
        item = args.pop(0)
        if item == "--workflow":
            workflow = args.pop(0) if args else ""
        elif item.startswith("--workflow="):
            workflow = item.split("=", 1)[1]
        elif item == "--content-sha":
            content = args.pop(0) if args else ""
        elif item.startswith("--content-sha="):
            content = item.split("=", 1)[1]
        else:
            sys.exit(f"不认识的参数 {item!r}；只用 --workflow <文件名> --content-sha <去号哈希>")
    if not content:
        sys.exit("取号必须给 --content-sha（本轮去号内容哈希）：号源是产物内容，缺它就等于要编数")
    if workflow:
        os.environ["CI_WORKFLOW"] = workflow
    date, day, total, unchanged = query_ci_version(content)
    if unchanged:
        print("NO_CHANGE")
        return 3
    print(f"{date}.{day}.{total}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
