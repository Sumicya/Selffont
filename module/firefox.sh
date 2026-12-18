#!/system/bin/sh
# 火狐（Firefox / GeckoView）接入。
#
# 为什么火狐要单独一条路（源码依据，不是偏好）：
#   Gecko **不读系统的 fonts.xml** 来选家族。它按 `font.name-list.<generic>.<lang>`
#   这些偏好里的**家族名**去系统字体清单里找字体（清单来自 Android 系统字体 API：
#   `gfx/thebes/gfxAndroidPlatform.cpp` → `AndroidSystemFontIterator`）。
#   所以在 fonts.xml 里插行、或者换 Magisk 挂载，都影响不到火狐——它只会看到
#   「系统里有 Seffont Rounded SC VF 这个家族」，但没人告诉它要用。
#
#   官方给的通道是 GeckoView 的调试配置：
#     `mobile/android/geckoview/src/main/java/org/mozilla/geckoview/GeckoRuntime.java`
#     CONFIG_FILE_PATH_TEMPLATE = "/data/local/tmp/%s-geckoview-config.yaml"
#   前提是这个应用 `android:debuggable="true"` **或者**它是当前 Android「调试应用」。
#   火狐正式版不是 debuggable，所以用 `am set-debug-app --persistent`。
#   文件里 `prefs:` 是一个任意 Gecko 偏好表（`DebugConfig.java` 里 putMapPropertyType），
#   因此 font.name-list.* 能直接生效。
#
# 用法：
#   su -c 'sh /data/adb/modules/selffont/firefox.sh'             # 接入（默认）
#   su -c 'sh /data/adb/modules/selffont/firefox.sh remove'      # 退出
#   su -c 'sh /data/adb/modules/selffont/firefox.sh status'      # 看当前状态
set -u
PKG=${FIREFOX_PACKAGE:-org.mozilla.firefox}
DATA_DIR=${FIREFOX_DATA_DIR:-/data/local/tmp}
CONFIG="$DATA_DIR/$PKG-geckoview-config.yaml"
MODDIR=${SELFFONT_MODDIR:-${0%/*}}; [ "$MODDIR" = "$0" ] && MODDIR=.
TEMPLATE="$MODDIR/geckoview-config.yaml"
DEBUG_APP_BACKUP=${SELFFONT_DEBUG_APP_BACKUP:-/data/adb/selffont/debug-app.previous}
CONFIG_STATE_DIR=${SELFFONT_CONFIG_STATE_DIR:-/data/adb/selffont/geckoview}
CONFIG_STATE="$CONFIG_STATE_DIR/state"
CONFIG_ORIGINAL="$CONFIG_STATE_DIR/original.yaml"
CONFIG_INSTALLED="$CONFIG_STATE_DIR/installed.yaml"
# 网页自带字体（站内装饰字体）开关。设成 1 就**不压**网页字体：
# 站点自己指定的 webfont 照常显示，只有系统 UI 用我们的字。
KEEP_WEB_FONTS=${SELFFONT_KEEP_WEB_FONTS:-0}

die() { echo "$*" >&2; exit 1; }
temp_file() { mktemp "$1.tmp.XXXXXX"; }

[ -r "$TEMPLATE" ] || die "找不到模板 $TEMPLATE（模块没装全？）"

diagnose_config() {
    # 逐行读 YAML 顶层的 prefs 段：只认「两个空格缩进的 key: value」。
    # 不引 yaml 解析器——真机上只有 toybox，没有 python。
    awk '
        /^prefs:/ { inp = 1; next }
        inp && /^[^ ]/ { inp = 0 }
        inp && /^  [A-Za-z0-9_.-]+:/ { print }
    ' "$1" 2>/dev/null
}

count_names() { diagnose_config "$1" | grep -c 'font\.name-list\.' 2>/dev/null || echo 0; }

case "${1:-install}" in
    install)
        [ -d "$DATA_DIR" ] || die "没有目录 $DATA_DIR"
        # 只在首次接入时备份原调试应用；模块升级不得把已被我们设置的 Firefox
        # 覆盖成「原值」。卸载时仅当当前值仍是 Firefox 才恢复，尊重用户后续手动修改。
        if [ ! -f "$DEBUG_APP_BACKUP" ]; then
            command -v settings >/dev/null 2>&1 ||
                die "缺少 settings，无法备份调试应用；拒绝留下不可逆的系统状态"
            _previous=$(settings get global debug_app 2>/dev/null) ||
                die "无法读取 global debug_app；拒绝接管"
            case "$_previous" in
                ''|null) _previous=__SELFFONT_NONE__ ;;
                "$PKG")
                    # 若 GeckoView 配置已存在，这是旧版 Selffont 接管的残留；
                    # 若配置不存在，则 Firefox 可能是用户原本的调试应用，必须保留。
                    [ -f "$CONFIG" ] && _previous=__SELFFONT_NONE__
                    ;;
            esac
            mkdir -p "${DEBUG_APP_BACKUP%/*}" ||
                die "无法创建调试应用备份目录"
            _backup_tmp=$(temp_file "$DEBUG_APP_BACKUP") || die "无法创建调试应用备份临时文件"
            (umask 077; printf '%s\n' "$_previous" > "$_backup_tmp") ||
                { rm -f "$_backup_tmp"; die "无法写入调试应用备份；拒绝接管"; }
            mv -f "$_backup_tmp" "$DEBUG_APP_BACKUP" ||
                { rm -f "$_backup_tmp"; die "无法提交调试应用备份；拒绝接管"; }
        elif [ ! -s "$DEBUG_APP_BACKUP" ]; then
            die "调试应用备份文件为空；拒绝覆盖未知状态"
        else
            _previous=$(cat "$DEBUG_APP_BACKUP" 2>/dev/null) ||
                die "无法读取调试应用备份；拒绝接管"
            case "$_previous" in
                __SELFFONT_NONE__) ;;
                *) printf '%s\n' "$_previous" | grep -Eq '^[A-Za-z0-9_]+(\.[A-Za-z0-9_]+)+        # 首次接入时备份用户原有 GeckoView 配置；升级时只允许覆盖我们上次写入的版本。
        if [ ! -f "$CONFIG_STATE" ]; then
            if [ -d "$CONFIG_STATE_DIR" ] && [ -n "$(ls -A "$CONFIG_STATE_DIR" 2>/dev/null)" ]; then
                die "GeckoView 备份目录有未完成状态；拒绝覆盖未知配置"
            fi
            mkdir -p "$CONFIG_STATE_DIR" || die "无法创建 GeckoView 备份目录"
            if [ -f "$CONFIG" ]; then
                _original_tmp=$(temp_file "$CONFIG_ORIGINAL") || die "无法创建原 GeckoView 配置临时备份"
                cp -p "$CONFIG" "$_original_tmp" ||
                    die "无法备份原 GeckoView 配置；拒绝覆盖"
                mv -f "$_original_tmp" "$CONFIG_ORIGINAL" ||
                    die "无法提交原 GeckoView 配置备份；拒绝覆盖"
                _config_state=present
            elif [ -e "$CONFIG" ]; then
                die "原 GeckoView 配置不是普通文件；拒绝覆盖"
            else
                _config_state=absent
            fi
            _state_tmp=$(temp_file "$CONFIG_STATE") || die "无法创建 GeckoView 状态临时文件"
            printf '%s\n' "$_config_state" > "$_state_tmp" ||
                die "无法写入 GeckoView 备份状态"
            mv -f "$_state_tmp" "$CONFIG_STATE" ||
                die "无法提交 GeckoView 备份状态"
        else
            _config_state=$(cat "$CONFIG_STATE" 2>/dev/null) ||
                die "无法读取 GeckoView 备份状态"
            case "$_config_state" in
                present) [ -f "$CONFIG_ORIGINAL" ] || die "原 GeckoView 配置备份缺失" ;;
                absent) [ ! -e "$CONFIG_ORIGINAL" ] || die "GeckoView 备份状态冲突" ;;
                *) die "GeckoView 备份状态无效" ;;
            esac
            [ -f "$CONFIG_INSTALLED" ] && [ -f "$CONFIG" ] &&
                cmp -s "$CONFIG" "$CONFIG_INSTALLED" ||
                die "GeckoView 配置已被外部修改或删除；拒绝覆盖用户状态"
        fi
        # 先生成并记录本次内容，再原子替换；中断时不会留下半份 YAML。
        tmp=$(temp_file "$CONFIG") || die "无法创建 GeckoView 配置临时文件"
        sed "s/^\(  browser\.display\.use_document_fonts:\).*/\1 $([ "$KEEP_WEB_FONTS" = 1 ] && echo 1 || echo 0)/" \
            "$TEMPLATE" > "$tmp" || { rm -f "$tmp"; die "写 $tmp 失败"; }
        _installed_tmp=$(temp_file "$CONFIG_INSTALLED") || { rm -f "$tmp"; die "无法创建 GeckoView 接入记录临时文件"; }
        cp "$tmp" "$_installed_tmp" ||
            { rm -f "$tmp" "$_installed_tmp"; die "无法记录 GeckoView 接入配置"; }
        mv -f "$_installed_tmp" "$CONFIG_INSTALLED" ||
            { rm -f "$tmp" "$_installed_tmp"; die "无法提交 GeckoView 接入记录"; }
        mv -f "$tmp" "$CONFIG" || die "改名到 $CONFIG 失败"
        chmod 644 "$CONFIG" 2>/dev/null
        _n=$(count_names "$CONFIG")
        [ "$_n" -gt 0 ] || die "写出来的配置里没有 font.name-list（模板坏了）"
        am set-debug-app --persistent "$PKG" 2>/dev/null ||
            echo "!!! am set-debug-app 失败：火狐不是 debuggable 时读不到这份配置"
        echo "已接入火狐：$CONFIG（$_n 条字体名单）"
        echo "  网页自带字体：$([ "$KEEP_WEB_FONTS" = 1 ] && echo '保留（站点 webfont 优先）' || echo '压掉（全站用本字体，图标字体可能异常）')"
        echo "  验证：强行停止火狐再打开，然后"
        echo "        logcat -s GeckoRuntime GeckoDebugConfig | grep -i 'debug configuration'"
        echo "        应看到 'Adding debug configuration from: $CONFIG'"
        echo "  退出：sh $0 remove"
        ;;
    remove)
        _keep_config_backup=0
        _legacy_bridge=0
        if [ -f "$CONFIG_STATE" ]; then
            _config_state=$(cat "$CONFIG_STATE" 2>/dev/null) || _config_state=invalid
            if [ -f "$CONFIG" ] && [ -f "$CONFIG_INSTALLED" ] &&
                cmp -s "$CONFIG" "$CONFIG_INSTALLED"; then
                case "$_config_state" in
                    present)
                        _restore_tmp=$(temp_file "$CONFIG") || _restore_tmp=""
                        if [ -n "$_restore_tmp" ] && cp -p "$CONFIG_ORIGINAL" "$_restore_tmp" &&
                            mv -f "$_restore_tmp" "$CONFIG"; then
                            rm -f "$CONFIG_STATE" "$CONFIG_ORIGINAL" "$CONFIG_INSTALLED"
                            rmdir "$CONFIG_STATE_DIR" 2>/dev/null
                        else
                            echo "!!! 无法恢复原 GeckoView 配置；保留备份供手动恢复。"
                            [ -n "$_restore_tmp" ] && rm -f "$_restore_tmp"
                            _keep_config_backup=1
                        fi
                        ;;
                    absent)
                        if [ -e "$CONFIG_ORIGINAL" ]; then
                            echo "!!! 备份状态标记为 absent，但原配置备份仍存在；保留所有文件。"
                            _keep_config_backup=1
                        elif rm -f "$CONFIG"; then
                            rm -f "$CONFIG_STATE" "$CONFIG_ORIGINAL" "$CONFIG_INSTALLED"
                            rmdir "$CONFIG_STATE_DIR" 2>/dev/null
                        else
                            echo "!!! 无法删除 Selffont GeckoView 配置；保留备份供重试。"
                            _keep_config_backup=1
                        fi
                        ;;
                    *)
                        echo "!!! GeckoView 备份状态无效；保留配置与备份。"
                        _keep_config_backup=1
                        ;;
                esac
            else
                echo "GeckoView 配置已被用户修改/删除或验收记录缺失；不覆盖，保留原配置备份。"
                _keep_config_backup=1
            fi
        elif [ -f "$CONFIG" ]; then
            # 旧版安装没有所有权记录：仅删除与当前模板完全一致的配置。
            _expected=$(temp_file "$CONFIG") || _expected=""
            if [ -n "$_expected" ] &&
                sed "s/^\(  browser\.display\.use_document_fonts:\).*/\1 $([ "$KEEP_WEB_FONTS" = 1 ] && echo 1 || echo 0)/" \
                    "$TEMPLATE" > "$_expected" && cmp -s "$CONFIG" "$_expected"; then
                if rm -f "$CONFIG"; then
                    _legacy_bridge=1
                else
                    echo "旧版 Selffont 配置无法删除；保留现有文件。"
                fi
            else
                echo "旧版 GeckoView 配置与模板不一致；保留，避免删除用户配置。"
            fi
            rm -f "$_expected"
        fi
        _current=$(settings get global debug_app 2>/dev/null || echo '')
        _keep_backup=0
        if [ -z "$_current" ]; then
            echo "!!! 无法读取当前 debug_app；保留备份供手动恢复。"
            _keep_backup=1
        elif [ "$_current" = "$PKG" ]; then
            if [ -f "$DEBUG_APP_BACKUP" ]; then
                if [ ! -s "$DEBUG_APP_BACKUP" ]; then
                    echo "!!! 调试应用备份为空或损坏；拒绝清空当前调试应用，保留备份。"
                    _keep_backup=1
                elif ! _previous=$(cat "$DEBUG_APP_BACKUP" 2>/dev/null); then
                    echo "!!! 无法读取调试应用备份；拒绝恢复未知值，保留备份。"
                    _keep_backup=1
                else
                    case "$_previous" in
                        __SELFFONT_NONE__)
                            if ! am clear-debug-app 2>/dev/null; then
                                echo "!!! am clear-debug-app 失败；保留备份供重试。"
                                _keep_backup=1
                            elif _verify=$(settings get global debug_app 2>/dev/null) &&
                                [ "$_verify" != "$PKG" ] &&
                                { [ -z "$_verify" ] || [ "$_verify" = null ]; }; then
                                :
                            else
                                echo "!!! 清除调试应用后状态未确认；保留备份供重试。"
                                _keep_backup=1
                            fi
                            ;;
                        '')
                            echo "!!! 调试应用备份内容为空；拒绝清空当前调试应用，保留备份。"
                            _keep_backup=1
                            ;;
                        *)
                            if ! printf '%s\n' "$_previous" | grep -Eq '^[A-Za-z0-9_]+(\.[A-Za-z0-9_]+)+                    esac
                fi
            elif [ "$_legacy_bridge" = 1 ]; then
                # 旧版安装没有备份文件；只有配置与旧版模板完全一致才证明桥接所有权。
                am clear-debug-app 2>/dev/null ||
                    echo "!!! am clear-debug-app 失败（重启后可能还在）"
            else
                echo "未发现 Selffont GeckoView 配置或备份，保留现有调试应用。"
            fi
        else
            echo "调试应用已由用户改为 ${_current}，不覆盖用户选择。"
        fi
        [ "$_keep_backup" = 0 ] && rm -f "$DEBUG_APP_BACKUP"
        [ "$_keep_config_backup" = 0 ] || echo "GeckoView 原配置备份保留在 $CONFIG_STATE_DIR"
        echo "已退出火狐接入，重启火狐后恢复它自己的名单。"
        ;;
    status)
        if [ -f "$CONFIG" ]; then
            echo "配置：在（$CONFIG，$(count_names "$CONFIG") 条字体名单）"
            echo "网页自带字体：$(grep -q 'use_document_fonts: 0' "$CONFIG" && echo '被压掉' || echo '保留')"
        else
            echo "配置：不在（火狐用 Gecko 自带名单）"
        fi
        _dbg=$(settings get global debug_app 2>/dev/null)
        echo "调试应用：${_dbg:-（读不到，可能需要 root）}"
        ;;
    *) echo '用法：firefox.sh [install|remove|status]' >&2; exit 2 ;;
