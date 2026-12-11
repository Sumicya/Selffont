### 进程内热切换：`hotswap`（LSPosed）

Magisk 挂载四条路全断。这条只改目标进程里的 Typeface。

模块包名 `sumicya.selffont.hotswap`，工作流 `hotswap`，产物 `hotswap-<五段版本>`。
APK 里编进一份 `assets/fonts/selffont.ttf`，处理链与 Magisk 包相同（拉丁侧距 0.60、kern 墨距 ≥34、去碎块（2026-12-11 起行距手术撤销：hhea／typo／usWin／head 照母版原生）、汉字不平移），不是母版原字节。sans 家族和 Roboto / NotoSans / OPPOSans / MiSans 文件名走这份；emoji、等宽、serif 不动。Flutter／Skia 不走 Java Typeface，这条换不到。

```sh
# Actions → hotswap → Artifacts → hotswap-<五段版本>
# 装 APK；LSPosed 管理器勾模块；作用域先 com.android.settings，验证后再扩
# logcat -s SelfFontHotswap
# 强行停止目标应用后重开。不用重启整机，无挂载残留
```

| logcat | 含义 |
| --- | --- |
| `热切换就绪` / `家族表替换 n/m` | 这份进程换上了 |
| `模块里没有 assets/fonts/*.ttf` | APK 没编进字体 |
| 一行都没有 | 没勾作用域或目标应用没重启 |
