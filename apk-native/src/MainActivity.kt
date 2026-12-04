package com.binancetrade.panel

import android.app.Activity
import android.app.AlertDialog
import android.app.DownloadManager
import android.content.BroadcastReceiver
import android.content.ClipData
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.res.ColorStateList
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.text.Spannable
import android.text.SpannableString
import android.text.style.ForegroundColorSpan
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.widget.Button
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.util.Locale
import java.util.concurrent.Executors

/**
 * 原生 Kotlin 应用：七个标签页，全部用 Android 原生控件绘制（无 WebView）。
 * 数据按需懒加载：每个标签页第一次打开时才请求接口；同一页再次打开用缓存刷新。
 */
class MainActivity : Activity() {

    private lateinit var content: FrameLayout
    private lateinit var status: TextView
    private val pages = HashMap<String, View>()
    private val navButtons = HashMap<String, TextView>()
    private var current = ""

    private val tabs = linkedMapOf(
        "overview" to "概览",
        "positions" to "持仓",
        "trades" to "成交",
        "signals" to "信号",
        "news" to "头条",
        "rounds" to "记录",
        "settings" to "设置",
    )

    private val snapshotCache = ArrayList<(JSONObject) -> Unit>()
    private var snapshotAt = 0L

    // 应用内更新状态（设置页按钮 + 标签栏红点 + DownloadManager 回调）
    private var updateAvailable = false
    private var latestInfo: UpdateInfo? = null
    private var checkingUpdate = false
    private var downloading = false
    private var installPending = false
    private var updateStatusText = "当前版本 " + BuildConfig.VERSION_NAME
    private var updateButton: Button? = null
    private var updateLine: TextView? = null
    private var downloadId = -1L
    private var downloadReceiver: BroadcastReceiver? = null
    private val updater = Executors.newSingleThreadExecutor()
    private val uiHandler = Handler(Looper.getMainLooper())

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        Api.base = BuildConfig.SERVER_URL.ifBlank { "https://bt.jacklika.com" }.removeSuffix("/")
        window.statusBarColor = Ui.BG
        setContentView(buildRoot())
        registerDownloadReceiver()
        select("overview")
        // 启动后静默检查一次：只更新红点/设置页提示，不弹窗打断。
        checkForUpdate(userTriggered = false)
    }

    private fun buildRoot(): View {
        val root = LinearLayout(this)
        root.orientation = LinearLayout.VERTICAL
        root.setBackgroundColor(Ui.BG)

        val header = LinearLayout(this)
        header.orientation = LinearLayout.HORIZONTAL
        header.setPadding(Ui.dp(this, 16), Ui.dp(this, 14), Ui.dp(this, 16), Ui.dp(this, 6))
        val title = TextView(this)
        title.text = "BinanceTrade"
        title.setTextColor(Ui.INK)
        title.textSize = 19f
        val refresh = TextView(this)
        refresh.text = "⟳ 刷新"
        refresh.setTextColor(Ui.ACC)
        refresh.textSize = 13f
        refresh.setPadding(Ui.dp(this, 10), 0, 0, 0)
        refresh.setOnClickListener {
            snapshotAt = 0L
            pages.remove(current)
            select(current)
        }
        header.addView(title, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        header.addView(refresh)
        root.addView(header)

        status = TextView(this)
        status.text = "读取中…"
        status.setTextColor(Ui.SUB)
        status.textSize = 11f
        status.setPadding(Ui.dp(this, 16), 0, Ui.dp(this, 16), Ui.dp(this, 6))
        root.addView(status)

        content = FrameLayout(this)
        root.addView(content, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f))

        val nav = LinearLayout(this)
        nav.orientation = LinearLayout.HORIZONTAL
        nav.setBackgroundColor(0xFF0C1320.toInt())
        nav.setPadding(0, Ui.dp(this, 6), 0, Ui.dp(this, 10))
        tabs.forEach { (key, label) ->
            val b = TextView(this)
            b.text = label
            b.gravity = Gravity.CENTER
            b.textSize = 11f
            b.setTextColor(Ui.SUB)
            b.setPadding(0, Ui.dp(this, 6), 0, Ui.dp(this, 6))
            b.setOnClickListener { select(key) }
            navButtons[key] = b
            nav.addView(b, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        }
        root.addView(nav)
        return root
    }

    private fun select(key: String) {
        current = key
        refreshNav()
        val page = pages[key] ?: buildPage(key).also { pages[key] = it }
        content.removeAllViews()
        content.addView(page)
        if (key == "overview" || key == "positions" || key == "trades" || key == "signals") {
            loadSnapshot(key, page)
        }
        if (key == "news") loadNews(page)
        if (key == "rounds") loadRounds(page)
    }

    private fun buildPage(key: String): View {
        val scroll = ScrollView(this)
        val box = LinearLayout(this)
        box.orientation = LinearLayout.VERTICAL
        box.setPadding(Ui.dp(this, 14), Ui.dp(this, 4), Ui.dp(this, 14), Ui.dp(this, 24))
        box.tag = "body"
        scroll.addView(box)
        if (key == "settings") renderSettings(box)
        return scroll
    }

    private fun bodyOf(page: View): LinearLayout =
        ((page as ScrollView).getChildAt(0) as LinearLayout)

    private var lastSnap: JSONObject? = null

    private fun renderSection(key: String, body: LinearLayout, json: JSONObject) {
        body.removeAllViews()
        when (key) {
            "overview" -> renderOverview(body, json)
            "positions" -> renderPositions(body, json)
            "trades" -> renderTrades(body, json)
            "signals" -> renderSignals(body, json)
        }
    }

    private fun loadSnapshot(key: String, page: View) {
        val body = bodyOf(page)
        if (System.currentTimeMillis() - snapshotAt < 15000L && body.childCount > 0) return
        // 先用上一份快照直接铺内容，再后台刷新：隧道单次往返约 1 秒，
        // 以前每次切页都清屏显示“读取中…”，等待感很强。
        val cached = lastSnap
        if (cached != null) renderSection(key, body, cached) else {
            body.removeAllViews()
            body.addView(hint("读取中…"))
        }
        Api.get("/api/public/snapshot") { json ->
            if (json == null) {
                if (cached == null) {
                    body.removeAllViews()
                    body.addView(hint("接口读取失败，稍后重试"))
                }
                status.text = "读取失败（显示的是上次数据）"
                return@get
            }
            lastSnap = json
            snapshotAt = System.currentTimeMillis()
            status.text = sessionText(json) + " · 更新 " + Api.ts(json.optDouble("ts", 0.0))
            renderSection(key, body, json)
        }
    }

    private fun sessionText(json: JSONObject): String = when (json.optString("session")) {
        "rth" -> "美股盘中"
        "pre" -> "盘前"
        "post" -> "盘后"
        "closed" -> "休市"
        else -> "-"
    }

    private fun renderOverview(body: LinearLayout, json: JSONObject) {
        val ov = json.optJSONObject("overview") ?: JSONObject()
        val rules = json.optJSONObject("rules") ?: JSONObject()
        val maxPos = rules.optInt("max_positions", 3)
        val kpi = Ui.card(this)
        kpi.addView(Ui.title(this, "账户"))
        kpi.addView(Ui.kv(this, "权益", Api.num(ov.optDouble("margin_balance")) + " U", Ui.INK, true))
        kpi.addView(Ui.kv(this, "可用", Api.num(ov.optDouble("available_balance")) + " U"))
        kpi.addView(Ui.kv(this, "未实现", Api.signed(ov.optDouble("unrealized_pnl"), 2, " U"), Ui.pnlColor(ov.optDouble("unrealized_pnl"))))
        kpi.addView(Ui.kv(this, "持仓", "${(json.optJSONArray("positions")?.length() ?: 0)} / $maxPos"))
        body.addView(kpi)

        val risk = Ui.card(this)
        risk.addView(Ui.title(this, "风控"))
        risk.addView(Ui.kv(this, "止损保护", if (ov.optBoolean("stop_online")) "在线" else "异常",
            if (ov.optBoolean("stop_online")) Ui.UP else Ui.DOWN))
        risk.addView(Ui.kv(this, "风控", if (ov.optBoolean("risk_off")) "只平不开" else "正常"))
        risk.addView(Ui.kv(this, "单笔风险", Api.num(rules.optDouble("risk_per_trade_pct", 2.0), 0) + "% 权益"))
        risk.addView(Ui.kv(this, "同板块上限", rules.optInt("max_per_sector", 2).toString()))
        body.addView(risk)

        val pos = Ui.card(this)
        pos.addView(Ui.title(this, "当前持仓"))
        val arr = json.optJSONArray("positions") ?: JSONArray()
        if (arr.length() == 0) pos.addView(hint("当前空仓"))
        for (i in 0 until arr.length()) pos.addView(positionRow(arr.getJSONObject(i)))
        body.addView(pos)

        val news = json.optJSONArray("news") ?: JSONArray()
        val nc = Ui.card(this)
        nc.addView(Ui.title(this, "今日头条"))
        if (news.length() == 0) nc.addView(hint("暂无新闻"))
        for (i in 0 until minOf(news.length(), 3)) {
            val n = news.getJSONObject(i)
            val imp = n.optInt("importance", 0)
            val head = TextView(this)
            head.text = "★".repeat(minOf(3, imp)).ifEmpty { "·" } + "  " + Api.ts(n.optDouble("ts", 0.0))
            head.setTextColor(if (imp >= 2) Ui.UP else Ui.SUB)
            head.textSize = 11f
            nc.addView(head)
            val tv = TextView(this)
            tv.text = n.optString("title")
            tv.setTextColor(Ui.INK)
            tv.textSize = 13f
            tv.setPadding(0, Ui.dp(this, 2), 0, Ui.dp(this, 6))
            val newsUrl = n.optString("url")
            if (newsUrl.isNotBlank()) {
                tv.setOnClickListener {
                    runCatching { startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(newsUrl))) }
                }
            }
            nc.addView(tv)
            nc.addView(Ui.line(this))
        }
        val more = TextView(this)
        more.text = "查看全部头条 →"
        more.setTextColor(Ui.ACC)
        more.textSize = 13f
        more.setPadding(0, Ui.dp(this, 10), 0, 0)
        more.setOnClickListener { select("news") }
        nc.addView(more)
        body.addView(nc)

        val last = json.optJSONObject("last_run")
        if (last != null) {
            val run = Ui.card(this)
            run.addView(Ui.title(this, "最近一轮"))
            run.addView(Ui.kv(this, "时间", Api.ts(last.optDouble("ts", 0.0))))
            run.addView(Ui.kv(this, "扫描 / 触发", "${last.optInt("scanned")} / ${last.optInt("triggered")}"))
            run.addView(Ui.kv(this, "开 / 平", "${last.optInt("opened")} / ${last.optInt("closed")}"))
            run.addView(Ui.kv(this, "耗时", "${last.optInt("duration_ms")} ms"))
            body.addView(run)
        }
    }

    private fun positionRow(p: JSONObject): View {
        val box = LinearLayout(this)
        box.orientation = LinearLayout.VERTICAL
        box.setPadding(0, Ui.dp(this, 8), 0, Ui.dp(this, 8))
        val head = LinearLayout(this)
        head.orientation = LinearLayout.HORIZONTAL
        val sym = TextView(this)
        sym.text = p.optString("symbol")
        sym.setTextColor(Ui.INK)
        sym.textSize = 15f
        val side = TextView(this)
        val long = p.optString("side") == "LONG"
        side.text = if (long) "多单" else "空单"
        side.textSize = 12f
        side.setTextColor(if (long) Ui.UP else Ui.DOWN)
        side.setPadding(Ui.dp(this, 8), 0, 0, 0)
        val pnl = TextView(this)
        val upnl = p.optDouble("upnl", 0.0)
        pnl.text = Api.signed(upnl, 2, " U") + "  " + Api.signed(p.optDouble("roe_pct", 0.0), 2, "%")
        pnl.textSize = 13f
        pnl.setTextColor(Ui.pnlColor(upnl))
        pnl.gravity = Gravity.END
        head.addView(sym)
        head.addView(side)
        head.addView(pnl, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f).also { it.weight = 1f })
        box.addView(head)
        box.addView(Ui.kv(this, "开仓 / 现价", Api.num(p.optDouble("entry")) + " → " + Api.num(p.optDouble("mark"))))
        box.addView(Ui.kv(this, "止损 / 止盈", Api.num(p.optDouble("sl")) + " / " + Api.num(p.optDouble("tp"))))
        box.addView(Ui.line(this))
        return box
    }

    private fun renderPositions(body: LinearLayout, json: JSONObject) {
        val arr = json.optJSONArray("positions") ?: JSONArray()
        val card = Ui.card(this)
        card.addView(Ui.title(this, "持仓明细"))
        if (arr.length() == 0) card.addView(hint("当前空仓"))
        for (i in 0 until arr.length()) card.addView(positionRow(arr.getJSONObject(i)))
        body.addView(card)
        val algos = json.optJSONArray("algos") ?: JSONArray()
        val ac = Ui.card(this)
        ac.addView(Ui.title(this, "条件单"))
        if (algos.length() == 0) ac.addView(hint("暂无挂单"))
        for (i in 0 until algos.length()) {
            val a = algos.getJSONObject(i)
            ac.addView(Ui.kv(this, "${a.optString("symbol")} ${a.optString("kind")}",
                Api.num(a.optDouble("trigger")) + "（" + Api.signed(a.optDouble("distance_pct"), 2, "%") + "）"))
        }
        body.addView(ac)
    }

    private fun renderTrades(body: LinearLayout, json: JSONObject) {
        val arr = json.optJSONArray("trades") ?: JSONArray()
        val card = Ui.card(this)
        card.addView(Ui.title(this, "最近成交"))
        if (arr.length() == 0) card.addView(hint("暂无成交"))
        for (i in 0 until arr.length()) {
            val t = arr.getJSONObject(i)
            val pnl = t.optDouble("pnl_net", t.optDouble("pnl", 0.0))
            card.addView(Ui.kv(this, "${t.optString("symbol")} ${if (t.optString("side") == "LONG") "多" else "空"} · ${t.optString("exit_reason")}",
                Api.signed(pnl, 2, " U"), Ui.pnlColor(pnl)))
        }
        body.addView(card)
        val legs = json.optJSONArray("legs") ?: JSONArray()
        val lc = Ui.card(this)
        lc.addView(Ui.title(this, "按信号腿统计（近 30 天）"))
        if (legs.length() == 0) lc.addView(hint("暂无统计"))
        for (i in 0 until legs.length()) {
            val l = legs.getJSONObject(i)
            lc.addView(Ui.kv(this, "${l.optString("kind")} · ${l.optInt("trades")} 笔",
                Api.signed(l.optDouble("pnl"), 2, " U"), Ui.pnlColor(l.optDouble("pnl"))))
        }
        body.addView(lc)
    }

    private fun renderSignals(body: LinearLayout, json: JSONObject) {
        val plan = json.optJSONArray("plan") ?: JSONArray()
        val pc = Ui.card(this)
        pc.addView(Ui.title(this, "交易计划"))
        if (plan.length() == 0) pc.addView(hint("本轮无符合门槛的标的"))
        for (i in 0 until plan.length()) {
            val p = plan.getJSONObject(i)
            val basis = if (p.isNull("basis_pct")) "—" else Api.signed(p.optDouble("basis_pct"), 2, "%")
            pc.addView(Ui.kv(this, "${p.optString("symbol")} ${if (p.optString("side") == "LONG") "多" else "空"} · 基差 $basis",
                "入 " + Api.num(p.optDouble("entry"))))
            pc.addView(Ui.kv(this, "  " + p.optString("status"), "止损 " + Api.num(p.optDouble("sl")) + " / 止盈 " + Api.num(p.optDouble("tp")), Ui.SUB))
        }
        body.addView(pc)

        val rows = json.optJSONObject("signals")?.optJSONArray("rows") ?: JSONArray()
        val sc = Ui.card(this)
        sc.addView(Ui.title(this, "最新信号"))
        for (i in 0 until minOf(rows.length(), 12)) {
            val r = rows.getJSONObject(i)
            val trig = r.optBoolean("triggered")
            sc.addView(Ui.kv(this, r.optString("symbol") + " · " + r.optString("sector"),
                if (trig) "已触发" else "未触发", if (trig) Ui.UP else Ui.SUB))
        }
        body.addView(sc)
    }

    private fun loadNews(page: View) {
        val body = bodyOf(page)
        body.removeAllViews()
        body.addView(hint("读取中…"))
        Api.get("/api/public/news?limit=100") { json ->
            body.removeAllViews()
            if (json == null) { body.addView(hint("读取失败")); return@get }
            val rows = json.optJSONArray("rows") ?: JSONArray()
            val card = Ui.card(this)
            card.addView(Ui.title(this, "共 ${rows.length()} 条 · 更新 " + Api.ts(json.optDouble("ts", 0.0))))
            for (i in 0 until rows.length()) {
                val n = rows.getJSONObject(i)
                val imp = n.optInt("importance", 0)
                val senti = n.optInt("sentiment", 0)
                val head = TextView(this)
                head.text = "★".repeat(minOf(3, imp)).ifEmpty { "·" } + "  " + Api.ts(n.optDouble("ts", 0.0))
                head.setTextColor(if (imp >= 2) Ui.UP else Ui.SUB)
                head.textSize = 11f
                card.addView(head)
                val tv = TextView(this)
                tv.text = n.optString("title")
                tv.setTextColor(0xFF9DC3FF.toInt())
                tv.textSize = 13.5f
                tv.setPadding(0, Ui.dp(this, 2), 0, Ui.dp(this, 2))
                val url = n.optString("url")
                if (url.isNotBlank()) {
                    tv.setOnClickListener {
                        runCatching { startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url))) }
                    }
                }
                card.addView(tv)
                val meta = TextView(this)
                meta.text = n.optString("source") +
                    (if (n.optString("symbols").isNotBlank()) " · " + n.optString("symbols") else "") +
                    (if (senti > 0) " · 偏多 $senti" else if (senti < 0) " · 偏空 ${-senti}" else "")
                meta.setTextColor(Ui.SUB)
                meta.textSize = 11f
                meta.setPadding(0, 0, 0, Ui.dp(this, 8))
                card.addView(meta)
                card.addView(Ui.line(this))
            }
            body.addView(card)
        }
    }

    private fun loadRounds(page: View) {
        val body = bodyOf(page)
        body.removeAllViews()
        body.addView(hint("读取中…"))
        Api.get("/api/public/rounds?limit=8") { json ->
            body.removeAllViews()
            if (json == null) { body.addView(hint("读取失败")); return@get }
            val rows = json.optJSONArray("rounds") ?: JSONArray()
            val card = Ui.card(this)
            card.addView(Ui.title(this, "最近几轮决策"))
            for (i in 0 until rows.length()) {
                val r = rows.getJSONObject(i)
                card.addView(Ui.kv(this, Api.ts(r.optDouble("ts", 0.0)),
                    "扫描 ${r.optInt("scanned")} · 触发 ${r.optInt("triggered")} · 开 ${r.optInt("opened")} · 平 ${r.optInt("closed")}"))
                val steps = r.optJSONArray("steps")
                if (steps != null) {
                    for (j in 0 until minOf(steps.length(), 4)) {
                        val s = TextView(this)
                        s.text = "· " + steps.optString(j)
                        s.setTextColor(0xFFA9BCD6.toInt())
                        s.textSize = 12f
                        card.addView(s)
                    }
                }
                card.addView(Ui.line(this))
            }
            body.addView(card)
        }
    }

    private fun renderSettings(body: LinearLayout) {
        val c = Ui.card(this)
        c.addView(Ui.title(this, "关于"))
        c.addView(Ui.kv(this, "版本", BuildConfig.VERSION_NAME + "（" + BuildConfig.VERSION_CODE + "）"))

        // 显眼的检查更新入口：版本行正下方、整行宽的主色按钮。
        val check = Button(this)
        check.text = "检查更新"
        check.textSize = 15f
        check.isAllCaps = false
        check.setTextColor(Color.WHITE)
        check.backgroundTintList = ColorStateList.valueOf(Ui.ACC)
        check.setOnClickListener { checkForUpdate(userTriggered = true) }
        val btnLp = LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT,
            ViewGroup.LayoutParams.WRAP_CONTENT,
        )
        btnLp.topMargin = Ui.dp(this, 6)
        btnLp.bottomMargin = Ui.dp(this, 4)
        c.addView(check, btnLp)
        updateButton = check

        val line = TextView(this)
        line.setTextColor(Ui.SUB)
        line.textSize = 11.5f
        line.setPadding(0, Ui.dp(this, 2), 0, Ui.dp(this, 8))
        c.addView(line)
        updateLine = line

        c.addView(Ui.kv(this, "数据源", "同一套 /api 接口"))
        c.addView(Ui.kv(this, "渲染方式", "原生 Kotlin 控件（无 WebView）"))
        c.addView(Ui.kv(this, "懒加载", "每个标签页首次打开才请求"))
        body.addView(c)
        applyUpdateState()

        val r = Ui.card(this)
        r.addView(Ui.title(this, "规则（来自接口）"))
        Api.get("/api/public/snapshot") { json ->
            val rules = json?.optJSONObject("rules")
            if (rules != null) {
                r.addView(Ui.kv(this, "最多仓位", rules.optInt("max_positions", 3).toString()))
                r.addView(Ui.kv(this, "同板块上限", rules.optInt("max_per_sector", 2).toString()))
                r.addView(Ui.kv(this, "单笔风险", Api.num(rules.optDouble("risk_per_trade_pct", 2.0), 0) + "%"))
                r.addView(Ui.kv(this, "基差门槛", "核心 " + Api.num(rules.optDouble("basis_core", 2.0), 1) + "% / 卫星 " + Api.num(rules.optDouble("basis_satellite", 2.5), 1) + "%"))
                r.addView(Ui.kv(this, "BTC 极端阈值", "±" + Api.num(rules.optDouble("extreme_btc_pct", 8.0), 0) + "%"))
            }
        }
        body.addView(r)
    }

    /** 标签栏：设置项在发现新版本后追加一个红色圆点。 */
    private fun refreshNav() {
        tabs.forEach { (key, label) ->
            val tv = navButtons[key] ?: return@forEach
            val dot = key == "settings" && updateAvailable
            val text = if (dot) "$label ●" else label
            val sp = SpannableString(text)
            if (dot) {
                sp.setSpan(
                    ForegroundColorSpan(Ui.DOWN),
                    text.length - 1,
                    text.length,
                    Spannable.SPAN_EXCLUSIVE_EXCLUSIVE,
                )
            }
            tv.text = sp
            tv.setTextColor(if (key == current) 0xFF6EA8FF.toInt() else Ui.SUB)
        }
    }

    private fun applyUpdateState() {
        val button = updateButton ?: return
        button.isEnabled = !checkingUpdate && !downloading
        button.text = when {
            downloading -> "下载中…"
            checkingUpdate -> "检查中…"
            else -> "检查更新"
        }
        val line = updateLine ?: return
        line.text = updateStatusText
        line.setTextColor(if (updateAvailable) Ui.UP else Ui.SUB)
    }

    private fun toast(message: String) {
        Toast.makeText(this, message, Toast.LENGTH_SHORT).show()
    }

    private fun shortError(error: Throwable?): String {
        if (error == null) return "未知错误"
        return when (error) {
            is java.net.SocketTimeoutException -> "连接超时（10s）"
            is java.net.UnknownHostException -> "无法连接服务器"
            is org.json.JSONException -> "版本信息格式错误"
            is IOException -> error.message ?: "网络或文件读写失败"
            else -> error.message?.take(80) ?: error.javaClass.simpleName
        }
    }

    private fun checkForUpdate(userTriggered: Boolean) {
        if (checkingUpdate || downloading) return
        checkingUpdate = true
        if (userTriggered) {
            updateStatusText = "正在检查更新…"
            applyUpdateState()
        }
        updater.execute {
            var info: UpdateInfo? = null
            var failure: Throwable? = null
            try {
                info = UpdateChecker.fetch(BuildConfig.SERVER_URL)
            } catch (t: Throwable) {
                failure = t
            }
            val fetched = info
            val error = failure
            uiHandler.post {
                checkingUpdate = false
                if (fetched == null) {
                    updateStatusText = "检查失败：" + shortError(error)
                    applyUpdateState()
                    if (userTriggered) toast("检查更新失败：" + shortError(error))
                    return@post
                }
                val current = SemVer.parse(BuildConfig.VERSION_NAME)
                val remote = SemVer.parse(fetched.version)
                if (current == null || remote == null) {
                    updateStatusText = "版本号格式异常，无法比较"
                    applyUpdateState()
                    if (userTriggered) toast("版本号格式异常，暂时无法比较")
                    return@post
                }
                if (remote > current) {
                    latestInfo = fetched
                    updateAvailable = true
                    updateStatusText = "发现新版本 " + fetched.version + "，可一键更新"
                    refreshNav()
                    applyUpdateState()
                    if (userTriggered) showUpdateDialog(fetched)
                } else {
                    latestInfo = null
                    updateAvailable = false
                    updateStatusText = "已是最新版本 " + BuildConfig.VERSION_NAME
                    refreshNav()
                    applyUpdateState()
                    if (userTriggered) toast("已是最新版本 " + BuildConfig.VERSION_NAME)
                }
            }
        }
    }

    private fun showUpdateDialog(info: UpdateInfo) {
        val size = if (info.sizeMb > 0) {
            String.format(Locale.US, "%.2f MB", info.sizeMb)
        } else {
            "大小未知"
        }
        val note = info.note.ifBlank { "包含若干改进与修复。" }
        AlertDialog.Builder(this)
            .setTitle("发现新版本 " + info.version)
            .setMessage(
                "当前版本：" + BuildConfig.VERSION_NAME + "\n" +
                    "最新版本：" + info.version + "（" + size + "）\n\n" + note,
            )
            .setPositiveButton("立即更新") { _, _ -> startDownload(info) }
            .setNegativeButton("稍后", null)
            .show()
    }

    private fun startDownload(info: UpdateInfo) {
        if (downloading) return
        downloading = true
        updateStatusText = "正在准备下载 " + info.version + "…"
        applyUpdateState()
        try {
            val manager = getSystemService(Context.DOWNLOAD_SERVICE) as DownloadManager
            val dir = getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS)
                ?: throw IOException("应用外部下载目录不可用")
            val old = File(dir, ApkProvider.APK_NAME)
            if (old.exists() && !old.delete()) throw IOException("无法清理旧安装包")
            // 带 ?v=版本号：Cloudflare 对 APK 路径有 4h 边缘缓存，同路径直链可能拿到旧包。
            val url = BuildConfig.SERVER_URL.trimEnd('/') + "/download/" + info.file +
                "?v=" + Uri.encode(info.version)
            val request = DownloadManager.Request(Uri.parse(url))
                .setTitle("BinanceTrade " + info.version)
                .setDescription("正在下载安卓安装包")
                .setMimeType(ApkProvider.MIME)
                .setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
                .setDestinationInExternalFilesDir(this, Environment.DIRECTORY_DOWNLOADS, ApkProvider.APK_NAME)
                .setAllowedOverMetered(true)
                .setAllowedOverRoaming(false)
            downloadId = manager.enqueue(request)
            updateStatusText = "正在下载 " + info.version + "…完成后会提示安装"
            toast("开始下载 " + info.version)
        } catch (t: Throwable) {
            downloading = false
            updateStatusText = "下载启动失败：" + shortError(t)
            toast("下载启动失败：" + shortError(t))
        }
        applyUpdateState()
    }

    private fun registerDownloadReceiver() {
        val receiver = object : BroadcastReceiver() {
            override fun onReceive(ctx: Context?, intent: Intent?) {
                if (intent?.action != DownloadManager.ACTION_DOWNLOAD_COMPLETE) return
                val id = intent.getLongExtra(DownloadManager.EXTRA_DOWNLOAD_ID, -1L)
                if (id > 0L && id == downloadId) onDownloadComplete(id)
            }
        }
        downloadReceiver = receiver
        val filter = IntentFilter(DownloadManager.ACTION_DOWNLOAD_COMPLETE)
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                registerReceiver(receiver, filter, Context.RECEIVER_EXPORTED)
            } else {
                @Suppress("DEPRECATION")
                registerReceiver(receiver, filter)
            }
        } catch (t: Throwable) {
            downloadReceiver = null
        }
    }

    private fun onDownloadComplete(id: Long) {
        downloading = false
        val manager = getSystemService(Context.DOWNLOAD_SERVICE) as? DownloadManager
        if (manager == null) {
            updateStatusText = "下载完成，但无法读取下载状态"
            applyUpdateState()
            toast("下载完成，但无法读取下载状态")
            return
        }
        var status = -1
        var reason = 0
        val cursor = manager.query(DownloadManager.Query().setFilterById(id))
        try {
            if (cursor != null && cursor.moveToFirst()) {
                status = cursor.getInt(cursor.getColumnIndexOrThrow(DownloadManager.COLUMN_STATUS))
                reason = cursor.getInt(cursor.getColumnIndexOrThrow(DownloadManager.COLUMN_REASON))
            }
        } catch (t: Throwable) {
            status = -1
        } finally {
            cursor?.close()
        }
        if (status == DownloadManager.STATUS_SUCCESSFUL) {
            val dir = getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS)
            val apk = if (dir == null) null else File(dir, ApkProvider.APK_NAME)
            if (apk != null && apk.isFile && apk.length() > 0L) {
                updateStatusText = "下载完成，等待安装确认"
                applyUpdateState()
                promptInstall()
            } else {
                updateStatusText = "下载完成但安装包缺失，请重试"
                applyUpdateState()
                toast("下载完成但安装包缺失，请重试")
            }
        } else {
            updateStatusText = "下载失败（原因码 " + reason + "）"
            applyUpdateState()
            toast("下载失败，请稍后重试（原因码 " + reason + "）")
        }
    }

    private fun canInstallPackages(): Boolean =
        Build.VERSION.SDK_INT < Build.VERSION_CODES.O || packageManager.canRequestPackageInstalls()

    private fun promptInstall() {
        val dir = getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS)
        val apk = if (dir == null) null else File(dir, ApkProvider.APK_NAME)
        if (apk == null || !apk.isFile || apk.length() <= 0L) {
            toast("安装包不存在，请重新下载")
            return
        }
        if (!canInstallPackages()) {
            installPending = true
            toast("请允许本应用安装未知来源应用，返回后再点「安装」")
            try {
                startActivity(
                    Intent(
                        Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                        Uri.parse("package:" + packageName),
                    ),
                )
            } catch (t: Throwable) {
                toast("无法打开安装授权设置：" + shortError(t))
            }
            return
        }
        installPending = false
        val size = String.format(Locale.US, "%.2f", apk.length() / 1048576.0)
        AlertDialog.Builder(this)
            .setTitle("安装更新")
            .setMessage("安装包已下载完成（" + size + " MB），是否立即安装？")
            .setPositiveButton("安装") { _, _ -> launchInstaller() }
            .setNegativeButton("稍后", null)
            .show()
    }

    private fun launchInstaller() {
        val uri = Uri.parse("content://" + ApkProvider.AUTHORITY + "/" + ApkProvider.APK_NAME)
        val intent = Intent(Intent.ACTION_VIEW).apply {
            setDataAndType(uri, ApkProvider.MIME)
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            clipData = ClipData.newRawUri("apk", uri)
        }
        try {
            startActivity(intent)
        } catch (t: Throwable) {
            toast("无法调起系统安装器：" + shortError(t))
        }
    }

    override fun onResume() {
        super.onResume()
        if (installPending && canInstallPackages()) {
            installPending = false
            uiHandler.post { promptInstall() }
        }
    }

    override fun onDestroy() {
        downloadReceiver?.let { receiver ->
            runCatching { unregisterReceiver(receiver) }
        }
        downloadReceiver = null
        updater.shutdownNow()
        super.onDestroy()
    }

    private fun hint(text: String): TextView {
        val tv = TextView(this)
        tv.text = text
        tv.setTextColor(Ui.SUB)
        tv.textSize = 13f
        tv.setPadding(0, Ui.dp(this, 8), 0, Ui.dp(this, 8))
        return tv
    }
}
