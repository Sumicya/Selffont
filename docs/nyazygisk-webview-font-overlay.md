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

## 版本对照（439 能通，447 不通）——源码级差异

439 = 最新 GH release **v2.7**（2026-12-06，提交 `1bb0d706`）。
447 = TG 频道构建，晚于 v2.7，包含 main 上的新改动。

同一函数 `loader/src/injector/hook.cpp` 的 `unshare` 钩子，两个版本对比：

**v2.7（439，`1bb0d706`）**

```cpp
DCL_HOOK_FUNC(static int, unshare, int flags) {
    int saved_errno = errno;
    if (g_ctx && (flags & CLONE_NEWNS) && !(g_ctx->flags & SERVER_FORK_AND_SPECIALIZE)) {
        bool should_unmount = !(g_ctx->info_flags & (PROCESS_IS_MANAGER | PROCESS_GRANTED_ROOT)) &&
                              (g_ctx->flags & DO_REVERT_UNMOUNT);
        if (!should_unmount && g_hook->zygote_unmounted_times > 0) {
            ZygiskContext::update_mount_namespace(zygiskd::MountNamespace::Root);
        }
        bool is_zygote_clean =
            g_hook->zygote_unmounted_times > 0 && g_hook->zygote_traces.size() == 0;
        if (should_unmount && !is_zygote_clean) {
            ZygiskContext::update_mount_namespace(zygiskd::MountNamespace::Clean);
        }
    }
    errno = saved_errno;
    return old_unshare(flags);      // ← 之后什么都不做
}
```

**main（447 及之后）**

```cpp
DCL_HOOK_FUNC(static int, unshare, int flags) {
    int saved_errno = errno;
    bool clean_after_unshare = false;                                    // ← 新增
    if (g_ctx && (flags & CLONE_NEWNS) && !(g_ctx->flags & SERVER_FORK_AND_SPECIALIZE)) {
        bool should_unmount = ...;
        if (!should_unmount && g_hook->zygote_unmounted_times > 0) {
            ZygiskContext::update_mount_namespace(zygiskd::MountNamespace::Root);
        }
        bool is_zygote_clean = ...;
        if (should_unmount) {
            if (!is_zygote_clean) {
                ZygiskContext::update_mount_namespace(zygiskd::MountNamespace::Clean);
            }
            clean_after_unshare = true;                                  // ← 新增
        }
    }
    errno = saved_errno;
    const int ret = old_unshare(flags);
    if (ret == 0 && clean_after_unshare) {                               // ← 新增
        ZygiskContext::clean_module_mount_traces();                      // ← 新增
    }
    return ret;
}
```

**差异的意义**：

- v2.7 只做 `setns()` 到事先缓存好的干净命名空间（`MountNamespace::Clean`）。
  而 `abort_zygote_unmount()` 里的 `/font` 救援会让 zygote 的卸载被取消，
  `zygiskd/src/mount.rs` 生成那个缓存命名空间时**没有摘干净的字体覆盖**，
  所以 setns 过去仍能看到 `/system/fonts`。
- main 新增的 `clean_module_mount_traces()` 是**进入 unshare 之后主动 `umount2()`**，
  逐个摘 `check_zygote_traces()` 找到的模块挂载，**没有任何字体豁免**。
  这一层绕过了 `/font` 救援，于是 WebView 子进程再也看不到字体覆盖。

`clean_module_mount_traces()` 在 v2.7 的 `module.cpp` 里**不存在**（全文 grep 无此符号）。

### 回归点：`d09fb454`（2026-12-13，PR #91）

```
fix(monitor,injector): add cooperative bootstrap deadline and isolate late mount cleanup (#91)
loader/src/injector/hook.cpp    +18 -3
loader/src/injector/module.cpp  +30 -0
```

该提交的 patch 里新增的正是这几行：

```diff
+    bool clean_after_unshare = false;
+            clean_after_unshare = true;
+    if (ret == 0 && clean_after_unshare) {
+        ZygiskContext::clean_module_mount_traces();
```

`module.cpp` 的 `+30` 就是 `clean_module_mount_traces()` 这个函数本身。

⇒ **回归点是 `d09fb454`，不是 `webview_zygote → DO_REVERT_UNMOUNT`**
（那条 v2.7 就有，439 上能正常显示替换后的字体）。

这个提交的意图（从注释看）是修「模块在扫描轮次跑完之后才 bind-mount 上去，于是
在 DenyList 进程里仍然可见」这一类**泄漏**。代价是：**任何在扫描之后挂载的覆盖都会被摘**，
字体模块正好属于这一类，而 `clean_module_mount_traces()` 里没有 `/font` 豁免。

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

- NyaZygisk `439` = **最新 GH release v2.7**（2026-12-06，`1bb0d706`）——此版本上 WebView 里汉字**是**被替换的
- NyaZygisk `447` = TG 频道构建，晚于 v2.7（具体提交未知）
- 结论：这是 **v2.7 之后的回归**，回归点在 `unshare` 钩子新增的 `clean_after_unshare` 分支
- KernelSU，ColorOS 17.0，Android SDK 37，arm64-v8a

如果需要，我可以补 `logcat`（`ZygiskContext|zygiskd|MountNamespace|unmount` 过滤）或指定提交下的复现脚本。
