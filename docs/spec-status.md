# 规范文件状态（查证记录，不是规范本身）

| 项 | 值 |
| --- | --- |
| 指针路径 | `selfs/GLOBAL.md` |
| 实际位置 | **独立仓库 `Sumicya/selfs`，文件 `GLOBAL.md`**（不是本仓的 `selfs/` 目录） |
| 提交 | `6824a3f2961954d006ffb5b004cef46adb59691e`（`selfs` 仓 `main`；无 open 规范 PR） |
| blob | `864c1f15cb37dbf7e95d06f6089a6d1762595214` |
| 字节 | 10331（`wc -c`） |
| 首行 | `# Sumicya 规范` |
| 中行 | `- **9 等**：禁 \`sleep\` 和手写循环等人、等构建、等运行。不许拿「等远端接口最终一致性」当豁免。` |
| 末行 | `新仓当轮开 \`--delete-branch-on-merge\`。` |
| 采样时刻 | 2026-12-02T02:14:00+00:00 |
| 上一读 | `e5671d8643eefb3aa5e331eb3baed165513c20ac`／9598 B |

## 更正（§18：黑历史不删，更正另起一条）

**旧结论（2026-11-26 早先写入本文件）**：称 `selfs/GLOBAL.md`「从未在任何一次提交里存在过」。

**更正**：文件在 `Sumicya/selfs`。旧结论作废。

## 现行处置

1. 生效提交＝无 open 规范 PR 则 `main`（本轮 `6824a3f`）。
2. 本文件读数：`gh api repos/Sumicya/selfs/commits/main -q .sha`；`gh api repos/Sumicya/selfs/contents/GLOBAL.md -H 'Accept: application/vnd.github.raw' | wc -c`。
