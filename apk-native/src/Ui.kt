package com.binancetrade.panel

import android.graphics.Color
import android.graphics.drawable.GradientDrawable
import android.os.Handler
import android.os.Looper
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.widget.LinearLayout
import android.widget.TextView
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.Executors

/** 网络与格式化工具：只依赖 android.jar，不引入任何第三方库。 */
object Api {
    var base: String = "https://bt.jacklika.com"

    private val pool = Executors.newFixedThreadPool(3)
    private val main = Handler(Looper.getMainLooper())
    private val tz = SimpleDateFormat("HH:mm:ss", Locale.CHINA)

    fun get(path: String, cb: (JSONObject?) -> Unit) {
        pool.execute {
            var conn: HttpURLConnection? = null
            val body = try {
                conn = (URL(if (path.startsWith("http")) path else base + path).openConnection() as HttpURLConnection)
                conn.connectTimeout = 8000
                conn.readTimeout = 12000
                conn.requestMethod = "GET"
                conn.setRequestProperty("Accept", "application/json")
                conn.inputStream.bufferedReader().use { it.readText() }
            } catch (e: Exception) {
                null
            } finally {
                conn?.disconnect()
            }
            val json = try {
                body?.let { JSONObject(it) }
            } catch (e: Exception) {
                null
            }
            main.post { cb(json) }
        }
    }

    fun ui(block: () -> Unit) = main.post(block)

    fun ts(sec: Double): String =
        if (sec <= 0) "-" else tz.format(Date((sec * 1000).toLong()))

    fun num(v: Double?, digits: Int = 2): String =
        if (v == null || v.isNaN()) "-" else String.format(Locale.US, "%.${digits}f", v)

    fun signed(v: Double?, digits: Int = 2, suffix: String = ""): String {
        if (v == null || v.isNaN()) return "-"
        val s = String.format(Locale.US, "%.${digits}f", v)
        return (if (v > 0) "+$s" else s) + suffix
    }
}

/** 简单视图工厂：卡片、行、标题、标签。 */
object Ui {
    const val BG = 0xFF0B1424.toInt()
    const val CARD = 0xFF111A2B.toInt()
    const val LINE = 0xFF1E2A40.toInt()
    const val INK = 0xFFE9F0FA.toInt()
    const val SUB = 0xFF7F90AA.toInt()
    const val UP = 0xFF22C55E.toInt()
    const val DOWN = 0xFFEF4444.toInt()
    const val ACC = 0xFF2F6FED.toInt()

    fun dp(ctx: android.content.Context, v: Int): Int =
        (v * ctx.resources.displayMetrics.density).toInt()

    fun card(ctx: android.content.Context): LinearLayout {
        val box = LinearLayout(ctx)
        box.orientation = LinearLayout.VERTICAL
        val bg = GradientDrawable()
        bg.setColor(CARD)
        bg.cornerRadius = dp(ctx, 14).toFloat()
        bg.setStroke(dp(ctx, 1), LINE)
        box.background = bg
        val p = dp(ctx, 14)
        box.setPadding(p, p, p, p)
        val lp = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT)
        lp.bottomMargin = dp(ctx, 12)
        box.layoutParams = lp
        return box
    }

    fun title(ctx: android.content.Context, text: String): TextView {
        val tv = TextView(ctx)
        tv.text = text
        tv.textSize = 13f
        tv.setTextColor(0xFFB9C9DF.toInt())
        tv.setPadding(0, 0, 0, dp(ctx, 8))
        return tv
    }

    fun kv(ctx: android.content.Context, k: String, v: String, color: Int = INK, big: Boolean = false): LinearLayout {
        val row = LinearLayout(ctx)
        row.orientation = LinearLayout.HORIZONTAL
        row.setPadding(0, dp(ctx, 6), 0, dp(ctx, 6))
        val left = TextView(ctx)
        left.text = k
        left.textSize = 13f
        left.setTextColor(SUB)
        val right = TextView(ctx)
        right.text = v
        right.textSize = if (big) 20f else 14f
        right.setTextColor(color)
        right.gravity = Gravity.END
        row.addView(left, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        row.addView(right, LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT))
        return row
    }

    fun line(ctx: android.content.Context): View {
        val v = View(ctx)
        v.setBackgroundColor(LINE)
        v.layoutParams = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 1).also {
            it.topMargin = dp(ctx, 4)
        }
        return v
    }

    fun pill(ctx: android.content.Context, text: String, color: Int): TextView {
        val tv = TextView(ctx)
        tv.text = text
        tv.textSize = 11f
        tv.setTextColor(color)
        tv.setPadding(dp(ctx, 8), dp(ctx, 2), dp(ctx, 8), dp(ctx, 2))
        val bg = GradientDrawable()
        bg.setColor(Color.TRANSPARENT)
        bg.cornerRadius = dp(ctx, 20).toFloat()
        bg.setStroke(dp(ctx, 1), color)
        tv.background = bg
        return tv
    }

    fun pnlColor(v: Double?): Int = when {
        v == null -> SUB
        v > 0 -> UP
        v < 0 -> DOWN
        else -> SUB
    }
}