esac
 ||
                    die "调试应用备份格式无效；拒绝接管" ;;
            esac
        fi
        # 首次接入时备份用户原有 GeckoView 配置；升级时只允许覆盖我们上次写入的版本。
        if [ ! -f "$CONFIG_STATE" ]; then
            if [ -d "$CONFIG_STATE_DIR" ] && [ -n "$(ls -A "$CONFIG_STATE_DIR" 2>/dev/null)" ]; then
                die "GeckoView 备份目录有未完成状态；拒绝覆盖未知配置"
            fi
            mkdir -p "$CONFIG_STATE_DIR" || die "无法创建 GeckoView 备份目录"
            if [ -f "$CONFIG" ]; then
                _original_tmp=$(temp_file "$CONFIG_ORIGINAL") || die "无法创建原 GeckoView 配置临时备份"
                cp -p "$CONFIG" "$_original_tmp" ||
                    die "无法备份原 GeckoView 配置；拒绝覆盖"
                mv -f "$_original_tmp" "$CONFIG_ORIGINAL" ||
                    die "无法提交原 GeckoView 配置备份；拒绝覆盖"
                _config_state=present
            elif [ -e "$CONFIG" ]; then
                die "原 GeckoView 配置不是普通文件；拒绝覆盖"
            else
                _config_state=absent
            fi
            _state_tmp=$(temp_file "$CONFIG_STATE") || die "无法创建 GeckoView 状态临时文件"
            printf '%s\n' "$_config_state" > "$_state_tmp" ||
                die "无法写入 GeckoView 备份状态"
            mv -f "$_state_tmp" "$CONFIG_STATE" ||
                die "无法提交 GeckoView 备份状态"
        else
            _config_state=$(cat "$CONFIG_STATE" 2>/dev/null) ||
                die "无法读取 GeckoView 备份状态"
            case "$_config_state" in
                present) [ -f "$CONFIG_ORIGINAL" ] || die "原 GeckoView 配置备份缺失" ;;
                absent) [ ! -e "$CONFIG_ORIGINAL" ] || die "GeckoView 备份状态冲突" ;;
                *) die "GeckoView 备份状态无效" ;;
            esac
            [ -f "$CONFIG_INSTALLED" ] && [ -f "$CONFIG" ] &&
                cmp -s "$CONFIG" "$CONFIG_INSTALLED" ||
                die "GeckoView 配置已被外部修改或删除；拒绝覆盖用户状态"
        fi
        # 先生成并记录本次内容，再原子替换；中断时不会留下半份 YAML。
        tmp=$(temp_file "$CONFIG") || die "无法创建 GeckoView 配置临时文件"
        sed "s/^\(  browser\.display\.use_document_fonts:\).*/\1 $([ "$KEEP_WEB_FONTS" = 1 ] && echo 1 || echo 0)/" \
            "$TEMPLATE" > "$tmp" || { rm -f "$tmp"; die "写 $tmp 失败"; }
        _installed_tmp=$(temp_file "$CONFIG_INSTALLED") || { rm -f "$tmp"; die "无法创建 GeckoView 接入记录临时文件"; }
        cp "$tmp" "$_installed_tmp" ||
            { rm -f "$tmp" "$_installed_tmp"; die "无法记录 GeckoView 接入配置"; }
        mv -f "$_installed_tmp" "$CONFIG_INSTALLED" ||
            { rm -f "$tmp" "$_installed_tmp"; die "无法提交 GeckoView 接入记录"; }
        mv -f "$tmp" "$CONFIG" || die "改名到 $CONFIG 失败"
        chmod 644 "$CONFIG" 2>/dev/null
        _n=$(count_names "$CONFIG")
        [ "$_n" -gt 0 ] || die "写出来的配置里没有 font.name-list（模板坏了）"
        am set-debug-app --persistent "$PKG" 2>/dev/null ||
            echo "!!! am set-debug-app 失败：火狐不是 debuggable 时读不到这份配置"
        echo "已接入火狐：$CONFIG（$_n 条字体名单）"
        echo "  网页自带字体：$([ "$KEEP_WEB_FONTS" = 1 ] && echo '保留（站点 webfont 优先）' || echo '压掉（全站用本字体，图标字体可能异常）')"
        echo "  验证：强行停止火狐再打开，然后"
        echo "        logcat -s GeckoRuntime GeckoDebugConfig | grep -i 'debug configuration'"
        echo "        应看到 'Adding debug configuration from: $CONFIG'"
        echo "  退出：sh $0 remove"
        ;;
    remove)
        _keep_config_backup=0
        _legacy_bridge=0
        if [ -f "$CONFIG_STATE" ]; then
            _config_state=$(cat "$CONFIG_STATE" 2>/dev/null) || _config_state=invalid
            if [ -f "$CONFIG" ] && [ -f "$CONFIG_INSTALLED" ] &&
                cmp -s "$CONFIG" "$CONFIG_INSTALLED"; then
                case "$_config_state" in
                    present)
                        _restore_tmp=$(temp_file "$CONFIG") || _restore_tmp=""
                        if [ -n "$_restore_tmp" ] && cp -p "$CONFIG_ORIGINAL" "$_restore_tmp" &&
                            mv -f "$_restore_tmp" "$CONFIG"; then
                            rm -f "$CONFIG_STATE" "$CONFIG_ORIGINAL" "$CONFIG_INSTALLED"
                            rmdir "$CONFIG_STATE_DIR" 2>/dev/null
                        else
                            echo "!!! 无法恢复原 GeckoView 配置；保留备份供手动恢复。"
                            [ -n "$_restore_tmp" ] && rm -f "$_restore_tmp"
                            _keep_config_backup=1
                        fi
                        ;;
                    absent)
                        if rm -f "$CONFIG"; then
                            rm -f "$CONFIG_STATE" "$CONFIG_ORIGINAL" "$CONFIG_INSTALLED"
                            rmdir "$CONFIG_STATE_DIR" 2>/dev/null
                        else
                            echo "!!! 无法删除 Selffont GeckoView 配置；保留备份供重试。"
                            _keep_config_backup=1
                        fi
                        ;;
                    *)
                        echo "!!! GeckoView 备份状态无效；保留配置与备份。"
                        _keep_config_backup=1
                        ;;
                esac
            else
                echo "GeckoView 配置已被用户修改/删除或验收记录缺失；不覆盖，保留原配置备份。"
                _keep_config_backup=1
            fi
        elif [ -f "$CONFIG" ]; then
            # 旧版安装没有所有权记录：仅删除与当前模板完全一致的配置。
            _expected=$(temp_file "$CONFIG") || _expected=""
            if sed "s/^\(  browser\.display\.use_document_fonts:\).*/\1 $([ "$KEEP_WEB_FONTS" = 1 ] && echo 1 || echo 0)/" \
                "$TEMPLATE" > "$_expected" && cmp -s "$CONFIG" "$_expected"; then
                rm -f "$CONFIG"
                _legacy_bridge=1
            else
                echo "旧版 GeckoView 配置与模板不一致；保留，避免删除用户配置。"
            fi
            rm -f "$_expected"
        fi
        _current=$(settings get global debug_app 2>/dev/null || echo '')
        _keep_backup=0
        if [ -z "$_current" ]; then
            echo "!!! 无法读取当前 debug_app；保留备份供手动恢复。"
            _keep_backup=1
        elif [ "$_current" = "$PKG" ]; then
            if [ -f "$DEBUG_APP_BACKUP" ]; then
                if [ ! -s "$DEBUG_APP_BACKUP" ]; then
                    echo "!!! 调试应用备份为空或损坏；拒绝清空当前调试应用，保留备份。"
                    _keep_backup=1
                elif ! _previous=$(cat "$DEBUG_APP_BACKUP" 2>/dev/null); then
                    echo "!!! 无法读取调试应用备份；拒绝恢复未知值，保留备份。"
                    _keep_backup=1
                else
                    case "$_previous" in
                        __SELFFONT_NONE__)
                            if ! am clear-debug-app 2>/dev/null; then
                                echo "!!! am clear-debug-app 失败；保留备份供重试。"
                                _keep_backup=1
                            elif _verify=$(settings get global debug_app 2>/dev/null) &&
                                [ "$_verify" != "$PKG" ] &&
                                { [ -z "$_verify" ] || [ "$_verify" = null ]; }; then
                                :
                            else
                                echo "!!! 清除调试应用后状态未确认；保留备份供重试。"
                                _keep_backup=1
                            fi
                            ;;
                        '')
                            echo "!!! 调试应用备份内容为空；拒绝清空当前调试应用，保留备份。"
                            _keep_backup=1
                            ;;
                        *)
                            if ! am set-debug-app --persistent "$_previous" 2>/dev/null; then
                                echo "!!! 无法恢复原调试应用 $_previous；保留备份供重试。"
                                _keep_backup=1
                            elif _verify=$(settings get global debug_app 2>/dev/null) &&
                                [ "$_verify" = "$_previous" ]; then
                                :
                            else
                                echo "!!! 恢复后的调试应用状态不匹配；保留备份供重试。"
                                _keep_backup=1
                            fi
                            ;;
                    esac
                fi
            elif [ "$_legacy_bridge" = 1 ]; then
                # 旧版安装没有备份文件；只有配置与旧版模板完全一致才证明桥接所有权。
                am clear-debug-app 2>/dev/null ||
                    echo "!!! am clear-debug-app 失败（重启后可能还在）"
            else
                echo "未发现 Selffont GeckoView 配置或备份，保留现有调试应用。"
            fi
        else
            echo "调试应用已由用户改为 ${_current}，不覆盖用户选择。"
        fi
        [ "$_keep_backup" = 0 ] && rm -f "$DEBUG_APP_BACKUP"
        [ "$_keep_config_backup" = 0 ] || echo "GeckoView 原配置备份保留在 $CONFIG_STATE_DIR"
        echo "已退出火狐接入，重启火狐后恢复它自己的名单。"
        ;;
    status)
        if [ -f "$CONFIG" ]; then
            echo "配置：在（$CONFIG，$(count_names "$CONFIG") 条字体名单）"
            echo "网页自带字体：$(grep -q 'use_document_fonts: 0' "$CONFIG" && echo '被压掉' || echo '保留')"
        else
            echo "配置：不在（火狐用 Gecko 自带名单）"
        fi
        _dbg=$(settings get global debug_app 2>/dev/null)
        echo "调试应用：${_dbg:-（读不到，可能需要 root）}"
        ;;
    *) echo '用法：firefox.sh [install|remove|status]' >&2; exit 2 ;;
