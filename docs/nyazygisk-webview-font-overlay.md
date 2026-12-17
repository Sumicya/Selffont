## 现象

字体模块（KernelSU，overlay 挂载 `/system/fonts` + `/system/etc/fonts.xml`）对系统界面生效，
但 WebView 渲染进程看不到这些覆盖，网页仍用系统原厂字体。

系统中除 WebView 外一切正常：

```text
② 本 shell 的视图
  /system/etc/fonts.xml：Selffont- 行 2
  /system/fonts：Selffont-* 字件 1 个
  /system/etc/font_fallback.xml：7 行（system_ext 的 fonts_base.xml / fonts_ule.xml 各 7 行）

③ 进程视图
  init(1)：/system/etc/fonts.xml 里 2 行；/system/fonts 里字件 1 个
  pid 4663 [看不见] 0 行 / 0 字件  ← webview_zygote

④ 挂载点
  KSU on /system/fonts type overlay (lowerdir=…/selffont/system/fonts:/system/fonts)
  KSU on /system/etc type overlay (lowerdir=…/GGAT_10007/system/etc:…/selffont/system/etc:/system/etc)

⑤ config.prop 无 exclude_apps、无 exclude_unmount
```

## 已核实的上游事实（HSSkyBoy/NyaZygisk，GitHub 源码）

| 提交 | 日期 | 是否含 `clean_module_mount_traces` / `clean_after_unshare` |
| --- | --- | --- |
| `1bb0d706`（v2.7 release） | 2026-12-06 | 否（`module.cpp`、`hook.cpp` 均 0 处） |
| `38cb3b7` | 2026-12-11 | 否（同上） |
| `d09fb454`（PR #91，`fix(monitor,injector): … isolate late mount cleanup`） | 2026-12-13 | **是**：`hook.cpp` +18 −3，`module.cpp` +30 |

另外，上一会话的比对（**未复核**：当时的源文件已不在环境中）记录：v2.7 与 `38cb3b7` 的 `hook.cpp`、`module.cpp`、`mount.rs`、`unmount.cpp`
md5 逐一相同。若成立，则**在这四个文件的范围内，439 与 447 的源码没有差别**。

仓库里 `bc15df2` 的提交说明也写的是同一个结论：「447=v2.7(447-38cb3b7) 早于 d09fb454；
439 与 447 的 mount.rs 逐字节相同——原 issue 的回归点论证待主人确认」。

## 这意味着什么

1. **`d09fb454` 是真实存在的「unshare 之后再摘挂载」路径**，它不豁免 `/font`，
   会对 `check_zygote_traces()` 找到的每个模块挂载执行 `umount2(MNT_DETACH)`。
   它只出现在 `d09fb454` 及之后的构建里。
2. **它不能解释 447 的现象**，前提是 447 确实是 `38cb3b7`（与 439 同源）。
   之前文档说「447 是 TG 构建、含 main 新改动」，与上面的提交表矛盾，已撤回。
3. 两个版本源码相同却表现不同，说明差异在别处：装机的二进制（zygiskd、loader so）、
   模块 zip 的内容、或者启用顺序。**这一点还没有定论。**

## WebView 进程的挂载路径（v2.7 与 38cb3b7 相同）

`hook.cpp` 的 `unshare` 钩子里，带 `DO_REVERT_UNMOUNT` 的进程（`webview_zygote` 就是）在
不是管理器、没有 root 授权时，会 `update_mount_namespace(Clean)`，即 `setns()` 进事先缓存的
干净命名空间。`mount.rs` 生成那份缓存时，按 `collect_unmount_targets` 的挂载来源
（magisk / KSU / APatch / kpatch）决定摘哪些挂载。

`abort_zygote_unmount()` 里的 `/font` 救援只在 zygote 自己的路径上生效（`module.cpp`），
不覆盖 WebView 子进程。

## d09fb454 之后的路径（仅对该版本及更新的构建）

```cpp
// d09fb454: hook.cpp unshare 钩子
bool clean_after_unshare = false;
if (should_unmount) {
    if (!is_zygote_clean) update_mount_namespace(Clean);
    clean_after_unshare = true;
}
const int ret = old_unshare(flags);
if (ret == 0 && clean_after_unshare) ZygiskContext::clean_module_mount_traces();
```

`clean_module_mount_traces()` 在子进程 unshare 之后主动 `umount2()`，**没有 `/font` 豁免**。
对装有 `d09fb454` 的版本，字体覆盖会在这里被摘掉。

## 应该怎么验证（先于任何修法）

1. 在手机上确认 NyaZygisk 的实际版本与哈希：`zygiskd64` 的 sha256，与对应 release/TG 构建逐一比对。
2. 若是 `38cb3b7`：不含 `d09fb454`，问题要在别处找（先比对二进制，再看挂载来源）。
3. 若是含 `d09fb454` 的版本：回归点就是它，按下面的修法处理。

## 可考虑的修法（待上游作者判断，不是本仓库能改的）

1. 在 `clean_module_mount_traces()` 里加与 `abort_zygote_unmount()` 同源的 `/font` 豁免；
2. 或把 `webview_zygote` 从 `DO_REVERT_UNMOUNT` 里摘出来（代价是回到隔离进程之间挂载视图不一致的状态）；
3. 或提供按挂载路径的白名单（`/system/fonts`、`/system/etc/fonts.xml` 等），让字体类覆盖不被摘。

## 环境

- NyaZygisk 439 = GH release v2.7（2026-12-06，`1bb0d706`）：WebView 里汉字**是**被替换的
- NyaZygisk 447：设备模块页截图确认版本串为 `v2.7 (447-38cb3b7-release)`（2026-12-15 17:18）。
  对应 GitHub Actions 产物 `NyaZygisk-v2.7-447-38cb3b7-release`（run `48717123282`，head `38cb3b7`，成功，2026-12-11）。
  该产物不含 `d09fb454`。注意：`447` 这个编号不唯一，`447-159bf27`（2026-12-09）也存在，以 `38cb3b7` 为准。
- NyaZygisk 439：GitHub release `v2.7`，资产 `NyaZygisk-v2.7-439-release.zip`（2,035,835 B，2026-12-06），tag 指向 `1bb0d70`。
- 源码差异（`1bb0d70` → `38cb3b7` 的 blob 比对）：`injector/hook.cpp`、`injector/module.cpp`、`injector/unmount.cpp`、`zygiskd/src/mount.rs` 相同；
  不同的是 `loader/src/init_bridge/plt_hook.cpp`（+1015 −421）与 `plt_hook.hpp`（+26 −2）。这是唯一的源码层差异，因果未证实。
- 未完成：两个 zip 的二进制未能在本沙箱下载（release/Actions 存储域名不在出站白名单内），因此没有做 zip 内二进制的 sha256 比对。
- 模块页同时显示 `Zygote injection with ptrace`：注入方式为 ptrace，对 WebView 挂载视图的影响尚未核实。
- KernelSU，ColorOS 17.0，Android SDK 37，arm64-v8a
