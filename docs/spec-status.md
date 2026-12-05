# 规范文件状态（查证记录，不是规范本身）

| 项 | 值 |
| --- | --- |
| 指针路径 | `selfs/GLOBAL.md` |
| 实际位置 | **独立仓库 `Sumicya/selfs`，文件 `GLOBAL.md`**（不是本仓的 `selfs/` 目录） |
| 提交 | `b2abc138b1acc4e1e0636beed23cbf2444686a9c`（`selfs` 仓 `main`；无 open 规范 PR） |
| blob | `418abeac3376757ce79ca2a7168178232f07a172` |
| 字节 | 10179（`wc -c`） |
| 首行 | `# Sumicya 规范` |
| 中行 | `- **15 写**：结论第一句。…` |
| 末行 | `新仓当轮开 \`--delete-branch-on-merge\`。` |
| 采样时刻 | 2026-12-05T11:46:47+00:00 |
| 上一读 | `6824a3f2961954d006ffb5b004cef46adb59691e`／10331 B |

## 更正（§18：黑历史不删，更正另起一条）

**旧结论（2026-11-26 早先写入本文件）**：称 `selfs/GLOBAL.md`「从未在任何一次提交里存在过」。

**更正**：文件在 `Sumicya/selfs`。旧结论作废。

## 现行处置

1. 生效提交＝无 open 规范 PR 则 `main`（本轮 `b2abc13`）。
2. 本文件读数：`gh api repos/Sumicya/selfs/commits/main -q .sha`；`gh api repos/Sumicya/selfs/contents/GLOBAL.md -H 'Accept: application/vnd.github.raw' | wc -c`。
