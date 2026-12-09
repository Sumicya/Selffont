# 待办（真机探针 2026-12-07）

## 出包中

- 网页：COLR 再写 `NotoColorEmoji.ttf` 盖设备旧文件（系统目录已挂上；Via 仍豆腐）。
- Via：挡谷歌字体服务 + 清 `/data/fonts`（网页视图不读系统色字）。
- prop：Maruko Gothic。
- 不改行高（格子差 96，抬 g 才会裁；这版不动轮廓）。

## 还开

- 超宽空格：未解决。真机主字体 SPACE 为 168，Roboto 度量空壳为 500；截图为 Arena 页面，实际选字待确认。
- Via 豆腐：真机截图为 MakeFontsGreatAgain README 的代码块，包括 U+1DB00..U+1DB1C 等 Unicode 18 符号；不是仅 Emoji。COLR 文件已挂且一致，Legacy 引用缺失；代码块字族及实际覆盖待查。
- 图标下移：格子差 96。要抬 g 再收行底，和「轮廓不改」打架。
- Selfrounds：未合格，不出。需求见 `docs/design-principles.md`。