esac
; then
                                echo "!!! 调试应用备份格式无效；拒绝执行恢复，保留备份。"
                                _keep_backup=1
                            elif ! am set-debug-app --persistent "$_previous" 2>/dev/null; then
                                echo "!!! 无法恢复原调试应用 $_previous；保留备份供重试。"
                                _keep_backup=1
                            elif _verify=$(settings get global debug_app 2>/dev/null) &&
                                [ "$_verify" = "$_previous" ]; then
                                :
                            else
                                echo "!!! 恢复后的调试应用状态不匹配；保留备份供重试。"
                                _keep_backup=1
                            fi
                            ;;
                    esac
                fi
            elif [ "$_legacy_bridge" = 1 ]; then
                # 旧版安装没有备份文件；只有配置与旧版模板完全一致才证明桥接所有权。
                am clear-debug-app 2>/dev/null ||
                    echo "!!! am clear-debug-app 失败（重启后可能还在）"
            else
                echo "未发现 Selffont GeckoView 配置或备份，保留现有调试应用。"
            fi
        else
            echo "调试应用已由用户改为 ${_current}，不覆盖用户选择。"
        fi
        [ "$_keep_backup" = 0 ] && rm -f "$DEBUG_APP_BACKUP"
        [ "$_keep_config_backup" = 0 ] || echo "GeckoView 原配置备份保留在 $CONFIG_STATE_DIR"
        echo "已退出火狐接入，重启火狐后恢复它自己的名单。"
        ;;
    status)
        if [ -f "$CONFIG" ]; then
            echo "配置：在（$CONFIG，$(count_names "$CONFIG") 条字体名单）"
            echo "网页自带字体：$(grep -q 'use_document_fonts: 0' "$CONFIG" && echo '被压掉' || echo '保留')"
        else
            echo "配置：不在（火狐用 Gecko 自带名单）"
        fi
        _dbg=$(settings get global debug_app 2>/dev/null)
        echo "调试应用：${_dbg:-（读不到，可能需要 root）}"
        ;;
    *) echo '用法：firefox.sh [install|remove|status]' >&2; exit 2 ;;
