# Selffont

Android 系统字体模块。主字体源自 [Maruko Gothic](https://github.com/max32002/maruko-gothic) 圆体母版（提交 `97e9dd4`，`CJK SC` 目录）。CJK 字形不平移、advance 保持 1000；CI 对 5 个已列明字形清除游离碎块，另按边界规则处理指定符号，并清理映射到空白字形的码位。拉丁／西里尔正侧距按原值的 0.60 收缩，随后只对 `kern` feature 追加墨距修正（下限 34）；不覆盖其他 GPOS feature。内部家族名统一为 **Selffont Rounded SC VF**（OFL 1.1）。正式包行度量对齐当前设备基线：hhea 1048/−271、typo 850/−150/200、usWin 1048/271；这来自 ColorOS 17 SysSans 的设备读数，不是通用 Android 默认值。CJK 轮廓例外与码位清理均有显式验收名单，不能概括为「轮廓和 cmap 完全不动」。字重是母版 Regular 一档，粗体由系统合成，没有真字重。本来各有自己字体的命名族（等宽／手写／小型大写等）保持原样，缺 CJK 时才落到主字体；主字体进默认区与中日韩语言区（只加不减），不要的厂商字体（MiSans）连引用一起清掉。模块 id 只许 `selffont`。自研 Selfrounds 未合格，不出。

只支持设备上至少存在一份可替换的系统字体配置：`font_fallback*.xml`、`fonts_base.xml` 或 `fonts_ule.xml`（位于 system/system_ext/product）；三类都没有就中止安装，不以 Android 版本号代替配置探测。安装器提供 Magisk / KernelSU 两种入口；Magisk 尚未真机验收。KernelSU 还须有挂载类元模块，否则模块装得上但不生效。装机核对过一台：Android 16 / OnePlus / KernelSU，配置层有命令输出为证（三份配置 `grep -c`、`/proc/mounts`），渲染层只有 2026-10-05 当次目视、未留图像；纯 AOSP 配置路径与 LSPosed 探针（代码在 `lsp/`）**未验证**，其他平台自担风险。本仓是 [MFGA](https://github.com/Numbersf/MakeFontsGreatAgain) 的 fork，只取字体资源不取代码。字体与字形源按 OFL 1.1（`OFL.txt`）、构建脚本与配置按 GPL-3.0（`LICENSE`）、第三方字库原许可（`LICENSES.md`）。设计取向与可复算判据见 `docs/design-principles.md`，完整构建历史、质量实测与本地构建命令见 `CHANGELOG.md`。遵循 [Sumicya/selfs](https://github.com/Sumicya/selfs) 最新 GLOBAL.md。

## 从哪下

**包由 CI 出，没有公开下载地址**：唯一工作流 `build.yml` 在代码推送时构建母版模块（artifact 名 `build-<五段版本>`）；手动触发并勾选 `selfrounds` 时构建自研模块（artifact 名 `selffont-<五段版本>`）。产物均为 Actions artifact（5 天过期、要登录 GitHub 取），不建 Release、不打 tag——发版是手工动作。版本号固定五段 yy.m.d.当日序号.总序号：去号内容哈希不变就跳过出包；内容变化时第四段当日号递增（跨日从 1 起），第五段总序号＝本次 GitHub Actions 的 run_number，并写入 versionCode（取数规则见 CHANGELOG.md）。产物约 100 MB：主字体 Maruko SC Regular＋Medium 静态两份约 41 MiB、补充字库约 54 MiB、配置脚本不到 0.1 MiB。

```sh
set -- $(gh api 'repos/Sumicya/Selffont/actions/artifacts?per_page=100' \
  --jq '.artifacts | map(select(((.name | startswith("build-")) or (.name | startswith("selffont-"))) and (.expired == false))) | sort_by(.created_at) | reverse | .[0] | "\(.id) \(.name)"')
test "$1" != "null" || { echo "没有可下载的模块产物" >&2; exit 1; }
curl -fL -H "Authorization: token $(gh auth token)" -o "$2.zip" \
  "https://api.github.com/repos/Sumicya/Selffont/actions/artifacts/$1/zip"
ls -l "$2.zip" && unzip -p "$2.zip" module.prop
```

## 怎么装

KSU / Magisk 装 CI 产物 `build-*`，重启。管理器安装：KernelSU → 模块 → 从存储安装 → 选解压出的 zip → 重启；Magisk：模块 → 从本地安装 → 同一个 zip。

命令行安装（Termux / adb，需 root）——先把 zip 搬到 `/data/local/tmp` 再装（`ksud` 直接读 Termux 家目录或 `/sdcard` 路径常因挂载命名空间 / SELinux 报 `No such file or directory`）：

```sh
ZIP=$(ls -t "$PWD"/build-*.zip "$PWD"/selffont-*.zip 2>/dev/null | head -1)
ls -l "$ZIP" && unzip -l "$ZIP" | head -5               # 约 100 MB；根部有 module.prop 才对
su -c "cp '$ZIP' /data/local/tmp/selffont-module.zip"
su -c 'ls -l /data/local/tmp/selffont-module.zip'       # 字节数应与上一步一致
su -c 'ksud module install /data/local/tmp/selffont-module.zip'
su -c 'rm -f /data/local/tmp/selffont-module.zip'
su -c reboot
```

若 `cp` 被 SELinux 拦：先在 Termux 里 `cp "$ZIP" ~/storage/downloads/`（`termux-setup-storage` 给的软链），再 `su -c 'cp /sdcard/Download/<文件名> /data/local/tmp/'` 后照上装。

安装脚本替换设备实际会读的框架配置（AOSP 的 `font_fallback*.xml`、ColorOS 的 `fonts_base.xml` / `fonts_ule.xml`；`fonts_customization.xml` 不碰；一份都没有的设备中止安装）。库存 `/system/etc/fonts.xml` 那条路默认**开着**：安装时把本包字件插进设备自己那份的 `sans-serif` 族首（只插不换，OEM 字件一行不删），Flutter／网页（Chromium、WebView）走这条；撤回用 `su -c 'sh /data/adb/modules/selffont/skia.sh off'`、恢复换 `on`，重启生效。包内附 `coverage.txt`：哪些字件打包、哪些名字只是引用由设备自带——覆盖缺口照单查，不靠猜。网页字体由浏览器决定（模块不提供浏览器专用开关），改模块后须重启生效。整段文字位置不对（往下掉半行、与图标错位）时，先跑 `su -c 'sh /data/local/tmp/sf-drop.sh'`：它把「模块里哪份字件被替换的配置引用」「生效配置里 sans-serif 族首是谁」「同名文件在模块视图与系统视图分别指向哪个实体」「每份字件按 fsSelection 位取 hhea 还是 typo」四件事一次摆出来。 系统界面换了字而网页没换时，先跑 `su -c 'sh /data/local/tmp/sf-fonts.sh'`：它把 init、网页渲染进程、本 shell 三处视图摆出来，直接给出「模块没挂上／网页进程看不见／看得见没选中」里的一种（读不到的地方会明说读不到，非 root 直接拒绝）。

装完验证：设置里随便看几行字——字形变圆即生效，通知栏角标数字不再偏低／切下沿。字体没变时按序查：管理器里模块已启用且已重启；`su -c 'for f in /system/etc/font_fallback.xml /system_ext/etc/fonts_base.xml /system_ext/etc/fonts_ule.xml; do [ -f "$f" ] && echo "$f Selffont=$(grep -c Selffont "$f")"; done'`（设备读了哪份就该有哪份被换）；`mount | grep selffont`。卡在第一屏（安全模式，症状是卡住不是崩溃）时，开机守卫连续 3 次未到 `boot-completed` 会自动 `disable`，恢复：`su -c 'rm -f /data/adb/modules/*selffont*/disable'` 后重启，守卫日志 `/data/adb/selffont/guard.log`。

## 怎么删

管理器删模块 + 重启。Magisk / KernelSU 的 `uninstall.sh` 会按所有权记录撤销 GeckoView 配置：若安装前已有配置且模块写入版本未被用户改动，则逐字节恢复原件；仅当旧版配置与 Selffont 模板逐字节匹配时，才把它视为旧版桥接所有权证据；若用户后来编辑或删除配置，则保留用户状态，并把恢复备份留在 `/data/adb/selffont/geckoview`。仅当当前调试应用仍是 Firefox 时才恢复安装前的值；用户中途改选其他调试应用时不覆盖。损坏、无法验证或恢复失败的备份会保留，允许重试，不会猜测性清空系统状态。旧版没有调试应用备份时保留当前选择，不猜测原值。字体覆盖随模块挂载撤销；安装时被自动停用的旧字体模块不会自动重新启用。

[https://github.com/Sumicya/selfs/blob/main/GLOBAL.md。](https://github.com/Sumicya/selfs/blob/main/GLOBAL.md)
