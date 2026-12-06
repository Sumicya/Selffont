package sumicya.selffont.hotswap

import android.graphics.Typeface
import android.util.Log
import io.github.libxposed.api.XposedInterface
import io.github.libxposed.api.XposedModule
import io.github.libxposed.api.XposedModuleInterface.PackageLoadedParam
import java.io.File
import java.util.concurrent.atomic.AtomicBoolean
import java.util.zip.ZipFile

/**
 * 进程内热切换：目标进程里的 UI 字体换成模块 APK 自带的那一份。
 *
 * Magisk 挂载四条路在真机上全断（见 module/hotswap.sh）。这里不碰分区。
 * 字体只有一份 `assets/fonts/selffont.ttf`，所有 sans 家族都指向它。
 * 换字 = 装新 APK + 强行停止目标应用，不用重启整机。
 */
class Hotswap : XposedModule() {

    private val ready = AtomicBoolean(false)
    private val noFont = AtomicBoolean(false)
    private var face: Typeface? = null

    override fun onPackageLoaded(param: PackageLoadedParam) {
        val pkg = param.packageName
        val tag = "$TAG/${pkg.substringAfterLast('.')}"
        if (!param.isFirstPackage) return
        val loader = param.defaultClassLoader
        try {
            val typeface = loader.loadClass("android.graphics.Typeface")
            val create = typeface.getDeclaredMethod(
                "create", String::class.java, Int::class.javaPrimitiveType
            )
            hook(create).intercept { chain: XposedInterface.Chain ->
                ensure(tag)
                val family = chain.getArg(0) as? String
                val style = chain.getArg(1) as Int
                val ours = face
                if (ours != null && family != null && shouldSwapFamily(family)) {
                    Typeface.create(ours, style)
                } else {
                    chain.proceed()
                }
            }
            for (arg in arrayOf("java.lang.String", "java.io.File")) {
                val m = runCatching {
                    typeface.getDeclaredMethod("createFromFile", loader.loadClass(arg))
                }.getOrNull() ?: continue
                hook(m).intercept { chain: XposedInterface.Chain ->
                    ensure(tag)
                    val arg0 = chain.getArg(0)
                    val path = (arg0 as? File)?.path ?: arg0 as? String
                    val hit = path?.let { redirect(it) }
                    if (hit != null) hit else chain.proceed()
                }
            }
            ensure(tag)
        } catch (t: Throwable) {
            Log.e(tag, "挂钩失败 ${t.javaClass.simpleName}: ${t.message}", t)
        }
    }

    @Synchronized
    private fun ensure(tag: String) {
        if (ready.get() || noFont.get()) return
        val file = extract(tag) ?: return
        val made = runCatching { Typeface.createFromFile(file) }.getOrNull()
        if (made == null) {
            Log.e(tag, "造字失败 ${file.absolutePath}")
            return
        }
        face = made
        swapSystemMap(tag, made)
        pinStatics(tag, made)
        ready.set(true)
        Log.i(tag, "热切换就绪 ${file.name} ${file.length()} B")
    }

    private fun swapSystemMap(tag: String, ours: Typeface) {
        val field = runCatching {
            Typeface::class.java.getDeclaredField("sSystemFontMap").apply { isAccessible = true }
        }.getOrNull()
        if (field == null) {
            Log.w(tag, "没有 sSystemFontMap，靠 create() 拦截")
            return
        }
        val raw = runCatching { field.get(null) }.getOrNull()
        if (raw !is Map<*, *>) {
            Log.w(tag, "sSystemFontMap 类型 ${raw?.javaClass?.name}")
            return
        }
        var n = 0
        val mutated = runCatching {
            @Suppress("UNCHECKED_CAST")
            val map = raw as MutableMap<String, Typeface>
            for (name in map.keys.toList()) {
                if (shouldSwapFamily(name)) {
                    map[name] = ours
                    n++
                }
            }
            true
        }.getOrDefault(false)
        if (!mutated) {
            val next = HashMap<String, Typeface>(raw.size)
            for ((k, v) in raw) {
                val name = k as? String ?: continue
                val old = v as? Typeface ?: continue
                if (shouldSwapFamily(name)) {
                    next[name] = ours
                    n++
                } else {
                    next[name] = old
                }
            }
            runCatching {
                val m = Typeface::class.java.getDeclaredMethod("setSystemFontMap", Map::class.java)
                m.isAccessible = true
                m.invoke(null, next)
            }.onFailure {
                Log.e(tag, "写家族表失败 ${it.javaClass.simpleName}: ${it.message}")
            }
        }
        Log.i(tag, "家族表替换 $n/${raw.size}")
    }

