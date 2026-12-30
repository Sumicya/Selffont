# 规范文件状态（查证记录，不是规范本身）

| 项 | 值 |
| --- | --- |
| 指针路径 | `selfs/GLOBAL.md` |
| 实际位置 | **独立仓库 `Sumicya/selfs`，文件 `GLOBAL.md`** |
| 生效分支 | `main`（分支头见下） |
| 提交 | `e94c127aa4998bf86f96fc764eddb9f1e5e1d065` |
| blob | `9368537dca7034f34ceef15c1d545476be3d9c64` |
| 字节 | 20,014 B（UTF-8；复算命令见下） |
| 首行 | `# Sumicya 规范`（第 1 行） |
| 中行 | `- 项目 README（Sumicya/apk 除外，见附录 D）结构固定：首行 `# 仓库名`，空一行后直接写 `## 是什么`，再依次写 `## 从哪下`、`## 怎么装`、`## 怎么删`；标题一字不改，首行与 `## 是什么` 之间不写任何文字，不加其他二级标题。全文不超过 30 行；功能表、参数表、设计说明和排错不进 README。末行原样写 `规范：https://github.com/Sumicya/selfs/blob/main/GLOBAL.md`，不钉 SHA。不得留 AGENTS.md。README 不复制全局规则，不写版本号、同步戳、会话脚本或假引擎替身。`（第 77 行） |
| 末行 | `LICENSE 使用 GPL-3.0 全文（35,149 B），包内附一份，新仓当轮补齐。修改上游内容时记录修改内容与日期。README 禁写「仅供学习交流」「禁止商用」。字体使用 OFL-1.1。新仓当轮启用 --delete-branch-on-merge。Sumicya/apk 只存 APK 分片，不放任何其他文件。`（第 154 行；文件末尾有换行） |
| 采样时刻 | 2026-12-30T09:43:29.966+08:00 |
| Ponytail Ultra | `DietrichGebert/ponytail/skills/ponytail/SKILL.md`，blob `d64edd32265ba21cbf5270158f04e97d96925f27`，3,496 字符，53 行；已读全文。 |


## 更正（2026-12-30：生效规范指针刷新）

本轮复核 `Sumicya/selfs` 的 `main` 分支头为 `e94c127aa4998bf86f96fc764eddb9f1e5e1d065`；该提交中的 `GLOBAL.md` blob 为 `9368537dca7034f34ceef15c1d545476be3d9c64`，UTF-8 **20,014 B**、155 行。首行 `# Sumicya 规范`；第 77 行为 README 固定结构与规范主链接；第 154 行为附录 D 许可收尾，文件末尾有换行。采样时刻：2026-12-30T09:43:29.966+08:00。本轮按 §1 只以 `main` 头作为生效提交，全文已读。

复算：`gh api repos/Sumicya/selfs/commits/main --jq .sha`（期望 `e94c127aa4998bf86f96fc764eddb9f1e5e1d065`）；`gh api 'repos/Sumicya/selfs/contents/GLOBAL.md?ref=e94c127aa4998bf86f96fc764eddb9f1e5e1d065' -H 'Accept: application/vnd.github.raw' | wc -c`（期望 20014）。

## 更正（2026-12-17：规范指针刷新）

**旧状态（2026-12-15 收尾读数）**：生效提交为 `arena/b32f671f-selfs` 的 `a51b94b`，GLOBAL.md 为 11,773 B。

**更正**：2026-12-17 复核 `Sumicya/selfs` 全部分支仅 `main`，无 open PR；生效提交现为 `2386e8e82c24a3e39f2c4225a5f950a2413c24d2`，blob `e9cb261d964362e61de09e1241b045808295aa1f`，18,603 B。按 §2 重新采样并更新上表；旧读数保留作历史，不再作为现行规范。

## 更正（历史记录：黑历史不删，更正另起一条）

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


## 更正（2026-12-19：生效规范指针刷新；§7 工作分支进 main 为常设授权）

**旧读数**：2026-12-18 的 `36f7f46a8cd48729b891dec320ab52d2f51aeadf`，GLOBAL.md blob `097ad329bb51fe96c6b1522962a1aaf410ea419b`，19,021 B；采样 2026-12-18T20:11:00+08:00。本轮开始复核时该读数仍成立（PR #17 合入前）。

