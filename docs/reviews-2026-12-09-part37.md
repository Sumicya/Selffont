# 2026-12-09 会话记录：CHANGELOG 新增两条（待并入 CHANGELOG.md 顶部后删本文件）

> CHANGELOG.md 全文 496,599 B，超出本轮推送通道的单次调用能力（MCP 文件工具按全量替换上传）。两条新记录先落这里，下次有通道时原样并进 CHANGELOG.md 顶部、删本文件。以下为 CHANGELOG 记录原文，一字不改。

## 2026-12-09　文档重构：README 收敛四件事、删 TODO、清死引用（代码不动）

- 删根 `TODO.md`（规范 §15 禁 TODO），待办并入本条：Via 代码块 Unicode 18 符号豆腐待定位（U+1DB00..U+1DB1C，COLR 文件已挂仍豆腐，代码块字族与实际覆盖待查）；Selfrounds 自研字件未合格不出，需求见 `docs/design-principles.md`；不改行高（格子差 96，抬 g 才会裁，不动轮廓）。
- README 重写为四件事（是什么／从哪下／怎么装／怎么删）＋项目限制：删「自研汉字」规格节（功能 2026-11-22 已全部下线，硬规则／两把尺／判据是已删功能的规格）、「还剩多少」过程表（8,347 对、IoU 等实测数据本文件已存）、「未验证项的真机清单」长表（压缩进限制）、进程内探针细节（压缩进限制）。
- 死引用清零：README 引用的 `tools/probe_position.py`（文件不存在）删；`requirements.txt` 里指向已删 `tools/maruko_skeleton.py` 的注释改为现实消费者；`skia-pathops` 全仓 0 处 import（装多用少，盲区清单点名的差集人工核对）从 requirements.txt 删除。
- 代码不动：`build.py` 死码 0、自检 27/28（`coverage_ledger` 一项在沙箱因 GitHub API 限流 403 失败，CI 带 token 可过）。改前 `wc -l`：README 354、CHANGELOG 4844、requirements 22。

## 2026-12-09　更正：行高口径以产物 880/−216 为准（早先 930/−250 条作历史）

同日早先条目「对齐…930/−250」与产物不符：`build.py` 现行 `LAYOUT_ASC=880`、`BOX_ASC=974`，空壳／夹具／自检全链按 880/−216（hhea＝typo＝head＝880/−216，usWin＝974/−216；提交 282fdc9「保持矮行高 880/-216」）。规范 §2 对不上以产物为准，README 同步为该口径；930/−250 条留作历史不删。
