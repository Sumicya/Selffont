# Selffont

Android 系统字体模块。汉字照搬 [Maruko Gothic](https://github.com/max32002/maruko-gothic) 圆体母版（提交 `97e9dd4`，`CJK SC` 目录）：轮廓、cmap 不搬家。安装副本只动四处——排版行高 880/−216、裁剪沿 974/216；拉丁／西里尔侧距收到 0.60 倍（已有 kern 对墨距推回 ≥34）；剪除映射到空白字形的码位；内部家族名统一改成 **Selffont Rounded SC VF**。字重是母版 Regular 一档，粗体由系统合成，没有真字重。本来各有自己字体的命名族（等宽／手写／小型大写等）保持原样，缺 CJK 时才落到主字体；主字体进默认区与中日韩语言区（只加不减），不要的厂商字体（MiSans）连引用一起清掉。模块 id 只许 `selffont`。自研 Selfrounds 未合格，不出。

## 要求

- 设备带 `font_fallback*.xml`（Android 15+）：没有该文件的机器安装直接中止，参见「项目限制」。
- 已装 KernelSU / Magisk，且 KernelSU 挂载了类元模块（metamodule）——缺了它模块装得上但不生效。
- 本地构建需要 Python 3 与 `requirements.txt` 里的依赖（主要是 `fontTools`）。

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

## 安装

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

安装脚本替换设备实际会读的框架配置（AOSP 的 `font_fallback*.xml`、ColorOS 的 `fonts_base.xml` / `fonts_ule.xml`；`fonts_customization.xml` 不碰；一份都没有的设备中止安装）。库存 `fonts.xml` 那条路默认关着（`Selffont:skia=off`：Skia 的逐字回退只判码位，Flutter／WebView 插主字体会大片没字），要试 `su -c 'sh /data/adb/modules/selffont/skia.sh on'`、撤回换 `off`，重启生效。包内附 `coverage.txt`：哪些字件打包、哪些名字只是引用由设备自带——覆盖缺口照单查，不靠猜。

## 卸载

管理器删模块 + 重启，一切回到系统自带字体。旧安装状态不会自动恢复。

## 装完自查（约一分钟）

1. 设置里随便看几行字——字形变圆即生效；通知栏角标数字不再偏低／切下沿。
2. 字体没变时按序查三条：管理器里模块已启用且已重启；`su -c 'for f in /system/etc/font_fallback.xml /system_ext/etc/fonts_base.xml /system_ext/etc/fonts_ule.xml; do [ -f "$f" ] && echo "$f Selffont=$(grep -c Selffont "$f")"; done'`（设备读了哪份就该有哪份被换；全是 0 说明选错配置文件）；`mount | grep selffont` 能看到才说明挂上了。
3. emoji：拿一个较新的 emoji 看是否彩色；想看包内覆盖上限，用 fontTools 查 cmap。

### 卡在第一屏 / 进安全模式

症状是**卡住不是崩溃**——`pstore` / `dropbox` / `tombstone` 里一条证据都没有。模块自带开机守卫：连续 3 次开机没走到 `boot-completed` 就自己 `disable`，恢复两步：

```sh
su -c 'rm -f /data/adb/modules/*selffont*/disable; echo 已恢复，重启生效'
```

要看清卡在哪一步，读守卫攒下的日志：`su -c 'cat /data/adb/selffont/guard.log; tail -60 /data/adb/selffont/boot.log'`。

## 本地构建

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python build.py --check                            # 内建自检
.venv/bin/python build.py --build 47 --day 3 --date 26.10.6   # 手工传齐三段才出包
python3 tools/deadcode.py                                    # 死码扫描，非 0 即挂
```

本地跑不了完整出包（MFGA 基础包在 Release 附件，沙箱到资产域 TLS 断，只有 runner 有完整网络）；`--query-ci` 只在 CI 成立。构建链是单文件 `build.py`，设计取向见 `docs/design-principles.md`（能复算的条目给了命令、阈值与现值），完整构建历史与质量实测见 `CHANGELOG.md`。

## 项目限制

- 只支持带 `font_fallback*.xml` 的设备（Android 15+）。装机核对过：Android 16 / OnePlus / KernelSU 一台——**配置层有命令输出为证**（三份配置 `grep -c`、`/proc/mounts`），**渲染层只有 2026-10-05 当次目视，未留图像**。其他平台自担风险。
- **未验证**：纯 AOSP 机器的配置路径、CJK 语言区改动的渲染表现、LSPosed 探针（代码在 `lsp/`，未验）、Via 浏览器代码块 Unicode 18 符号豆腐（U+1DB00..U+1DB1C，COLR 文件已挂仍豆腐，成因待查）。
- 本仓是 [MFGA](https://github.com/Numbersf/MakeFontsGreatAgain) 的 fork：上游领先的提交只动它自己的 Xposed 侧与文档，**只取字体资源不取代码**（见 `LICENSES.md`）。`fonts.xml` 里的字体名是「设备自带 + 基础包补充」的并集，基础包只带设备没有的补充字库；引用两边都没有的字体只让该条目失效，不中断渲染。
- 主字体必须能被 fontTools 解析；`.ttf`／`.otf`／`.ttc` 之外的后缀、缺度量空壳的基础包都直接拒绝。单个文件的主字体必须是含 `wght` 轴的可变字体，多档静态只能成组给出。
- 模块不提供浏览器专用开关或配置，网页字体由浏览器决定；也不提供运行期换字体，修改模块后需重启。

## 许可证

按目录分工，两条许可各自只覆盖自己的部分：

- **字体与字形源文件**（模块内随包的字体、母版基准件）——SIL OFL 1.1，全文见 [`OFL.txt`](OFL.txt)。母版 Maruko Gothic 出自 OFL，改名发布属 OFL 意义上的修改作品，不使用保留名。
- **构建脚本与生成器**（`build.py`、`tools/*.py`、`module/*.sh`、`.github/`）——GPL-3.0，全文见 [`LICENSE`](LICENSE)。
- 模块里随包的**第三方补充字库**沿用各自原许可，逐项来源与保留名处理见 [`LICENSES.md`](LICENSES.md)。

不对同一份字体做 GPL-3 与 OFL 双许可（OFL 条件 5 要求字体整体只按该许可分发）。

遵循 [Sumicya/selfs](https://github.com/Sumicya/selfs) 最新 GLOBAL.md。
