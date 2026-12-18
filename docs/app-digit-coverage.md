# 天气／日历数字、WebView 与垂直居中调查

采样基线：Selffont main，2026-12-18。本文区分源码已证实、历史真机观测和仍需设备证据的部分。

## 结论先行

- 天气／日历数字不能通过把 `zdigit` 与 `zdigit-for-medium` 全局塞进 `PRIMARY_FAMILIES` 来修。2026-12-09 的历史真机记录显示，这样接管会使锁屏数字上移，而且日历图标仍不变；这说明锁屏数字、日历图标和天气数字并非已证明共用同一 Typeface 家族。两个别名当前不应全局接管。
- WebView 的问题与字体字形覆盖、行度量是两条不同链路。Chromium/WebView 的 Skia 读取 `/system/etc/fonts.xml`；Java/Minikin 读取 `font_fallback*.xml` 等框架配置。即使系统界面已换字，WebView 子进程看不到挂载时仍不会换字。
- NyaZygisk 处理挂载命名空间。现有证据不能支持在 Selffont 中改字形或调 metrics 来修 WebView。需要按设备上的 NyaZygisk 二进制版本和 `webview_zygote` 进程视图确认；若子进程拿到 Clean namespace，修复点在 NyaZygisk 上游。
- 「不居中」必须分成字体行框/基线偏移与应用图标/Drawable 内部留白两类。已有真机记录表明 Bilibili 行图标与文字的差异不是 metrics 能修的；hcenter 档只移动 16/1000 em，视觉上几乎不可见。不得再用全局改 hhea/typo 去碰运气。

## 天气与日历数字

历史决策（CHANGELOG 2026-12-09）：接管 `zdigit` / `zdigit-for-medium` 曾导致锁屏数字上抬，日历图标未变化，因此两族被移出 `PRIMARY_FAMILIES`。这是反对「全局接管」的设备观测，不等于证明天气或日历应用永远不会使用这两个家族。

下一步必须先从目标设备读取：
1. 系统实际生效的 `fonts.xml`、`font_fallback*.xml`、`fonts_base*.xml`、`fonts_ule*.xml` 中数字/天气/日历/时钟相关 family 名及 font 节点。
2. 天气与日历应用进程的命令行、进程挂载视图，以及它们能否看到 Selffont 字件。
3. 目标数字的截图和应用/系统版本。截图应同时包含未替换的相邻数字作参照。

新增只读探针：`tools/sf-app-fonts.sh`。它列出 OEM 数字类 family、`zdigit` 别名和天气／日历／SystemUI 进程的字体挂载可见性。它只证明配置与挂载可见性，不能单独证明 App 最终选择了哪个 Typeface；在取得实际设备输出前，不把覆盖率写成 100%，也不对 OEM 字族做全局覆盖。

## WebView 与 NyaZygisk

已知的字体路径：
- Android 框架：`font_fallback*.xml`、ColorOS 的 `fonts_base.xml` / `fonts_ule.xml`。
- Skia：`/system/etc/fonts.xml`，Flutter 与 Chromium/WebView 会走这条路径。

已知的命名空间路径：
- `webview_zygote` 可经 NyaZygisk 的 `DO_REVERT_UNMOUNT` 进入 Clean mount namespace。
- `abort_zygote_unmount()` 中检测字体 overlay 的保护针对 zygote 自身，不等于保护 WebView 子进程。
- NyaZygisk 含 `d09fb454` 的构建会在 unshare 后调用 `clean_module_mount_traces()`，该清理没有 `/font` 豁免。此时模块挂载可在 init 与 shell 视图中存在，却在 WebView 子进程中消失。
- 历史 439、447、449 的源码/真机记录并不能替代当前装机二进制哈希；版本号相同也不足以确定分支构建来源。

设备验收用 `tools/sf-fonts.sh`：先打开出问题的网页，再以 root 运行；重点看 init、shell 与 `webview_zygote` / `sandboxed_process` 三处的 `/system/etc/fonts.xml` 和 `/system/fonts`。若网页进程看不见 Selffont，停止修改字体侧；若看得见，再检查页面 CSS 与自带 webfont。

外部边界：NyaZygisk issue 需要在其仓库由有权限的维护者/用户提交。本仓不应伪造上游 issue 已创建，也不应擅自修改第三方代码或声称问题已修复。

## 居中验收

每个问题分别记录：
- 字件度量：hhea、OS/2 typo、usWin、fsSelection、head bbox，以及引擎实际选用的度量表。
- 应用几何：TextView/Compose 行高、baseline、includeFontPadding、图标 Drawable 的 viewport 与内部透明边距。
- 视觉证据：同一设备、同字号、同一行基线截图；不能用字形 bbox 中心代替控件中心。

不允许仅因天气/日历某个数字看起来偏上或偏下就全局更改主字体 metrics。若只有特定 app/特定 family 异常，应定位该 family 或控件布局；若所有 app 同方向偏移，才重新检查生效字件与行度量。

## 本轮状态

探针已加入仓库。当前没有新的天气/日历真机输出，也没有本轮截图，因此这两个应用的最终 Typeface 选择与垂直居中原因仍待设备证据；WebView 的 NyaZygisk 命名空间风险已有源码与历史真机证据，但仍需核对当前装机二进制。
