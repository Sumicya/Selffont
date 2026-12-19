# 规范文件状态（查证记录，不是规范本身）

| 项 | 值 |
| --- | --- |
| 指针路径 | `selfs/GLOBAL.md` |
| 实际位置 | **独立仓库 `Sumicya/selfs`，文件 `GLOBAL.md`** |
| 生效分支 | `main`（已查全部 heads，仅 main；open 规范 PR 为 0） |
| 提交 | `36f7f46a8cd48729b891dec320ab52d2f51aeadf` |
| blob | `097ad329bb51fe96c6b1522962a1aaf410ea419b` |
| 字节 | 19,021（`wc -c`） |
| 首行 | `# Sumicya 规范`（第 1 行） |
| 中行 | `- CHANGELOG.md 记录现行决定与历史。历史记录不作为现行规则例外；错误更正另起新条，不删除旧记录。禁止 TODO 和过程表。`（第 77 行，floor(N/2)） |
| 末行 | `新仓当轮启用 --delete-branch-on-merge。`（第 154 行；文件末尾有换行） |
| 采样时刻 | 2026-12-18T20:11:00+08:00 |
| Ponytail Ultra | `DietrichGebert/ponytail/skills/ponytail/SKILL.md`，blob `d64edd32265ba21cbf5270158f04e97d96925f27`，3,496 字符，53 行；已读全文。 |


## 更正（2026-12-17：规范指针刷新）

**旧状态（2026-12-15 收尾读数）**：生效提交为 `arena/b32f671f-selfs` 的 `a51b94b`，GLOBAL.md 为 11,773 B。

**更正**：2026-12-17 复核 `Sumicya/selfs` 全部分支仅 `main`，无 open PR；生效提交现为 `2386e8e82c24a3e39f2c4225a5f950a2413c24d2`，blob `e9cb261d964362e61de09e1241b045808295aa1f`，18,603 B。按 §2 重新采样并更新上表；旧读数保留作历史，不再作为现行规范。

## 更正（§18：黑历史不删，更正另起一条）

**旧结论（2026-11-26 早先写入本文件）**：称 `selfs/GLOBAL.md`「从未在任何一次提交里存在过」。

**更正**：文件在 `Sumicya/selfs`。旧结论作废。

**旧口径（2026-12-08 读数同框写过）**：生效提交＝无 open 规范 PR 则 `main`。

**更正**：现行 §2 是「无则取所有 `heads` 里提交时刻最新的那一个，**不退回 `main`**」。旧口径作废：本轮生效提交因此取 `arena/b32f671f-selfs` 的 `a51b94b`（2026-12-14T17:00:58+08:00），不是 `main` 的 `1c66e16`（2026-12-13T22:28:18+08:00）。

## 现行处置

1. 本轮已查 Sumicya/selfs 的全部 heads 与 open PR：仅有 main，open PR 为 0；按 GLOBAL.md §1，当前生效提交为 2386e8e82c24a3e39f2c4225a5f950a2413c24d2，不再沿用历史 a51b94b。
2. 当前读证：GLOBAL.md blob e9cb261d964362e61de09e1241b045808295aa1f，18,603 B；采样时刻 2026-12-17T11:53:00+08:00。
3. 复核命令：gh api repos/Sumicya/selfs/branches；gh api 'repos/Sumicya/selfs/pulls?state=open'；gh api 'repos/Sumicya/selfs/contents/GLOBAL.md?ref=2386e8e82c24a3e39f2c4225a5f950a2413c24d2' -H 'Accept: application/vnd.github.raw' | wc -c。


## 更正（2026-12-18：生效规范指针刷新）

**旧读数**：2026-12-17 的 `2386e8e82c24a3e39f2c4225a5f950a2413c24d2`，GLOBAL.md blob `e9cb261d964362e61de09e1241b045808295aa1f`，18,603 B。

**现行读数**：复核 `Sumicya/selfs` 全部 branches 仅 `main`，open PR 为 0；最新 heads 提交为 `36f7f46a8cd48729b891dec320ab52d2f51aeadf`（2026-12-17T13:37:25Z）。GLOBAL.md blob `097ad329bb51fe96c6b1522962a1aaf410ea419b`，19,021 B。采样时刻 2026-12-18T20:11:00+08:00。

复算：`gh api 'repos/Sumicya/selfs/contents/GLOBAL.md?ref=36f7f46a8cd48729b891dec320ab52d2f51aeadf' -H 'Accept: application/vnd.github.raw' | wc -c`。
