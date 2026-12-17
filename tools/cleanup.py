#!/usr/bin/env python3
"""Selffont 清理：Actions 产物与运行记录、Release 与孤立 tag 共用这一份脚本。

CLEANUP_SCOPE=actions 处理 artifact 与 run；CLEANUP_SCOPE=releases 处理 Release 与项目孤立 tag。
读取 GH_TOKEN、REPO、RUN_ID、CLEANUP_APPLY。

artifact 只有一条判据，照规范六·3：每仓总数 ≤5，按 created_at 留最新 5 个，超出当轮删。
不按名字、段数、前缀、事件来源或号源做任何分类——2026-11-01 之前那五条判据是脚本作者
自造的，正是它们删掉了母版基准件（Selffont-mother-97e9dd4-5）和五份探针包。
run 每工作流最多保留 5 条；当日首条锚、最新未过期 artifact 的所属 run 与本次 run 占名额，其余按最近时间填充。删除 run 会连带删除 artifact。

失败分级：403 权限缺口打印对象、端点与返回码的 warning 后继续；403 以外的失败打印 error 并让
本轮失败，不把权限不足描述成清理成功。
"""
import json
import os
import subprocess
import sys
import time
from ci_version import ARTIFACT_PREFIX
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

KEEP_RUNS = 5
KEEP_ARTIFACTS = 5
KEEP_RELEASES = 1
CLOCK = timezone(timedelta(hours=8))
# 「今天」的口径必须与 tools/ci_version.py 同源，否则钉住的和取号认识的不是同一天。
NOW = datetime.now(timezone.utc)


def env_value(name: str, default: str | None = None) -> str:
    raw = (os.environ.get(name) or default or "").strip()
    if not raw:
        sys.exit(f"缺少环境变量 {name}")
    return raw


def env_int(name: str, minimum: int = 1) -> int:
    raw = env_value(name)
    if not raw.isdigit() or int(raw) < minimum:
        sys.exit(f"{name} 必须是 ≥{minimum} 的十进制整数，收到 {raw!r}")
    return int(raw)


APPLY = env_value("CLEANUP_APPLY", "false").lower() == "true"
if (os.environ.get("CLEANUP_APPLY") or "").strip().lower() not in ("true", "false"):
    sys.exit("CLEANUP_APPLY 必须是 true/false")
SCOPE = env_value("CLEANUP_SCOPE", "actions").lower()
if SCOPE not in ("actions", "releases"):
    sys.exit(f"CLEANUP_SCOPE 必须是 actions 或 releases，收到 {SCOPE!r}")
REPO = env_value("REPO")
PROJECT = REPO.rsplit("/", 1)[-1]
RUN_ID = env_int("RUN_ID")

MODEL = "真删" if APPLY else "预演（只打印清单）"
DOOMED_TAGS: set[str] = set()                     # 本轮要连同 Release 一起删的 tag
PENDING: list[dict] = []                             # 每项：类型/端点/对象/方法/动作词/关联 tag
PERMISSION_GAPS: list[tuple[str, str, str]] = []     # (类型, 端点, 对象)
FAILURES: list[tuple[str, str, str]] = []            # (类型, 对象, 原因)


def api_list(endpoint: str, expression: str) -> list[dict]:
    """`gh api --paginate` 读列表端点，逐行 JSON 解析。

    读不到直接退出：清单不完整时宁可不动手，也不删半个仓库。
    """
    result = subprocess.run(["gh", "api", "--paginate", endpoint, "--jq", expression],
                            capture_output=True, text=True)
    if result.returncode != 0:
        sys.exit(f"读取 {endpoint} 失败（gh 退出码 {result.returncode}）：{result.stderr.strip()}")
    return [json.loads(line) for line in result.stdout.splitlines() if line.strip()]