    private fun pinStatics(tag: String, ours: Typeface) {
        val bold = runCatching { Typeface.create(ours, Typeface.BOLD) }.getOrDefault(ours)
        val pins = mapOf(
            "DEFAULT" to ours,
            "DEFAULT_BOLD" to bold,
            "SANS_SERIF" to ours,
            "sDefaultTypeface" to ours,
        )
        for ((name, value) in pins) {
            runCatching {
                val f = Typeface::class.java.getDeclaredField(name)
                f.isAccessible = true
                f.set(null, value)
            }.onFailure {
                Log.w(tag, "钉 $name 失败 ${it.javaClass.simpleName}")
            }
        }
    }

    private fun redirect(path: String): Typeface? {
        val ours = face ?: return null
        val base = path.substringAfterLast('/')
        return if (shouldRedirectFile(base)) ours else null
    }

    private fun extract(tag: String): File? {
        val cache = cacheDir() ?: run {
            Log.w(tag, "还没有 Application.cacheDir")
            return null
        }
        val dest = File(cache, "hotswap/selffont.ttf")
        dest.parentFile?.mkdirs()
        val apk = moduleApk() ?: run {
            Log.w(tag, "取不到模块 APK")
            return null
        }
        try {
            ZipFile(apk).use { zip ->
                val e = zip.getEntry("assets/fonts/selffont.ttf")
                    ?: zip.entries().asSequence().firstOrNull {
                        it.name.startsWith("assets/fonts/") && it.name.endsWith(".ttf", true)
                    }
                if (e == null) {
                    Log.i(tag, "模块里没有 assets/fonts/*.ttf")
                    noFont.set(true)
                    return null
                }
                if (!dest.exists() || dest.length() != e.size) {
                    zip.getInputStream(e).use { input ->
                        dest.outputStream().use { input.copyTo(it) }
                    }
                }
            }
        } catch (t: Throwable) {
            Log.e(tag, "解包字体失败 ${t.javaClass.simpleName}: ${t.message}", t)
            return null
        }
        return dest.takeIf { it.length() > 0 }
    }

    private fun cacheDir(): File? = try {
        val at = Class.forName("android.app.ActivityThread")
        val thread = at.getMethod("currentActivityThread").invoke(null)
        val app = at.getMethod("getApplication").invoke(thread) as? android.app.Application
        app?.cacheDir
    } catch (_: Throwable) {
        null
    }

    private fun moduleApk(): File? {
        val info = runCatching { moduleApplicationInfo }.getOrNull()
        val path = info?.sourceDir ?: info?.publicSourceDir
        val f = path?.let { File(it) }
        if (f != null && f.isFile) return f
        val loc = Hotswap::class.java.protectionDomain?.codeSource?.location ?: return null
        return runCatching { File(loc.toURI()) }.getOrNull()?.takeIf { it.isFile }
    }

    private companion object {
        const val TAG = "SelfFontHotswap"

        fun shouldSwapFamily(family: String): Boolean {
            val n = family.lowercase()
            if ("emoji" in n || "zwj" in n || "naskh" in n || "nastaliq" in n) return false
            if ("mono" in n) return false
            if ("serif" in n && "sans" !in n) return false
            return true
        }

        fun shouldRedirectFile(base: String): Boolean {
            val b = base.lowercase()
            if ("emoji" in b || "naskh" in b) return false
            if ("mono" in b) return false
            if ("serif" in b && "sans" !in b) return false
            return b.startsWith("roboto") ||
                b.startsWith("notosans") ||
                b.startsWith("opposans") ||
                b.startsWith("misans") ||
                b.startsWith("selffont") ||
                b.startsWith("maruko") ||
                b.startsWith("carrois") ||
                "sans-serif" in b
        }
    }
}