**现行读数**：复核 `Sumicya/selfs` 全部 heads 仅 `main`，open PR 为 0；生效提交为 `ca7857f74a4bd02df4073b1d18238f179c2da3fa`（2026-12-19T04:58:32Z，Merge pull request #17 from Sumicya/arena/ed4fda95-selfs）。GLOBAL.md blob `508ab71521ea7e241b5632555407e9c9e181cd43`，19,643 B，154 行；采样时刻 2026-12-19T13:27:00+08:00。旧读数保留作历史。

**本轮生效的实质变更（PR #17，`36f7f46a..ca7857f7`，diff 28 行）**：
1. §7 新增常设授权「工作分支必须进 main」：验收通过后当轮 `git push origin HEAD:main`；平台禁止直推 main 时从工作分支开 PR 并当轮 `gh pr merge <号> --merge`，不留 open PR；main 期间有新提交则在工作分支 `git merge origin/main` 后重新验收；交付判据 `git merge-base --is-ancestor <工作分支头> origin/main` 退出 0；不逐次审批。原「开/合 PR 默认不做」从 §7 禁做清单中移除。
2. §6／附录 B 产物保留期统一为 5 天（`retention-days: 5`），废除预览 3 天／母版 5 天分档。
3. §3 复用条款扩为「跨仓同职责的工具、清单格式与检查一并复用」；附录 D 增补 `Sumicya/apk` 只存分片、不适用 README/CHANGELOG 要求（与本仓无关）。

复算：`gh api repos/Sumicya/selfs/branches`；`gh api 'repos/Sumicya/selfs/pulls?state=open'`；`gh api 'repos/Sumicya/selfs/contents/GLOBAL.md?ref=ca7857f74a4bd02df4073b1d18238f179c2da3fa' -H 'Accept: application/vnd.github.raw' | wc -c`（期望 19643）。


## 更正（2026-12-19：arena 规范分支头前移）

**旧读数**：本文件上一版记录 `ca7857f74a4bd02df4073b1d18238f179c2da3fa`，blob `508ab71521ea7e241b5632555407e9c9e181cd43`，19,643 B，采样 2026-12-19T13:27:00+08:00。

**现行读数**：复核 `Sumicya/selfs` 全部 heads 得到 `arena/a9ad8f17-selfs` 与 `main`，两者均指向 `2cbbe89a5d7080074ff9e910cfb776ce78cc9be4`；open PR 为 0。该提交时间为 2026-12-19T06:12:39Z，按 §1 取为生效提交。GLOBAL.md blob 为 `b98d984a278933b2b0b725101e91554de1bb10b1`，18,665 B，154 行，首行 `# Sumicya 规范`，第 77 行为上表中行，第 154 行为上表末行；文件末尾有换行。采样时刻 2026-12-19T14:36:00+08:00。

复算：`gh api repos/Sumicya/selfs/branches`；`gh api 'repos/Sumicya/selfs/pulls?state=open'`；`gh api 'repos/Sumicya/selfs/contents/GLOBAL.md?ref=2cbbe89a5d7080074ff9e910cfb776ce78cc9be4' -H 'Accept: application/vnd.github.raw' | wc -c`（期望 18665）。

## 更正（2026-12-20：本轮复核，生效指针未变）

本轮重新读取规范仓库全部 heads 与 open PR：`arena/a9ad8f17-selfs`、`main` 仍共同指向 `2cbbe89a5d7080074ff9e910cfb776ce78cc9be4`，open PR 为 0。生效文件 `GLOBAL.md` blob 仍为 `b98d984a278933b2b0b725101e91554de1bb10b1`，UTF-8 字节数 18,665 B、154 行；首行、floor(N/2) 第 77 行、末行与上表一致，末尾有换行。采样时刻：2026-12-20T03:05:07+08:00。规范内容未变，本轮未修改 GLOBAL.md。

复核：`gh api repos/Sumicya/selfs/branches`；`gh api 'repos/Sumicya/selfs/pulls?state=open'`；`gh api 'repos/Sumicya/selfs/contents/GLOBAL.md?ref=2cbbe89a5d7080074ff9e910cfb776ce78cc9be4' -H 'Accept: application/vnd.github.raw' | wc -c`（期望 18665）。