def workflow_file_exists(path: str) -> bool:
    """这条运行所属的工作流，yml 还在不在**本次运行的提交**上；取不到再看默认分支。

    2026-11-06 的现场：main 上只剩 `.github/workflows/build.yml`，另外六个工作流文件早就删了，
    但 `/actions/workflows` 仍把它们列成 7 个、运行记录仍挂在名下——历史不会自己消失。

    只看默认分支会误杀：`selfrounds.yml`／`selffont.yml` 只活在会话分支上，
    在 main 上查不到，于是**正在跑的那条也被别的 job 的清理当成「只剩历史」删掉**（实测
    `42136626218` 直接 404、`42136626046` 被标 cancelled）。所以先按本次运行的 `GITHUB_SHA`
    查：文件在，就是活着的工作流，按常规保留 5 条；两个 ref 都查不到，才算真的只剩历史。
    """
    refs = []
    sha = (os.environ.get("GITHUB_SHA") or "").strip()
    if sha:
        refs.append(sha)
    refs.append(None)                     # 默认分支兜底
    for ref in refs:
        endpoint = f"repos/{REPO}/contents/{path}" + (f"?ref={ref}" if ref else "")
        result = subprocess.run(["gh", "api", endpoint, "--jq", ".sha"],
                                capture_output=True, text=True)
        if result.returncode == 0:
            return True
        if "HTTP 404" not in result.stderr and "Not Found" not in result.stderr:
            sys.exit(f"读取 {endpoint} 失败（gh 退出码 {result.returncode}）：{result.stderr.strip()}")
    return False


def run_time(row: dict) -> str:
    """排序统一用 run_started_at；一直排队没真正开始过时该字段缺失，退回 created_at。"""
    return row.get("run_started_at") or row.get("created_at") or ""


def stamp(row: dict) -> str:
    """把运行时刻转成 UTC+8 的可读时间，日志里不出现零时区后缀。"""
    raw = run_time(row)
    if not raw:
        return "未知时间"
    return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(CLOCK).strftime(
        "%Y-%m-%d %H:%M:%S")





def pinned_anchor(rows: list[dict], now: datetime) -> int | None:
    """当日（UTC+8）最早那条非 PR 运行的 id —— 清理时必须钉住，不许删。

    取号器算当日序号靠「现存运行里当日最小号」。删它 → 锚被吃掉 → 取号器拒绝出包 →
    多一条失败运行 → 又被清理补齐 → 再拒绝，从来没成功过的工作流会永远卡死
    （2026-11-09 selfrounds #44/#45 实测）。钉住后最小号恒等于真首条。None = 当日无运行。
    """
    day = now.astimezone(CLOCK).date()
    today = []
    for row in rows:
        if row.get("event") == "pull_request":
            continue
        raw = run_time(row)
        if not raw:
            continue
        try:
            started = datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(CLOCK).date()
        except ValueError:
            continue
        if started == day:
            today.append((run_time(row), row.get("run_number") or 0, row["id"]))
    return min(today)[2] if today else None



def latest_artifact_owners(artifacts: list[dict], runs: list[dict]) -> dict[str, list[dict]]:
    """每条版本号源前缀最新未过期 artifact 的所属 run；删该 run 会连带删掉版本号源。"""
    by_id = {int(row["id"]): row for row in runs}
    latest: dict[str, tuple[str, int, int, str, str]] = {}
    prefixes = tuple(ARTIFACT_PREFIX.values())
    for artifact in artifacts:
        if artifact.get("expired") is True:
            continue
        name = str(artifact.get("name") or "")
        prefix = next((value for value in prefixes if name.startswith(value)), None)
        if prefix is None:
            continue
        workflow_run = artifact.get("workflow_run") or {}
        raw_owner = workflow_run.get("id")
        if raw_owner is None:
            continue
        try:
            owner_id = int(raw_owner)
        except (TypeError, ValueError) as error:
            raise ValueError(f"artifact {name!r} 的所属 run id 无效：{raw_owner!r}") from error
        owner = by_id.get(owner_id)
        if owner is None:
            raise ValueError(f"版本产物 {name!r} 的所属 run {owner_id} 不在运行清单中；拒绝清理")
        path = str(owner.get("path") or "")
        candidate = (str(artifact.get("created_at") or ""), int(artifact.get("id") or 0),
                     owner_id, name, prefix)
        previous = latest.get(prefix)
        # 与 ci_version.latest_artifact 同口径：只按 created_at，时间相同保留 API 列表先出现者。
        if previous is None or candidate[0] > previous[0]:
            latest[prefix] = candidate
    owners: dict[str, list[dict]] = defaultdict(list)
    for _, _, owner_id, name, prefix in latest.values():
        path = str(by_id[owner_id].get("path") or "")
        owners[path].append({"run_id": owner_id, "name": name, "prefix": prefix})
    return dict(owners)


