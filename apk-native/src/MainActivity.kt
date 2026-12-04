package com.binancetrade.panel

import android.app.Activity
import android.graphics.Color
import android.os.Bundle
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.widget.Button
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import org.json.JSONArray
import org.json.JSONObject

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

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        Api.base = BuildConfig.SERVER_URL.ifBlank { "https://bt.jacklika.com" }.removeSuffix("/")
        window.statusBarColor = Ui.BG
        setContentView(buildRoot())
        select("overview")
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
        navButtons.forEach { (k, v) -> v.setTextColor(if (k == key) 0xFF6EA8FF.toInt() else Ui.SUB) }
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

    private fun loadSnapshot(key: String, page: View) {
        val body = bodyOf(page)
        if (System.currentTimeMillis() - snapshotAt < 15000L && body.childCount > 0) return
        body.removeAllViews()
        body.addView(hint("读取中…"))
        Api.get("/api/public/snapshot") { json ->
            if (json == null) {
                body.removeAllViews()
                body.addView(hint("接口读取失败，稍后重试"))
                status.text = "读取失败"
                return@get
            }
            snapshotAt = System.currentTimeMillis()
            status.text = sessionText(json) + " · 更新 " + Api.ts(json.optDouble("ts", 0.0))
            body.removeAllViews()
            when (key) {
                "overview" -> renderOverview(body, json)
                "positions" -> renderPositions(body, json)
                "trades" -> renderTrades(body, json)
                "signals" -> renderSignals(body, json)
            }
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
        Api.get("/api/public/news?limit=40") { json ->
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
                tv.text = n.optString("title").take(160)
                tv.setTextColor(Ui.INK)
                tv.textSize = 13.5f
                tv.setPadding(0, Ui.dp(this, 2), 0, Ui.dp(this, 2))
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
        c.addView(Ui.kv(this, "版本", BuildConfig.VERSION_NAME))
        c.addView(Ui.kv(this, "数据源", "同一套 /api 接口"))
        c.addView(Ui.kv(this, "渲染方式", "原生 Kotlin 控件（无 WebView）"))
        c.addView(Ui.kv(this, "懒加载", "每个标签页首次打开才请求"))
        body.addView(c)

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

    private fun hint(text: String): TextView {
        val tv = TextView(this)
        tv.text = text
        tv.setTextColor(Ui.SUB)
        tv.textSize = 13f
        tv.setPadding(0, Ui.dp(this, 8), 0, Ui.dp(this, 8))
        return tv
    }
}
