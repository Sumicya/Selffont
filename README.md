# Selffont

Android 系统字体模块。汉字照搬 [Maruko Gothic](https://github.com/max32002/maruko-gothic) 圆体母版（提交 `97e9dd4`，`CJK SC` 目录）：轮廓、cmap 不搬家。安装副本只动三处——拉丁／西里尔侧距收到 0.60 倍（已有 kern 对墨距推回 ≥34）、剪除映射到空白字形的码位、内部家族名统一改成 **Selffont Rounded SC VF**（OFL 1.1）。hhea／typo／usWin／head 照母版原生（1160/−288、880/−120、1160/288，head 真墨迹、USE_TYPO_METRICS 不开）——行距一手不动（上游 MFGA 不碰 hhea；2026-12-11 起撤销行距手术的全部改动与豁免）。字重是母版 Regular 一档，粗体由系统合成，没有真字重。本来各有自己字体的命名族（等宽／手写／小型大写等）保持原样，缺 CJK 时才落到主字体；主字体进默认区与中日韩语言区（只加不减），不要的厂商字体（MiSans）连引用一起清掉。模块 id 只许 `selffont`。自研 Selfrounds 未合格，不出。

只支持带 `font_fallback*.xml` 的设备（Android 15+，一份都没有直接中止安装）；KernelSU / Magisk，且 KernelSU 须挂载类元模块——缺了它模块装得上但不生效。装机核对过一台：Android 16 / OnePlus / KernelSU，配置层有命令输出为证（三份配置 `grep -c`、`/proc/mounts`），渲染层只有 2026-10-05 当次目视、未留图像；纯 AOSP 配置路径与 LSPosed 探针（代码在 `lsp/`）**未验证**，其他平台自担风险。本仓是 [MFGA](https://github.com/Numbersf/MakeFontsGreatAgain) 的 fork，只取字体资源不取代码。字体与字形源按 OFL 1.1（`OFL.txt`）、构建脚本与配置按 GPL-3.0（`LICENSE`）、第三方字库原许可（`LICENSES.md`）。行度量（hhea/typo/usWin）**对齐设备原生**（ColorOS 17 的 SysSans 1048/−271、850/−150、1048/271）：母版原始 ascent 1160 比原厂高 112 单位，会让整段文字基线下移，真机表现就是「字往下掉一半」。轮廓、字宽、cmap、head 一律不动。设计取向与可复算判据见 `docs/design-principles.md`，完整构建历史、质量实测与本地构建命令见 `CHANGELOG.md`。遵循 [Sumicya/selfs](https://github.com/Sumicya/selfs) 最新 GLOBAL.md。

## 从哪下

**包由 CI 出，没有公开下载地址**：工作流 `build` 出 Magisk zip（artifact 名 `build-<五段版本>`），工作流 `hotswap` 出 LSPosed APK（`hotswap-<五段版本>`），`selffont.yml` 冻结只手动触发。一律 Actions artifact（5 天过期、要登录 GitHub 取），不建 Release、不打 tag——发版是手工动作。版本号五段 `yy.m.d.当日序号.总序号`，号源是 CI `run_number`（取数规则见 `CHANGELOG.md`）。产物约 100 MB：主字体 Maruko SC Regular＋Medium 静态两份约 41 MiB、补充字库约 54 MiB、配置脚本不到 0.1 MiB。

```sh
RUN=$(gh api 'repos/Sumicya/Selffont/actions/workflows/build.yml/runs?per_page=20' --jq '.workflow_runs[0].id')
set -- $(gh api "repos/Sumicya/Selffont/actions/runs/$RUN/artifacts" \
  --jq '.artifacts[] | select(.name | startswith("build-")) | "\(.id) \(.name)"' | head -1)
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

管理器删模块 + 重启，一切回到系统自带字体。旧安装状态不会自动恢复。