def keep_runs(rows: list[dict], keep: int, anchor_id: int | None, run_id: str,
              pinned_ids: set[int] | None = None) -> tuple[list[int], list[dict]]:
    """决定保留哪些运行、删/取消哪些；所有必要锚点都占名额，绝不额外加条数。

    保留优先级：本次运行、当日首条取号锚、每个工作流最新产物的所属运行；
    剩余名额按最近运行时间填充。删 run 会连带删除其 artifacts，因此版本号源所属 run
    必须留存；否则仅保留 artifact 名称的清理日志会造成号源实际消失。
    """
    ordered = sorted(rows, key=lambda row: (run_time(row), row["id"]), reverse=True)
    by_id = {int(row["id"]): row for row in ordered}
    current_id = int(run_id) if run_id else None

    if keep <= 0:
        if current_id is not None and current_id not in by_id:
            raise ValueError(f"本次运行 {current_id} 不在工作流运行清单中")
        selected = {current_id} if current_id is not None else set()
        return ([row["id"] for row in ordered if int(row["id"]) in selected],
                [row for row in ordered if int(row["id"]) not in selected])

    pins = {int(value) for value in (pinned_ids or set())}
    if anchor_id is not None:
        pins.add(int(anchor_id))
    if current_id is not None:
        pins.add(current_id)

    missing = pins - by_id.keys()
    if missing:
        raise ValueError(f"必须保留的运行不在完整清单中：{sorted(missing)}")
    if len(pins) > keep:
        raise ValueError(f"必须保留的锚点有 {len(pins)} 个，超过名额 {keep}：{sorted(pins)}")

    selected = {int(row["id"]) for row in ordered[:keep]}
    for pin in sorted(pins):
        if pin in selected:
            continue
        replaceable = [int(row["id"]) for row in ordered
                       if int(row["id"]) in selected and int(row["id"]) not in pins]
        if not replaceable:
            raise ValueError(f"没有可替换的非锚点运行来保留 {pin}")
        selected.remove(replaceable[-1])  # 最近运行序列中最旧的非锚点
        selected.add(pin)

    keep_ids = [row["id"] for row in ordered if int(row["id"]) in selected]
    victims = [row for row in ordered if int(row["id"]) not in selected]
    return keep_ids, victims


def plan(kind: str, endpoint: str, label: str, method: str = "DELETE", verb: str = "删除",
         tag: str | None = None) -> None:
    PENDING.append({"kind": kind, "endpoint": endpoint, "label": label,
                    "method": method, "verb": verb, "tag": tag})


def permission_gap(stderr: str) -> bool:
    return "HTTP 403" in stderr or "Resource not accessible by integration" in stderr


def already_gone(stderr: str) -> bool:
    """409/404：对象已被另一个并发任务删掉（PR check 与 Build 共用同一把锁，
    但上一轮排队中的清理可能与本轮重叠）。这个不算失败，也不该把整轮标红。"""
    return "HTTP 404" in stderr or "HTTP 409" in stderr or "Not Found" in stderr