## 更正（2026-12-21：生效规范指针刷新到 `9f58b1c`）

**旧读数**：2026-12-20 采样的 `c80d1b51a634472e9a6bae3eeeffeb455f4fa65f`，blob `c6468564cdc21d51420c1ce029a5c8bbe8dffb25`，18,969 B，155 行；采样 2026-12-20T18:46:00+08:00。

**现行读数**：本轮复核 `Sumicya/selfs` 全部 heads 得到 `arena/a9ad8f17-selfs` 与 `main`，两者均指向 `9f58b1cc643bd60db09539e1b4f18e3e59b681ca`；open PR 为 0。GLOBAL.md blob `672fafb9596c0fe474f65458d22bbd8abfc7ecab`，19,099 B，153 行；首行 `# Sumicya 规范`，第 76 行为上表中行（README 固定结构与末行原样句），第 153 行为上表末行（附录 D 收尾句），文件末尾有换行。采样时刻 2026-12-21T19:11:03+08:00。旧读数保留作历史。

**本轮生效的实质变更（`c80d1b5..9f58b1c`）**：§9 检讨改为每篇不少于 3,000 有效汉字、只由 Arena 会话执行、条数按用户指定逐篇写出；§7 变为快进 `git push origin HEAD:main`、不开 PR 不合并；§8 固定 README 四节结构与末行原样句（新增 apk 例外）；附录 B 固定 job 名前缀（构建*/清理）与失败摘要固定三项 Markdown 列表；§6 明确当日号算法。

复算：`gh api repos/Sumicya/selfs/branches`；`gh api 'repos/Sumicya/selfs/pulls?state=open'`；`gh api 'repos/Sumicya/selfs/contents/GLOBAL.md?ref=9f58b1cc643bd60db09539e1b4f18e3e59b681ca' -H 'Accept: application/vnd.github.raw' | wc -c`（期望 19099）。


## 更正（2026-12-28：生效规范指针刷新到 `3ce75cb`）

**旧读数**：2026-12-21 采样的 `9f58b1cc643bd60db09539e1b4f18e3e59b681ca`，blob `672fafb9596c0fe474f65458d22bbd8abfc7ecab`，19,099 B，153 行；采样时刻 2026-12-21T19:11:03+08:00。本轮会话开始时复核 `Sumicya/selfs` main 头已前移，故按 §1、§2 全量重读。

**现行读数**：生效提交 `3ce75cb9ed20899662384d3d999b77cc3b36340b`（`main` 分支头，定义见现行 §1）；GLOBAL.md blob `85602c3c8738f949f1b7ecd048cee112bc5baecd`，19,517 B，153 行；采样时刻 2026-12-28T22:50:23+08:00（+08:00）。旧读数保留作历史。

**实质变更（`9f58b1c..3ce75cb`，GLOBAL.md diff +11/−11 行；复算见下）**：§1 生效提交改为 `main` 分支头、每轮查一次 SHA、相同不重读；§2 读证简化为一行（路径、SHA、字节）；§5 死码条款措辞收紧；§7 快进 main 改为 `gh api -X PATCH .../git/refs/heads/main`（`force=false`）；§8 新增「README 全文不超过 30 行」与交付命令口径；§9 复发计篇改为按本次等级、不翻倍并修补检查；§10 提示词围栏定位为「怎么装」节唯一 text 围栏。

复算：`gh api repos/Sumicya/selfs/commits/main --jq .sha`（期望 `3ce75cb9ed20899662384d3d999b77cc3b36340b`）；`gh api 'repos/Sumicya/selfs/contents/GLOBAL.md?ref=3ce75cb9ed20899662384d3d999b77cc3b36340b' -H 'Accept: application/vnd.github.raw' | wc -c`（期望 19517）；`gh api 'repos/Sumicya/selfs/compare/9f58b1cc643bd60db09539e1b4f18e3e59b681ca...3ce75cb9ed20899662384d3d999b77cc3b36340b' --jq '.files[]|select(.filename=="GLOBAL.md")|.patch'`。
