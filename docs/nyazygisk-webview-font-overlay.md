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

## 已排除的

- 不是排除列表：`config.prop` 里 `exclude_apps` / `exclude_unmount` 都没有，WebUI 里也没排除该应用。
- 不是挂载形态：模块挂载点里**明确含** `/system/fonts`，`target.find("/font")` 应该命中。
- 不是字体文件：同一批字件在系统界面被正常使用。
- 不是 `skia` 开关：`/system/etc/fonts.xml` 里我们的行确实写进去了（2 行，10/10 字件可读）。

## 推测的原因（请确认）

`loader/src/injector/module.cpp` 里那条 `/font` 救援（`abort_zygote_unmount()`）：

```cpp
bool has_font_overlay = std::any_of(traces.begin(), traces.end(), [](const mount_info &trace) {
    return trace.target.find("/font") != std::string::npos;
});
if (has_font_overlay) {
    LOGV("abort unmounting zygote: font overlay detected");
    return true;
}
```

看起来**只保护 zygote 自己**，因为它只在 `nativeForkAndSpecialize_pre` 这条路上被调用。
而 `webview_zygote` 走的是另一条：

`module.cpp:547`
```cpp
if (process != nullptr && strcmp(process, "webview_zygote") == 0) {
    flags |= DO_REVERT_UNMOUNT;
}
```

这个标志在 `loader/src/injector/hook.cpp` 的 `unshare` 钩子里生效（`:164-174`）：

```cpp
if (should_unmount) {
    if (!is_zygote_clean) {
        ZygiskContext::update_mount_namespace(zygiskd::MountNamespace::Clean);
    }
    clean_after_unshare = true;
}
...
if (ret == 0 && clean_after_unshare) {
    ZygiskContext::clean_module_mount_traces();
}
```

而 `clean_module_mount_traces()`（`module.cpp:772`）里**没有任何字体豁免**：

```cpp
auto traces = check_zygote_traces(g_ctx->info_flags, 0);
if (traces.empty()) return false;
for (const auto &trace : traces) {
    umount2(trace.target.c_str(), MNT_DETACH);   // 无条件
}
```

所以只要进程是 `webview_zygote`，字体覆盖就必定被摘掉，
上面那条 `/font` 救援根本走不到。

## 期望行为

字体/资源覆盖类模块（Magisk/KSU overlay 到 `/system/fonts` 这类）在 WebView 渲染进程里也应可见。

## 可考虑的修法（你们判断）

1. 在 `clean_module_mount_traces()` 里加与 `abort_zygote_unmount()` 同源的 `/font` 豁免；
2. 或把 `webview_zygote` 从 `DO_REVERT_UNMOUNT` 里摘出来（代价是回到 `3a3f7d08` 之前那个
   「隔离进程之间挂载视图不一致」的状态）；
3. 或提供按挂载路径的白名单（`/system/fonts`、`/system/etc/fonts.xml` 等），让字体类覆盖不被摘。

## 环境

- NyaZygisk：由 TG 频道构建，构建号 `447`（不在 GitHub release 列表里，无法对应到具体提交）
- 上一版 `439`（同渠道）上 WebView 里汉字**是**被替换的，说明这条路曾经能通
- KernelSU，ColorOS 17.0，Android SDK 37，arm64-v8a

如果需要，我可以补 `logcat`（`ZygiskContext|zygiskd|MountNamespace|unmount` 过滤）或指定提交下的复现脚本。