def execute() -> None:
    print("=== 待处理清单（以下对象均已判定，清单打印完才动手） ===")
    if not PENDING:
        print("无")
    for item in PENDING:
        print(f"{item['verb']}[{item['kind']}] {item['method']} {item['endpoint']} 对象={item['label']}")
    if not APPLY:
        print("=== 预演结束：未执行任何删除（CLEANUP_APPLY=false） ===")
        return
    live_tags: set[str] | None = None
    for item in PENDING:
        kind, endpoint, label = item["kind"], item["endpoint"], item["label"]
        method, verb = item["method"], item["verb"]
        if kind == "tag":
            # 删 tag 前重取一次 Release：上一项 Release 若因 403 没删成，它的 tag 不能被当成孤立 tag 删掉。
            if live_tags is None:
                live_tags = {row.get("tag_name") for row in
                             api_list(f"repos/{REPO}/releases?per_page=100", ".[] | {tag_name}")}
            if item["tag"] in live_tags:
                print(f"跳过[tag] {item['tag']}（对应 Release 仍在，不当孤立 tag 删）")
                continue
        result = subprocess.run(["gh", "api", "-X", method, endpoint], capture_output=True, text=True)
        if result.returncode == 0:
            print(f"已{verb}[{kind}] {label}")
            continue
        stderr = result.stderr.strip()
        if already_gone(stderr):
            print(f"跳过[{kind}] {label}（已不存在；端点={method} {endpoint}；{stderr[:120]}）")
            continue
        if permission_gap(stderr):
            PERMISSION_GAPS.append((kind, endpoint, label))
            print(f"::warning::{verb}失败（403 权限缺口，跳过）：对象={label}；端点={method} {endpoint}；"
                  f"gh 返回码={result.returncode}；{stderr[:180]}")
            continue
        print(f"::error::{verb}失败：对象={label}；端点={method} {endpoint}；gh 返回码={result.returncode}；"
              f"{stderr[:220]}")
        FAILURES.append((kind, label, f"端点={method} {endpoint}；gh 返回码={result.returncode}"))
    if PERMISSION_GAPS:
        print(f"=== {len(PERMISSION_GAPS)} 项因 403 权限缺口未执行，不计为清理成功 ===")
    if FAILURES:
        sys.exit(f"{len(FAILURES)} 项删除失败（非 403），详见上方 ::error:: 行")


# ------------------------------------------------------------------ artifact / run

def clean_actions() -> None:
    """每仓 artifact 最多保留 5 个；每工作流 run 最多保留 5 条。

    删除 workflow run 会连带删除它的 artifacts。为不丢版本号源，每条工作流最新未过期
    artifact 的所属 run 必须占一个保留名额；当日首条取号锚和本次 run 也占名额，
    其余名额才按最近时间填充。artifact 本身仍按全仓 created_at 排序，不按名称分类。
    """
    runs = api_list(f"repos/{REPO}/actions/runs?per_page=100",
                    ".workflow_runs[] | {id,path,event,status,run_number,run_started_at,created_at}")
    artifacts = api_list(f"repos/{REPO}/actions/artifacts?per_page=100",
                         ".artifacts[] | {id,name,created_at,expired,workflow_run}")
    live = [row for row in artifacts if row.get("expired") is not True]
    owners = latest_artifact_owners(live, runs)
    by_workflow: dict[str, list[dict]] = defaultdict(list)
    for row in runs:
        by_workflow[row.get("path") or ""].append(row)

    print(f"=== {PROJECT} 清理：{MODEL}；artifact 全仓最多 {KEEP_ARTIFACTS} 个（只按 created_at）；"
          f"run 每工作流最多 {KEEP_RUNS} 条（最新产物所属 run 与当日锚占名额）；本次运行 {RUN_ID} ===")

    # run：最新产物所属 run、当日首条锚、本次运行优先；其余名额按最近时间填满。
    # 文件已从默认分支删除的历史工作流不保留旧 run（本次运行自身仍留到结束）。
    for path, rows in sorted(by_workflow.items()):
        keep = KEEP_RUNS
        if not path:
            keep = KEEP_RUNS
        elif not workflow_file_exists(path):
            keep = 0
            print(f"工作流文件已删除：{path}（默认分支上取不到）→ 清理历史运行")
        anchor_id = pinned_anchor(rows, NOW)
        pins: set[int] = set()
        for owner in owners.get(path, []):
            if keep > 0:
                pins.add(int(owner["run_id"]))
                print(f"钉住[run] {path} 最新版本产物 {owner['name']} 的所属运行 id={owner['run_id']} "
                      "（防止删 run 连带删除版本号源）")
        if keep > 0 and anchor_id is not None:
            print(f"钉住[run] {path} 当日首条 id={anchor_id}（占保留名额）")
        keep_ids, victims = keep_runs(rows, keep, anchor_id, str(RUN_ID), pins)
        effective_limit = max(keep, 1 if any(int(row["id"]) == int(RUN_ID) for row in rows) else 0)
        for row in rows:
            if row["id"] in keep_ids:
                print(f"保留[run] {path} {stamp(row)} run_number={row['run_number']} "
                      f"id={row['id']}（保留 {len(keep_ids)}/{effective_limit}）")
        for row in victims:
            label = (f"{path} {stamp(row)} run_number={row['run_number']} id={row['id']} "
                     f"status={row['status']}")
            if row["status"] != "completed":
                plan("run", f"repos/{REPO}/actions/runs/{row['id']}/cancel", label,
                     method="POST", verb="取消")
            else:
                plan("run", f"repos/{REPO}/actions/runs/{row['id']}", label)

    # artifact：全仓口径，一条判据。
    mine = [row for row in live if (row.get("workflow_run") or {}).get("id") == RUN_ID]
    pool = [row for row in live if (row.get("workflow_run") or {}).get("id") != RUN_ID]
    pool.sort(key=lambda row: (row["created_at"], row["id"]), reverse=True)
    room = max(KEEP_ARTIFACTS - len(mine), 0)
    kept, victims = pool[:room], pool[room:]

    for row in mine:
        print(f"保留[artifact] {row['created_at']} {row['name']} id={row['id']}（本次运行刚产出）")
    for row in kept:
        print(f"保留[artifact] {row['created_at']} {row['name']} id={row['id']}")
    for row in victims:
        plan("artifact", f"repos/{REPO}/actions/artifacts/{row['id']}",
             f"{row['created_at']} {row['name']} id={row['id']} 判据=按 created_at 最旧")

    print(f"artifact：全仓未过期 {len(live)} 个，保留 {len(kept) + len(mine)} 个，"
          f"{'删除' if APPLY else '将删'} {len(victims)} 个")
    print(f"run：{'删除' if APPLY else '将删'} "
          f"{sum(1 for i in PENDING if i['kind'] == 'run' and i['verb'] == '删除')} 条，"
          f"{'取消' if APPLY else '将取消'} "
          f"{sum(1 for i in PENDING if i['kind'] == 'run' and i['verb'] == '取消')} 条")


