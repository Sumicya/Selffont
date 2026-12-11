CI 把与 Magisk 包同一处理链的安装字打成 selffont.ttf 编进 APK（拉丁侧距、kern、去碎块，hhea／typo／usWin／head 照母版原生；汉字不平移）。不是母版原字节。本地编若没有这文件，模块能装但不换字。
/data/adb 普通应用读不到，所以字体必须在 APK 里。
