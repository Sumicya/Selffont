package sumicya.selffont.hotswap

import android.app.Activity
import android.os.Bundle
import android.util.TypedValue
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import java.io.File
import java.util.zip.ZipFile

/**
 * 只读状态页：这个模块里到底有没有字、有多大、当前进程有没有换成它。
 *
 * 为什么要有它：热切换是纯 LSPosed 模块，原来连启动器入口都没有。装完在桌面上找不到，
 * 就没法回答「到底换没换」——只能靠 logcat。这里把三件事摆出来：
 *   ① 模块 APK 里 assets/fonts 下 .ttf 的条目名与字节数（字体真在包里的正面证据）；
 *   ② 解出来的缓存路径与字节数（读不出来会明说是哪一步失败）；
 *   ③ 本进程里 Typeface 家族表被换掉多少个（在作用域内的应用才 >0）。
 *
 * **它不改任何东西**：不解包、不写入、不挂钩。只读。
 */
class StatusActivity : Activity() {

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val pad = dp(20)
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(pad, pad, pad, pad)
        }
        root.addView(head("Selffont 热切换"))
        root.addView(body(
            "这是一个 LSPosed 模块，不是一个独立换字工具。\n" +
            "它只在被勾选作用域的应用进程里生效，换的是那些进程的 sans 家族。\n"
        ))
        root.addView(section("① 模块里的字体"))
        root.addView(body(fontInApk()))
        root.addView(section("② 解出来的缓存"))
        root.addView(body(cachedFont()))
        root.addView(section("③ 本进程的状态"))
        root.addView(body(processState()))
        root.addView(section("怎么让它生效"))
        root.addView(body(
            "1. 打开 LSPosed 管理器 → 模块 → Selffont 热切换 → 启用。\n" +
            "2. 在「作用域」里勾上要换字的 App（系统界面、设置、微信、浏览器等）。\n" +
            "3. 强行停止那个 App 再打开（不用重启整机）。\n\n" +
            "本页只能看，不能改：作用域必须在 LSPosed 管理器里勾。\n" +
            "如果 ① 显示没有字体，说明装错了包——热切换产物名是 hotswap-<版本>。"
        ))
        setContentView(ScrollView(this).apply { addView(root) })
    }

    private fun fontInApk(): String {
        val info = applicationInfo
        val path: String? = info.sourceDir ?: info.publicSourceDir
        if (path == null) return "取不到本 APK 的路径。"
        val apk = File(path)
        if (!apk.isFile) return "本 APK 路径不是文件：${apk.absolutePath}"
        return runCatching {
            ZipFile(apk).use { zip ->
                val entries = zip.entries().asSequence()
                    .filter { it.name.startsWith("assets/fonts/") && it.name.endsWith(".ttf", true) }
                    .toList()
                if (entries.isEmpty()) {
                    "本 APK 里没有 assets/fonts/*.ttf。\n装的是不是 hotswap-<版本> 那个产物？"
                } else {
                    entries.joinToString("\n") { "· ${it.name}\n  ${it.size} 字节" }
                }
            }
        }.getOrElse { "读本 APK 失败：${it.javaClass.simpleName}: ${it.message}" }
    }

    private fun cachedFont(): String {
        val dir = File(cacheDir, "hotswap")
        val f = File(dir, "selffont.ttf")
        return if (!f.isFile || f.length() == 0L) {
            "还没有缓存（${f.absolutePath}）。\n" +
            "缓存是在作用域内的应用启动时才写的；本页自己不算，所以没缓存也可能是正常的。"
        } else {
            "· 路径 ${f.absolutePath}\n· 大小 ${f.length()} 字节"
        }
    }

    private fun processState(): String {
        val mapped: String = try {
            getFontMapSummary()
        } catch (t: Throwable) {
            "读家族表失败：${t.javaClass.simpleName}: ${t.message}"
        }
        return "本页自己的进程：$mapped\n" +
            "注意：本页**没有**被勾进作用域，所以它显示的是「未替换」的状态。\n" +
            "要看替换后的效果，请到被勾选的那个 App 里看字形。"
    }

    /** 反射读 `Typeface.sSystemFontMap`，只用于显示规模；读不到就让调用方报错。 */
    private fun getFontMapSummary(): String {
        val field = android.graphics.Typeface::class.java.getDeclaredField("sSystemFontMap")
        field.isAccessible = true
        val map = field.get(null) as? Map<*, *>
            ?: return "家族表取到了，但类型是 ${field.get(null)?.javaClass?.name}"
        val mine = map.values.count { it === android.graphics.Typeface.DEFAULT }
        return "家族表 ${map.size} 项，其中 ${mine} 项是系统默认（未替换时它们都不会指向本模块）"
    }

    private fun head(text: String) = TextView(this).apply {
        this.text = text
        setTextSize(TypedValue.COMPLEX_UNIT_SP, 22f)
        setPadding(0, 0, 0, dp(12))
    }

    private fun section(text: String) = TextView(this).apply {
        this.text = text
        setTextSize(TypedValue.COMPLEX_UNIT_SP, 17f)
        setPadding(0, dp(20), 0, dp(6))
    }

    private fun body(text: String) = TextView(this).apply {
        this.text = text
        setTextSize(TypedValue.COMPLEX_UNIT_SP, 14f)
        setLineSpacing(0f, 1.25f)
        setTextIsSelectable(true)
    }

    private fun dp(v: Int): Int = (v * resources.displayMetrics.density).toInt()
}
