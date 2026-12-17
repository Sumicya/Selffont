# 规范文件状态（查证记录，不是规范本身）

| 项 | 值 |
| --- | --- |
| 指针路径 | `selfs/GLOBAL.md` |
| 实际位置 | **独立仓库 `Sumicya/selfs`，文件 `GLOBAL.md`**（不是本仓的 `selfs/` 目录） |
| 提交 | `2386e8e82c24a3e39f2c4225a5f950a2413c24d2`（`selfs/main`；已核对所有 branches 仅 `main`，open 规范 PR 为 0） |
| blob | `e9cb261d964362e61de09e1241b045808295aa1f` |
| 字节 | 18603（`wc -c`） |
| 首行 | `# Sumicya 规范`（第 1 行） |
| 中行 | `- CHANGELOG.md 记录现行决定与历史。历史记录不作为现行规则例外；错误更正另起新条，不删除旧记录。禁止 TODO 和过程表。`（第 77 行，N=155，floor(N/2)） |
| 末行 | `LICENSE 使用 GPL-3.0 全文（35,149 B），包内附一份，新仓当轮补齐。修改上游内容时记录修改内容与日期。README 禁写「仅供学习交流」「禁止商用」。字体使用 OFL-1.1。新仓当轮启用 --delete-branch-on-merge。`（第 154 行） |
| 采样时刻 | 2026-12-17T11:53:00+08:00 |
| 上一读 | `a51b94b8b97ca818e83967fd4884bfb24c172fda`／11773 B（历史采样；本轮生效指针已从 arena 分支合并回 main） |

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