# ------------------------------------------------------------------ Release / tag

def clean_releases() -> None:
    releases = api_list(f"repos/{REPO}/releases?per_page=100",
                        ".[] | {id,tag_name,name,created_at,published_at}")
    tags = api_list(f"repos/{REPO}/tags?per_page=100", ".[] | {name}")
    ordered = sorted(releases,
                     key=lambda row: (row.get("published_at") or row.get("created_at") or "", row["id"]),
                     reverse=True)
    kept, extra = ordered[:KEEP_RELEASES], ordered[KEEP_RELEASES:]
    print(f"=== {PROJECT} Release/tag 清理：{MODEL}；Release 保留 {KEEP_RELEASES} 个 ===")
    for row in kept:
        print(f"保留[release] id={row['id']} tag={row.get('tag_name')} name={row.get('name')}")
    # tag 只跟它自己的 Release 走：被判删的 Release 的 tag 一并删，其余 tag 一个都不碰。
    # 不按名字前缀猜归属——2026-11-01 之前按前缀判断，`SelfFontProbe-dev-1`（大小写不同）
    # 和 `probe-dev-1`（完全没有项目名前缀）永远匹配不上 `Selffont-`，于是既不保留也不删除，
    # 悬在规则之外；反过来前缀一旦写宽，别的项目的 tag 也会被当成自家的。精确对应不需要猜。
    doomed_tags = {row.get("tag_name") for row in extra if row.get("tag_name")}
    DOOMED_TAGS.clear()
    DOOMED_TAGS.update(doomed_tags)
    for row in extra:
        plan("release", f"repos/{REPO}/releases/{row['id']}",
             f"id={row['id']} tag={row.get('tag_name')} name={row.get('name')}")
    for row in tags:
        name = row["name"]
        if name in doomed_tags:
            plan("tag", f"repos/{REPO}/git/refs/tags/{quote(name, safe='')}",
                 f"name={name}（随其 Release 一起删）", tag=name)
        else:
            print(f"保留[tag] {name}（没有对应的被删 Release）")


