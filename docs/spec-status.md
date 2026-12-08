# 规范文件状态（查证记录，不是规范本身）

| 项 | 值 |
| --- | --- |
| 指针路径 | `selfs/GLOBAL.md` |
| 实际位置 | **独立仓库 `Sumicya/selfs`，文件 `GLOBAL.md`**（不是本仓的 `selfs/` 目录） |
| 提交 | `c84adc066ef86c99d40cca1b00300b1b865c3b49`（`selfs` 仓 `main`；无 open 规范 PR） |
| blob | `d7ac4910b77ec20e0cf0e283dd2afa5d54a62089` |
| 字节 | 10322（`wc -c`） |
| 首行 | `# Sumicya 规范` |
| 中行 | `- **15 写**：结论第一句。…`（第 28 行，N=57，floor(N/2)） |
| 末行 | `` `LICENSE` 用 GPL-3.0 全文（35,149 B），包内附一份，新仓当轮补。改了上游要写改了哪、什么日期。README 禁写「仅供学习交流」「禁止商用」。字体按 OFL-1.1。新仓当轮开 `--delete-branch-on-merge`。`` |
| 采样时刻 | 2026-12-08T13:59:24+08:00（收尾复取；开头 13:47:06+08:00 同读数） |
| 上一读 | `b2abc138b1acc4e1e0636beed23cbf2444686a9c`／10179 B |

## 更正（§18：黑历史不删，更正另起一条）

**旧结论（2026-11-26 早先写入本文件）**：称 `selfs/GLOBAL.md`「从未在任何一次提交里存在过」。

**更正**：文件在 `Sumicya/selfs`。旧结论作废。

## 现行处置

1. 生效提交＝无 open 规范 PR 则 `main`（本轮 `c84adc0`）。
2. 本文件读数：`gh api repos/Sumicya/selfs/commits/main -q .sha`；`gh api repos/Sumicya/selfs/contents/GLOBAL.md -H 'Accept: application/vnd.github.raw' | wc -c`。