esac
 ||
                    die "调试应用备份格式无效；拒绝接管" ;;
            esac
        fi
        # 首次接入时备份用户原有 GeckoView 配置；升级时只允许覆盖我们上次写入的版本。
        if [ ! -f "$CONFIG_STATE" ]; then
            if [ -d "$CONFIG_STATE_DIR" ] && [ -n "$(ls -A "$CONFIG_STATE_DIR" 2>/dev/null)" ]; then
                die "GeckoView 备份目录有未完成状态；拒绝覆盖未知配置"
            fi
            mkdir -p "$CONFIG_STATE_DIR" || die "无法创建 GeckoView 备份目录"
            if [ -f "$CONFIG" ]; then
                _original_tmp=$(temp_file "$CONFIG_ORIGINAL") || die "无法创建原 GeckoView 配置临时备份"
                cp -p "$CONFIG" "$_original_tmp" ||
                    die "无法备份原 GeckoView 配置；拒绝覆盖"
                mv -f "$_original_tmp" "$CONFIG_ORIGINAL" ||
                    die "无法提交原 GeckoView 配置备份；拒绝覆盖"
                _config_state=present
            elif [ -e "$CONFIG" ]; then
                die "原 GeckoView 配置不是普通文件；拒绝覆盖"
            else
                _config_state=absent
            fi
            _state_tmp=$(temp_file "$CONFIG_STATE") || die "无法创建 GeckoView 状态临时文件"
            printf '%s\n' "$_config_state" > "$_state_tmp" ||
                die "无法写入 GeckoView 备份状态"
            mv -f "$_state_tmp" "$CONFIG_STATE" ||
                die "无法提交 GeckoView 备份状态"
        else
            _config_state=$(cat "$CONFIG_STATE" 2>/dev/null) ||
                die "无法读取 GeckoView 备份状态"
            case "$_config_state" in
                present) [ -f "$CONFIG_ORIGINAL" ] || die "原 GeckoView 配置备份缺失" ;;
                absent) [ ! -e "$CONFIG_ORIGINAL" ] || die "GeckoView 备份状态冲突" ;;
                *) die "GeckoView 备份状态无效" ;;
            esac
            [ -f "$CONFIG_INSTALLED" ] && [ -f "$CONFIG" ] &&
                cmp -s "$CONFIG" "$CONFIG_INSTALLED" ||
                die "GeckoView 配置已被外部修改或删除；拒绝覆盖用户状态"
        fi
        # 先生成并记录本次内容，再原子替换；中断时不会留下半份 YAML。
        tmp=$(temp_file "$CONFIG") || die "无法创建 GeckoView 配置临时文件"
        sed "s/^\(  browser\.display\.use_document_fonts:\).*/\1 $([ "$KEEP_WEB_FONTS" = 1 ] && echo 1 || echo 0)/" \
            "$TEMPLATE" > "$tmp" || { rm -f "$tmp"; die "写 $tmp 失败"; }
        _installed_tmp=$(temp_file "$CONFIG_INSTALLED") || { rm -f "$tmp"; die "无法创建 GeckoView 接入记录临时文件"; }
        cp "$tmp" "$_installed_tmp" ||
            { rm -f "$tmp" "$_installed_tmp"; die "无法记录 GeckoView 接入配置"; }
        mv -f "$_installed_tmp" "$CONFIG_INSTALLED" ||
            { rm -f "$tmp" "$_installed_tmp"; die "无法提交 GeckoView 接入记录"; }
        mv -f "$tmp" "$CONFIG" || die "改名到 $CONFIG 失败"
        chmod 644 "$CONFIG" 2>/dev/null
        _n=$(count_names "$CONFIG")
        [ "$_n" -gt 0 ] || die "写出来的配置里没有 font.name-list（模板坏了）"
        am set-debug-app --persistent "$PKG" 2>/dev/null ||
            echo "!!! am set-debug-app 失败：火狐不是 debuggable 时读不到这份配置"
        echo "已接入火狐：$CONFIG（$_n 条字体名单）"
        echo "  网页自带字体：$([ "$KEEP_WEB_FONTS" = 1 ] && echo '保留（站点 webfont 优先）' || echo '压掉（全站用本字体，图标字体可能异常）')"
        echo "  验证：强行停止火狐再打开，然后"
        echo "        logcat -s GeckoRuntime GeckoDebugConfig | grep -i 'debug configuration'"
        echo "        应看到 'Adding debug configuration from: $CONFIG'"
        echo "  退出：sh $0 remove"
        ;;
    remove)
        _keep_config_backup=0
        _legacy_bridge=0
        if [ -f "$CONFIG_STATE" ]; then
            _config_state=$(cat "$CONFIG_STATE" 2>/dev/null) || _config_state=invalid
            if [ -f "$CONFIG" ] && [ -f "$CONFIG_INSTALLED" ] &&
                cmp -s "$CONFIG" "$CONFIG_INSTALLED"; then
                case "$_config_state" in
                    present)
                        _restore_tmp=$(temp_file "$CONFIG") || _restore_tmp=""
                        if [ -n "$_restore_tmp" ] && cp -p "$CONFIG_ORIGINAL" "$_restore_tmp" &&
                            mv -f "$_restore_tmp" "$CONFIG"; then
                            rm -f "$CONFIG_STATE" "$CONFIG_ORIGINAL" "$CONFIG_INSTALLED"
                            rmdir "$CONFIG_STATE_DIR" 2>/dev/null
                        else
                            echo "!!! 无法恢复原 GeckoView 配置；保留备份供手动恢复。"
                            [ -n "$_restore_tmp" ] && rm -f "$_restore_tmp"
                            _keep_config_backup=1
                        fi
                        ;;
                    absent)
                        if rm -f "$CONFIG"; then
                            rm -f "$CONFIG_STATE" "$CONFIG_ORIGINAL" "$CONFIG_INSTALLED"
                            rmdir "$CONFIG_STATE_DIR" 2>/dev/null
                        else
                            echo "!!! 无法删除 Selffont GeckoView 配置；保留备份供重试。"
                            _keep_config_backup=1
                        fi
                        ;;
                    *)
                        echo "!!! GeckoView 备份状态无效；保留配置与备份。"
                        _keep_config_backup=1
                        ;;
                esac
            else
                echo "GeckoView 配置已被用户修改/删除或验收记录缺失；不覆盖，保留原配置备份。"
                _keep_config_backup=1
            fi
        elif [ -f "$CONFIG" ]; then
            # 旧版安装没有所有权记录：仅删除与当前模板完全一致的配置。
            _expected=$(temp_file "$CONFIG") || _expected=""
            if sed "s/^\(  browser\.display\.use_document_fonts:\).*/\1 $([ "$KEEP_WEB_FONTS" = 1 ] && echo 1 || echo 0)/" \
                "$TEMPLATE" > "$_expected" && cmp -s "$CONFIG" "$_expected"; then
                rm -f "$CONFIG"
                _legacy_bridge=1
            else
                echo "旧版 GeckoView 配置与模板不一致；保留，避免删除用户配置。"
            fi
            rm -f "$_expected"
        fi
        _current=$(settings get global debug_app 2>/dev/null || echo '')
        _keep_backup=0
        if [ -z "$_current" ]; then
            echo "!!! 无法读取当前 debug_app；保留备份供手动恢复。"
            _keep_backup=1
        elif [ "$_current" = "$PKG" ]; then
            if [ -f "$DEBUG_APP_BACKUP" ]; then
                if [ ! -s "$DEBUG_APP_BACKUP" ]; then
                    echo "!!! 调试应用备份为空或损坏；拒绝清空当前调试应用，保留备份。"
                    _keep_backup=1
                elif ! _previous=$(cat "$DEBUG_APP_BACKUP" 2>/dev/null); then
                    echo "!!! 无法读取调试应用备份；拒绝恢复未知值，保留备份。"
                    _keep_backup=1
                else
                    case "$_previous" in
                        __SELFFONT_NONE__)
                            if ! am clear-debug-app 2>/dev/null; then
                                echo "!!! am clear-debug-app 失败；保留备份供重试。"
                                _keep_backup=1
                            elif _verify=$(settings get global debug_app 2>/dev/null) &&
                                [ "$_verify" != "$PKG" ] &&
                                { [ -z "$_verify" ] || [ "$_verify" = null ]; }; then
                                :
                            else
                                echo "!!! 清除调试应用后状态未确认；保留备份供重试。"
                                _keep_backup=1
                            fi
                            ;;
                        '')
                            echo "!!! 调试应用备份内容为空；拒绝清空当前调试应用，保留备份。"
                            _keep_backup=1
                            ;;
                        *)
                            if ! am set-debug-app --persistent "$_previous" 2>/dev/null; then
                                echo "!!! 无法恢复原调试应用 $_previous；保留备份供重试。"
                                _keep_backup=1
                            elif _verify=$(settings get global debug_app 2>/dev/null) &&
                                [ "$_verify" = "$_previous" ]; then
                                :
                            else
                                echo "!!! 恢复后的调试应用状态不匹配；保留备份供重试。"
                                _keep_backup=1
                            fi
                            ;;
                    esac
                fi
            elif [ "$_legacy_bridge" = 1 ]; then
                # 旧版安装没有备份文件；只有配置与旧版模板完全一致才证明桥接所有权。
                am clear-debug-app 2>/dev/null ||
                    echo "!!! am clear-debug-app 失败（重启后可能还在）"
            else
                echo "未发现 Selffont GeckoView 配置或备份，保留现有调试应用。"
            fi
        else
            echo "调试应用已由用户改为 ${_current}，不覆盖用户选择。"
        fi
        [ "$_keep_backup" = 0 ] && rm -f "$DEBUG_APP_BACKUP"
        [ "$_keep_config_backup" = 0 ] || echo "GeckoView 原配置备份保留在 $CONFIG_STATE_DIR"
        echo "已退出火狐接入，重启火狐后恢复它自己的名单。"
        ;;
    status)
        if [ -f "$CONFIG" ]; then
            echo "配置：在（$CONFIG，$(count_names "$CONFIG") 条字体名单）"
            echo "网页自带字体：$(grep -q 'use_document_fonts: 0' "$CONFIG" && echo '被压掉' || echo '保留')"
        else
            echo "配置：不在（火狐用 Gecko 自带名单）"
        fi
        _dbg=$(settings get global debug_app 2>/dev/null)
        echo "调试应用：${_dbg:-（读不到，可能需要 root）}"
        ;;
    *) echo '用法：firefox.sh [install|remove|status]' >&2; exit 2 ;;
esac