def verify() -> None:
    """清理后复核：数量仍超限且本轮没有 403 缺口，就当轮失败，不把没删成说成清理成功。"""
    if not APPLY:
        return
    if SCOPE == "actions":
        artifacts = api_list(f"repos/{REPO}/actions/artifacts?per_page=100",
                             ".artifacts[] | {id,name,workflow_run}")
        left = [row for row in artifacts if row.get("expired") is not True]
        for attempt in range(3):
            if len(left) <= KEEP_ARTIFACTS or PERMISSION_GAPS:
                break
            print(f"复核：读到 {len(left)} 个，超过 {KEEP_ARTIFACTS}；等 5 秒重读（第 {attempt + 1}/3 次）")
            time.sleep(5)
            artifacts = api_list(f"repos/{REPO}/actions/artifacts?per_page=100",
                                 ".artifacts[] | {id,name,created_at,expired,workflow_run}")
            left = [row for row in artifacts if row.get("expired") is not True]
        gap = any(kind == "artifact" for kind, _, _ in PERMISSION_GAPS)
        print(f"复核：artifact 全仓剩 {len(left)} 个（上限 {KEEP_ARTIFACTS}，不分前缀）")
        if gap:
            print("复核未完成：artifact 清理遇到 403 权限缺口，未把未删对象描述成清理成功。")
        elif len(left) > KEEP_ARTIFACTS:
            FAILURES.append(("artifact", "清理后数量", f"实际剩 {len(left)} 个，超过 {KEEP_ARTIFACTS}"))
        runs = api_list(f"repos/{REPO}/actions/runs?per_page=100",
                        ".workflow_runs[] | {id,path,status}")
        per_workflow: dict[str, list[dict]] = defaultdict(list)
        for row in runs:
            per_workflow[row.get("path") or ""].append(row)
        cancel_gap = any(kind == "run" for kind, _, _ in PERMISSION_GAPS)
        for path, rows in sorted(per_workflow.items()):
            active = [row for row in rows if row["status"] != "completed" or row["id"] == RUN_ID]
            print(f"复核：{path} 当前剩 {len(rows)} 条（上限 {KEEP_RUNS}；其中未完成/本次运行 "
                  f"{len(active)} 条）")
            if cancel_gap:
                print(f"复核未完成：{path} 的运行清理遇到 403 权限缺口。")
            elif len(rows) > KEEP_RUNS + len(active):
                FAILURES.append(("run", path, f"清理后仍有 {len(rows)} 条，超过 {KEEP_RUNS}"))
    else:
        releases = api_list(f"repos/{REPO}/releases?per_page=100", ".[] | {id,tag_name}")
        tags = api_list(f"repos/{REPO}/tags?per_page=100", ".[] | {name}")
        orphans = [row for row in tags if row["name"] in DOOMED_TAGS]
        gap = any(kind in ("release", "tag") for kind, _, _ in PERMISSION_GAPS)
        print(f"复核：Release 剩 {len(releases)} 个（上限 {KEEP_RELEASES}）；被删 Release 的残留 tag {len(orphans)} 个")
        if gap:
            print("复核未完成：Release/tag 清理遇到 403 权限缺口，未把未删对象描述成清理成功。")
        else:
            if len(releases) > KEEP_RELEASES:
                FAILURES.append(("release", "清理后数量", f"实际剩 {len(releases)} 个"))
            for row in orphans:
                FAILURES.append(("tag", row["name"], "清理后仍然存在"))
    if FAILURES:
        for kind, label, reason in FAILURES:
            print(f"::error::清理后仍超限[{kind}] {label}：{reason}")
        sys.exit(f"{len(FAILURES)} 项清理复核未通过")


def main() -> None:
    if SCOPE == "actions":
        clean_actions()
    else:
        clean_releases()
    execute()
    verify()


if __name__ == "__main__":
    main()
