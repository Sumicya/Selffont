# 447 到底是什么版本：日志推翻了原 issue 的「439 能通 447 不通」

2026-12-14 主人交来的真机 KernelSU bugreport
（`KernelSU_bugreport_2026-12-14_18_58.tar.gz`）里有 `modules.json`，
它给出了此前「提交未知」的那个版本的**确切值**：

```
zygisksu | v2.7 (447-38cb3b7-release) | JingMatrix, NkBe | enabled=true
```

（`module/build.gradle.kts:68` 的写法是 `versionName ($verCode-$commitHash-$variant)`，
所以 447 = 版本号 447、提交 `38cb3b7`、release 变体。）

## 事实一：38cb3b7 早于 d09fb454

`compare/38cb3b7...d09fb454` → **ahead=2, behind=0**。两个提交是：

```
c624e58  fix(compat): support Linux 3.4 and pre-3.17 kernels without ...
d09fb45  fix(monitor,injector): add cooperative bootstrap deadline and isolate late mount cleanup (#91)
```

`38cb3b7` 上 `loader/src/injector/hook.cpp` 里 `clean_module_mount_traces` / `clean_after_unshare`
**出现 0 次**（grep 实测）；`d09fb454` 里出现 1 次。
→ **主人现在装的 447 不含 PR #91 的那个改动**。

## 事实二：v2.7(439) 与 447 的 `zygiskd/src/mount.rs` 一字不差

```
md5(collect_unmount_targets @ 1bb0d706) = 4b962bd54ea7923f2ef75a0d91105804
md5(collect_unmount_targets @ 38cb3b7)  = 4b962bd54ea7923f2ef75a0d91105804
diff 全文 0 行
```

而且那份 `collect_unmount_targets` 的判据是

```rust
let should_unmount = info.root.starts_with("/adb/modules")
    || path_str.starts_with("/data/adb/modules")
    || mount_source_str.map_or(false, |source| root_sources.contains(&source))  // ["magisk","KSU","APatch","kpatch"]
    || (ksu_module_source.is_some() && info.mount_source == ksu_module_source);
```

主人 `mounts.txt` 里 fonts overlay 的 mount source 正是 `KSU`：

```
272 28 0:146 / /system/fonts ... - overlay KSU ro,seclabel,lowerdir=.../selffont/system/fonts:/system/fonts
```

→ **v2.7(439) 也会把 `/system/fonts` 摘掉**（同一份 `mount.rs`、同一个 `"KSU"` 命中）。
它**没有**任何 `/font` 豁免（grep 无）。

## 所以原 issue 的这条论证站不住

原稿写：「439（v2.7）能通、447 不通 ⇒ 回归点 = `d09fb454`（PR #91）」。
按上面两条事实：

1. 447 在 `d09fb454` **之前**，它根本没进 PR #91 的改动 → 「447 含新改动」不成立；
2. 439 与 447 的 `mount.rs` 逐字节相同、都含 `"KSU"` 源命中 → 二者不该有字体可见性的差别。

**「439 能通」这个观察本身需要重新确认**：它是主人早先的目测结论（「之前 WebView 里汉字是被替换的」）。
若它成立，那么问题不在「447 引入了什么」，而在「**为什么 439 同样会被摘却仍能看到字体**」——
那更可能是时序/机会性（`zygote_unmounted_times`、`is_zygote_clean` 的竞态），或者当时看的并不是同一批应用。
**这一点需要主人确认**：439 那次「能通」具体是哪个 App、什么时候。

## 不改原稿；给主人两个选择

1. **先确认 439 的观察**（哪个 App、什么时间、当时装的 NyaZygisk 是不是 439 本身），
   再决定 issue 怎么写；
2. 或者照现在的事实改写：去掉「回归点 = d09fb454」的断言，改为
   「v2.7(439) 与 447 的 mount 清理逻辑完全相同，**两者都可能摘掉字体 overlay**，
   请维护者确认这是不是预期行为 / 有没有 `/font` 豁免」——
   这样写**不需要**依赖 439/447 谁通谁不通。

**未改任何 issue 正文**——它现在还在 `docs/nyazygisk-webview-font-overlay.md`，未提交修改。
