# Selffont

## 是什么

Android 系统字体模块（Magisk / KernelSU）。主字体 Maruko Gothic 圆体母版（`97e9dd4`，`CJK SC`）：CJK 轮廓不平移、advance 保持 1000，CI 只按显式名单清游离碎块与空白映射，拉丁／西里尔侧距 ×0.60 并只向 `kern` 追加墨距修正（下限 34），行度量对齐 ColorOS 17 SysSans 基线（hhea 1048/−271、typo 850/−150/200、usWin 1048/271），这组数是设备读数、不是通用 Android 默认值。家族名统一 Selffont Rounded SC VF（OFL 1.1），只有母版 Regular 一档、粗体系统合成；各有字体的命名族保持原样，MiSans 引用清掉，模块 id 只许 `selffont`，自研 Selfrounds 未合格不出。本仓为 MFGA fork，只取字体资源不取代码；细节见 `docs/design-principles.md` 与 `CHANGELOG.md`。只支持设备上确有 `font_fallback*.xml`、`fonts_base.xml` 或 `fonts_ule.xml` 之一（system/system_ext/product），一份都没有就中止安装，不以版本号代替探测。Magisk 尚未真机验收，纯 AOSP 路径与 `lsp/` 探针未验证，KernelSU 须有挂载类元模块；字体按 `OFL.txt`、脚本与配置按 `LICENSE`（GPL-3.0），第三方许可见 `LICENSES.md`。

## 从哪下

包由 CI 出（唯一工作流 `build.yml`，push 出 `build-*`、手动勾 `selfrounds` 出 `selffont-*`），为登录后可取的 Actions artifact（5 天过期），不建 Release、不打 tag。版本五段 `yy.m.d.当日号.总序号`：去号内容哈希不变不出包，变化时第四段递增、第五段等于本次 run_number 并写入 versionCode。最新一包：

```sh
ID=$(gh api 'repos/Sumicya/Selffont/actions/artifacts?per_page=100' --jq '.artifacts|map(select(((.name|startswith("build-")) or (.name|startswith("selffont-"))) and (.expired==false)))|sort_by(.created_at)|reverse|.[0].id'); test "$ID" != "null" && curl -fL -H "Authorization: token $(gh auth token)" -o /storage/emulated/0/Download/selffont-module.zip "https://api.github.com/repos/Sumicya/Selffont/actions/artifacts/$ID/zip" && unzip -p /storage/emulated/0/Download/selffont-module.zip module.prop
```

## 怎么装

把下面提示词发给会话安装；或走管理器（选 `build-*` 从存储安装后重启）。命令行须先把 zip 搬到 `/data/local/tmp`（`ksud` 直读下载目录常因挂载命名空间报 No such file or directory）：
```text
读 Sumicya/selfs main 的 GLOBAL.md 全文，并按 §2 给一行读证（路径、完整 SHA、字节数）；再读当前项目 README.md 与 CHANGELOG.md 最新一条；然后按 README「怎么装」安装本模块。本轮任务：……
```
```sh
ZIP=$(ls -t /storage/emulated/0/Download/build-*.zip /storage/emulated/0/Download/selffont-*.zip 2>/dev/null | head -1); ls -l "$ZIP"; su -c "cp '$ZIP' /data/local/tmp/selffont-module.zip"; su -c 'ksud module install /data/local/tmp/selffont-module.zip'; su -c 'rm -f /data/local/tmp/selffont-module.zip'; su -c reboot
```
安装脚本替换设备实际读的框架配置（`fonts_customization.xml` 不碰），并默认把本包字件插进库存 `/system/etc/fonts.xml` 的 `sans-serif` 族首（只插不换；`su -c 'sh /data/adb/modules/selffont/skia.sh off'` 撤回、`on` 恢复，重启生效），包内 `coverage.txt` 照单查覆盖缺口。验证：设置里看字形变圆；`su -c 'for f in /system/etc/font_fallback.xml /system_ext/etc/fonts_base.xml /system_ext/etc/fonts_ule.xml; do [ -f "$f" ] && echo "$f Selffont=$(grep -c Selffont "$f")"; done'` 与 `mount | grep selffont` 对照；卡第一屏时开机守卫 3 次未到 `boot-completed` 自动 disable，恢复 `su -c 'rm -f /data/adb/modules/*selffont*/disable'` 后重启（日志 `/data/adb/selffont/guard.log`）。文字位置或网页渲染不对，先把包内 `tools/sf-drop.sh`、`tools/sf-fonts.sh` 拷到 `/data/local/tmp` 再跑。

## 怎么删

管理器删模块并重启。`uninstall.sh` 按所有权记录撤销 GeckoView 配置：安装前已有且未被用户改动才逐字节恢复原件，用户改过或删过就保留现状并留备份（`/data/adb/selffont/geckoview`），损坏或无法验证时保留备份等待重试；调试应用仅在仍是 Firefox 时恢复安装前值。字体覆盖随挂载撤销，安装时停用的旧字体模块不自动恢复。

规范：https://github.com/Sumicya/selfs/blob/main/GLOBAL.md
