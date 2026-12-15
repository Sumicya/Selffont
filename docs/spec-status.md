# 规范文件状态（查证记录，不是规范本身）

| 项 | 值 |
| --- | --- |
| 指针路径 | `selfs/GLOBAL.md` |
| 实际位置 | **独立仓库 `Sumicya/selfs`，文件 `GLOBAL.md`**（不是本仓的 `selfs/` 目录） |
| 提交 | `a51b94b8b97ca818e83967fd4884bfb24c172fda`（`selfs` 仓 `arena/b32f671f-selfs` head，2026-12-14T17:00:58+08:00；无 open 规范 PR，所有 heads 里提交时刻最新者，`main` head `1c66e160`（2026-12-13T22:28:18+08:00）早于它） |
| blob | `3cea9ebac346b37d87ed20cd1ad96bb81d77ad6e` |
| 字节 | 11773（`wc -c`） |
| 首行 | `# Sumicya 规范` |
| 中行 | `- **15 写**：结论第一句。…`（第 25 行，N=51，floor(N/2)） |
| 末行 | `` `LICENSE` 用 GPL-3.0 全文（35,149 B），包内附一份，新仓当轮补。改了上游要写改了哪、什么日期。README 禁写「仅供学习交流」「禁止商用」。字体按 OFL-1.1。新仓当轮开 `--delete-branch-on-merge`。`` |
| 采样时刻 | 2026-12-15T18:45:54+08:00（收尾复取；开头 18:41:10+08:00 同读数） |
| 上一读 | `c84adc066ef86c99d40cca1b00300b1b865c3b49`／10322 B（两读之间 selfs 新提交 9 个，`ahead_by` 实测；读数随之刷新） |

## 更正（§18：黑历史不删，更正另起一条）

**旧结论（2026-11-26 早先写入本文件）**：称 `selfs/GLOBAL.md`「从未在任何一次提交里存在过」。

**更正**：文件在 `Sumicya/selfs`。旧结论作废。

**旧口径（2026-12-08 读数同框写过）**：生效提交＝无 open 规范 PR 则 `main`。

**更正**：现行 §2 是「无则取所有 `heads` 里提交时刻最新的那一个，**不退回 `main`**」。旧口径作废：本轮生效提交因此取 `arena/b32f671f-selfs` 的 `a51b94b`（2026-12-14T17:00:58+08:00），不是 `main` 的 `1c66e16`（2026-12-13T22:28:18+08:00）。

## 现行处置

1. 生效提交＝有 open 规范 PR 取其 head（多个取 `updated_at` 最近，同刻取编号大的）；无则取所有 `heads` 里提交时刻最新的那一个，不退回 `main`（本轮 `a51b94b`）。
2. 本文件读数：`gh api repos/Sumicya/selfs/branches --jq '.[] | .name + " " + .commit.sha'`（对照各 head 提交时刻定生效提交）；`gh api 'repos/Sumicya/selfs/contents/GLOBAL.md?ref=<生效提交>' -H 'Accept: application/vnd.github.raw' | wc -c`。
