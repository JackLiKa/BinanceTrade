"""BinanceTrade 策略扩展：会话判定 / 华尔街见闻上下文 / 盘中趋势与资金费率。

设计约束
- 一切数据来自接口，不估算。
- 新闻落库到 trading.db 的 news 表，90 天自动清理。
- 上下文只做「方向偏好 + 否决 + 冲突跳过」，不改变原有仓位与止损规则。
"""

from __future__ import annotations

import json
import math
import os
import pathlib
import re
import sqlite3
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any

WSCN_API = "https://api-one-wscn.awtmt.com"
NEWS_TTL_DAYS = 90
NEWS_CACHE_SECONDS = 300
CONTEXT_CACHE_SECONDS = 300

CHANNELS = ["us-stock-channel", "global-channel"]

KEYWORDS = {
    "NVDAUSDT": ["英伟达", "NVIDIA", "黄仁勋", "GPU"],
    "TSMUSDT": ["台积电", "TSMC"],
    "AMDUSDT": ["AMD", "超威", "苏姿丰"],
    "MUUSDT": ["美光", "Micron"],
    "MRVLUSDT": ["Marvell", "迈威尔"],
    "ALABUSDT": ["Astera", "ALAB"],
    "CRWVUSDT": ["CoreWeave", "算力租赁"],
    "ETNUSDT": ["伊顿", "Eaton"],
    "VRTUSDT": ["Vertiv", "维谛"],
    "GEVUSDT": ["GE Vernova", "通用电气能源"],
    "ORCLUSDT": ["甲骨文", "Oracle"],
    "PLTRUSDT": ["Palantir"],
    "COINUSDT": ["Coinbase"],
    "MSTRUSDT": ["MicroStrategy", "Strategy", "比特币"],
    "HOODUSDT": ["Robinhood", "罗宾汉"],
    "SPCXUSDT": ["SpaceX", "星舰", "星链"],
    "DELLUSDT": ["戴尔", "Dell"],
    "SKHYUSDT": ["SK海力士", "SK hynix", "海力士"],
}

POS_WORDS = ["超预期", "上调", "中标", "回购", "新高", "获批", "涨价", "订单", "扩容", "增长", "交付", "合作"]
NEG_WORDS = ["下调", "调查", "诉讼", "亏损", "减持", "延期", "召回", "暴跌", "裁员", "违约", "制裁", "起诉", "搁置", "停产"]
GENERIC_KEYWORDS = {"GPU", "算力", "芯片", "AI", "半导体"}
EVENT_WORDS = ["财报", "业绩", "指引", "发布会", "听证", "国会", "反垄断", "出口管制", "禁售", "解禁", "股东大会"]

FUNDAMENTALS: dict[str, dict[str, Any]] = {
    "NVDAUSDT": {"score": 2, "event_soon": True, "note": "Q3 数据中心 1076 亿美元同比+110%；国会听证与出口管制在 72 小时内"},
    "TSMUSDT": {"score": 2, "event_soon": False, "note": "毛利 66.4%、ROE 45.5%、2027 年 2nm 产能翻倍"},
    "AMDUSDT": {"score": 1, "event_soon": False, "note": "数据中心收入+97%，与 OpenAI 签多年协议"},
    "MUUSDT": {"score": 1, "event_soon": False, "note": "存储超级周期，但 2028 价格预期被下调"},
    "MRVLUSDT": {"score": 0, "event_soon": False, "note": "定制芯片二线，指引略超预期"},
    "ALABUSDT": {"score": 1, "event_soon": False, "note": "AI 互联芯片需求强，永续盘流动性差"},
    "CRWVUSDT": {"score": -2, "event_soon": False, "note": "债务 469 亿、单季利息 8.46 亿、2027 到期 110 亿；租价两周跌 30-40%"},
    "ETNUSDT": {"score": 1, "event_soon": False, "note": "电气订单+43%、数据中心订单+101%"},
    "VRTUSDT": {"score": 1, "event_soon": False, "note": "2026 指引上调、有机订单翻倍"},
    "GEVUSDT": {"score": 1, "event_soon": False, "note": "储备订单 1970 亿、槽位排到 2032"},
    "ORCLUSDT": {"score": 0, "event_soon": False, "note": "RPO 集中度极高，3000 亿来自 OpenAI"},
    "PLTRUSDT": {"score": 0, "event_soon": False, "note": "高估值软件"},
    "COINUSDT": {"score": -1, "event_soon": True, "note": "币安合规问题发酵，监管关注度上升"},
    "MSTRUSDT": {"score": -1, "event_soon": False, "note": "高杠杆持币，利率敏感"},
    "HOODUSDT": {"score": 0, "event_soon": False, "note": "零售交易活跃度与加密行情相关"},
    "SPCXUSDT": {"score": 1, "event_soon": False, "note": "叙事强、估值含高预期"},
    "DELLUSDT": {"score": 0, "event_soon": False, "note": "直销有转嫁能力，内存涨价挤压毛利"},
    "SKHYUSDT": {"score": 1, "event_soon": False, "note": "产能售罄至 2029，周期属性强"},
}

# ===== 新闻噪声过滤（参考 TradingWorkstation news_filter.py）=====
NEWS_BLACKLIST = [
    "彩票", "娱乐", "明星", "综艺", "电影票房", "体育", "赛果", "球队", "转会",
    "天气", "气温", "台风路径", "交通事故", "招聘启事", "广告",
]
HIGH_WEIGHT = [
    "央行", "降准", "加息", "降息", "CPI", "PPI", "PMI", "GDP", "通胀", "通缩",
    "美联储", "联储", "利率", "国债", "收益率", "货币政策", "财政政策", "监管",
    "重磅", "独家", "突发", "制裁", "关税", "贸易战", "出口管制", "反垄断",
    "英伟达", "Nvidia", "台积电", "苹果", "特斯拉", "微软", "亚马逊", "谷歌",
]
MED_WEIGHT = [
    "半导体", "芯片", "存储", "大模型", "AI", "人工智能", "算力", "数据中心",
    "财报", "业绩", "指引", "订单", "回购", "减持", "增持", "评级", "目标价",
    "CoreWeave", "AMD", "美光", "Vertiv", "Eaton", "GE Vernova", "Oracle", "Palantir",
]
LOW_WEIGHT = ["反弹", "回调", "震荡", "放量", "缩量", "开盘", "收盘", "涨跌"]

SYNC_INTERVAL_SECONDS = 360   # 6 分钟，与参考项目一致
SYNC_STATE = {"thread": None, "last": None, "error": None}

# ===== 财报日历（Nasdaq 公开接口，免 Key）=====
EARNINGS_URL = "https://api.nasdaq.com/api/calendar/earnings?date={date}"
# 备源：Alpha Vantage（demo key 可跑，正式请换自己的免费 key）
EARNINGS_AV_URL = ("https://www.alphavantage.co/query?function=EARNINGS_CALENDAR"
                   "&horizon=3month&apikey={key}")
EARNINGS_SYMBOLS = {
    "NVDAUSDT": "NVDA", "TSMUSDT": "TSM", "AMDUSDT": "AMD", "MUUSDT": "MU",
    "MRVLUSDT": "MRVL", "ALABUSDT": "ALAB", "CRWVUSDT": "CRWV", "ETNUSDT": "ETN",
    "VRTUSDT": "VRT", "GEVUSDT": "GEV", "ORCLUSDT": "ORCL", "PLTRUSDT": "PLTR",
    "COINUSDT": "COIN", "MSTRUSDT": "MSTR", "HOODUSDT": "HOOD", "DELLUSDT": "DELL",
    "SPCXUSDT": "SPCX", "STXXUSDT": "STX",
}

# 自动采纳规则：分数够高，或情绪极端（极端利好/利空）
AUTO_ADOPT_SCORE = 8.0
AUTO_ADOPT_ABS_SENTI = 3
AUTO_ADOPT_MAX_PER_SCAN = 2

# ===== 新闻驱动 shadow（只记录，不下单）=================================
# 硬约束：本模块只写本地 SQLite，不存在任何下单分支；不要在这里引入
# 任何真实下单接口（order / algoOrder / auto-live）调用。
SHADOW_ONLY = True
NEWS_SHADOW_INTERVAL_SECONDS = 60       # 挂在 news-sync 循环里，最快 60 秒检查一次
NEWS_SHADOW_TP_PCT = 2.0                # 虚拟止盈
NEWS_SHADOW_SL_PCT = 1.5                # 虚拟止损
NEWS_SHADOW_VOL_MULT = 3.0              # 最近一根 15m 量 ≥ 近 20 根均量 3 倍
NEWS_SHADOW_MAX_OPEN = 2                # 同时最多 2 条 open
NEWS_SHADOW_NOTIONAL_PCT = 2.0          # 单笔虚拟 notional = 权益 × 2%
NEWS_SHADOW_TOTAL_PCT = 5.0             # open 合计 ≤ 权益 × 5%
NEWS_SHADOW_LEVERAGE = 1                # 虚拟杠杆，只用于记录口径
NEWS_SHADOW_DEDUP_SECONDS = 4 * 3600    # 同一标的 4 小时内不重复开 shadow

# ===== 候选发现：公司词典（中文/英文名 → 美股代码）=====
COMPANY_MAP = {
    "英伟达": "NVDA", "NVIDIA": "NVDA", "台积电": "TSM", "TSMC": "TSM",
    "AMD": "AMD", "超威半导体": "AMD", "美光": "MU", "Micron": "MU",
    "Marvell": "MRVL", "迈威尔": "MRVL", "Astera": "ALAB",
    "CoreWeave": "CRWV", "伊顿": "ETN", "Eaton": "ETN", "Vertiv": "VRT",
    "GE Vernova": "GEV", "甲骨文": "ORCL", "Oracle": "ORCL",
    "Palantir": "PLTR", "Coinbase": "COIN", "MicroStrategy": "MSTR",
    "Robinhood": "HOOD", "SpaceX": "SPCX", "戴尔": "DELL", "Dell": "DELL",
    "SK海力士": "SKHY", "海力士": "SKHY", "博通": "AVGO", "Broadcom": "AVGO",
    "高通": "QCOM", "Qualcomm": "QCOM", "英特尔": "INTC", "Intel": "INTC",
    "超微电脑": "SMCI", "Super Micro": "SMCI", "Arista": "ANET",
    "Ciena": "CIEN", "相干": "COHR", "Coherent": "COHR", "康宁": "GLW",
    "Lumentum": "LITE", "西部数据": "WDC", "闪迪": "SNDK",
    "希捷": "STX", "Seagate": "STX", "希捷科技": "STX",
    "德州仪器": "TXN", "应用材料": "AMAT", "泛林": "LRCX", "科磊": "KLAC",
    "康明斯": "CMI", "卡特彼勒": "CAT", "西门子能源": "SMNEY",
    "第一太阳能": "FSLR", "特斯拉": "TSLA", "Tesla": "TSLA",
    "苹果": "AAPL", "Apple": "AAPL", "微软": "MSFT", "Microsoft": "MSFT",
    "亚马逊": "AMZN", "Amazon": "AMZN", "谷歌": "GOOGL", "Alphabet": "GOOGL",
    "Meta": "META", "奈飞": "NFLX", "Netflix": "NFLX",
    "阿斯麦": "ASML", "ASML": "ASML", "Arm": "ARM", "美超微": "SMCI",
}

# 明确禁止映射的标的：币安同名合约与美股标的是完全不同的东西
# STXUSDT 是 Stacks 代币（现价 ~0.23 美元），与希捷（Seagate，正股 STX ~581 美元）无关；
# 希捷对应币安 STXXUSDT（TradFi 永续，~549 美元）。
EXCLUDED_SYMBOLS = {
    "STXUSDT": "STXUSDT 是 Stacks 代币，与希捷无关；希捷请用 STXXUSDT → STX",
}

# 政策/主题 → 受益或受损方向（用于给候选打方向标签）
THEME_RULES = [
    (["出口管制", "禁售", "制裁"], -1, "政策收紧"),
    (["关税", "加征"], -1, "贸易摩擦"),
    (["降息", "宽松", "刺激"], 1, "流动性宽松"),
    (["加息", "紧缩", "通胀超预期"], -1, "流动性收紧"),
    (["算力紧缺", "涨价", "供不应求", "订单", "扩产"], 1, "需求扩张"),
    (["产能过剩", "库存", "降价", "退订"], -1, "供给过剩"),
]

_NEWS_MEMORY: dict[str, Any] = {"ts": 0.0, "items": []}
_CONTEXT_MEMORY: dict[str, Any] = {"ts": 0.0, "cards": {}}


def us_market_open(now: datetime | None = None) -> bool:
    now = now or datetime.now(timezone.utc)
    try:
        from zoneinfo import ZoneInfo

        et = now.astimezone(ZoneInfo("America/New_York"))
    except Exception:  # noqa: BLE001
        et = now.astimezone(timezone.utc)
    if et.weekday() >= 5:
        return False
    minutes = et.hour * 60 + et.minute
    return 9 * 60 + 30 <= minutes < 16 * 60


def session_mode(now: datetime | None = None) -> str:
    return "intraday" if us_market_open(now) else "basis"


def _http_json(url: str, timeout: float = 20.0) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "binancetrade-context/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def fetch_news(limit: int = 40) -> list[dict[str, Any]]:
    now = time.time()
    if now - _NEWS_MEMORY["ts"] < NEWS_CACHE_SECONDS and _NEWS_MEMORY["items"]:
        return _NEWS_MEMORY["items"]
    items: list[dict[str, Any]] = []
    for channel in CHANNELS:
        try:
            data = _http_json(f"{WSCN_API}/apiv1/content/lives?channel={channel}&limit={limit}")
        except Exception:  # noqa: BLE001
            continue
        for it in (data.get("data") or {}).get("items", []):
            text = re.sub(r"<[^>]+>", "", it.get("content_text") or it.get("title") or "").strip()
            if text:
                uri = it.get("uri") or (f"https://wallstreetcn.com/livenews/{it['id']}"
                                        if it.get("id") else "")
                items.append({"text": text, "ts": it.get("display_time") or now,
                              "channel": channel, "kind": "live", "url": uri, "id": it.get("id")})
    try:
        data = _http_json(
            f"{WSCN_API}/apiv1/content/information-flow?channel=global&accept=article&limit={limit}"
        )
        for it in (data.get("data") or {}).get("items", []):
            text = re.sub(r"<[^>]+>", "", it.get("content_short") or it.get("title") or "").strip()
            if text:
                res = it.get("resource") or {}
                uri = res.get("uri") or it.get("uri") or ""
                items.append({"text": text, "ts": it.get("display_time") or now,
                              "channel": "global", "kind": "article", "url": uri,
                              "id": res.get("id") or it.get("id")})
    except Exception:  # noqa: BLE001
        pass
    _NEWS_MEMORY["ts"] = now
    _NEWS_MEMORY["items"] = items
    return items


EXTRA_EVENTS = ["做空", "做多", "收购", "并购", "回购", "减持", "增持", "裁员", "罢工",
                "起诉", "罚款", "破产", "降息", "加息", "禁售", "禁令"]


def news_events(text: str) -> set[str]:
    """从新闻里抽取「事件词」；两条新闻事件词集合不同，即使同标的也不合并，避免吃掉新事件。"""
    t = (text or "").lower()
    words = {w for w in list(EVENT_WORDS) + EXTRA_EVENTS if w in t}
    return words


def news_tokens(text: str) -> set[str]:
    """粗粒度关键词：把规范化后的文本切成二元字组，用于判断两条新闻是否在讲同一件事。"""
    norm = news_fingerprint(text, 160)
    if len(norm) < 8:
        return set()
    return {norm[i:i + 2] for i in range(len(norm) - 1)}


def news_fingerprint(text: str, n: int = 120) -> str:
    """新闻指纹：去掉空白、标点与省略号差异，取前 n 个字，用于识别同一事件的重复推送。"""
    raw = (text or "").lower()
    drop = set(' \t\r\n，。、；：！？…—·"\'“”‘’()（）[]【】<>《》/-_~|')
    norm = "".join(ch for ch in raw if ch not in drop)
    return norm[:n]


KEYWORDS_ALL = sorted({k for ks in KEYWORDS.values() for k in ks})
NEGATION_WORDS = ["否认", "辟谣", "澄清", "不实", "误报", "谣传", "撤销", "撤回", "取消",
                  "结束调查", "解除", "未发现", "不存在", "无罪", "驳回", "终止"]
RESOLVE_WORDS = ["撤销", "撤回", "取消", "结束调查", "解除", "未发现", "不存在", "无罪", "驳回", "终止"]


def score_text(text: str) -> int:
    """情绪打分：正负词计数，但先处理否定/澄清语境。

    否则「否认关于英伟达调查干预的报道」会因命中「调查」被判成利空，方向正好相反。
    """
    head = (text or "")[:200]
    pos = sum(1 for w in POS_WORDS if w in head)
    neg = sum(1 for w in NEG_WORDS if w in head)
    if any(w in head for w in NEGATION_WORDS):
        # 被否掉/被澄清的那条负面不计入；若是「撤销/结束/未发现」这类，视为转为正面
        neg = max(0, neg - 1)
        if any(w in head for w in RESOLVE_WORDS):
            pos += 1
    # 「裁员少于原计划」这类是对负面事件的削弱，不该按利空算
    if "裁员" in head and any(w in head for w in ("减少", "低于", "缩减", "暂缓", "取消")):
        neg = max(0, neg - 1)
    # 纯宏观/汇率类新闻不指向具体个股，不给方向分（避免把美元走强当成某只票的利多）
    macro_only = any(w in head for w in ("美元", "欧元", "汇率", "美债", "收益率", "日元", "美联储"))
    company_hit = any(k.lower() in head.lower() for k in KEYWORDS_ALL) if KEYWORDS_ALL else False
    if macro_only and not company_hit:
        return 0
    return max(-2, min(2, pos - neg))


def _weight_score(text: str) -> int:
    score = 0
    for word in HIGH_WEIGHT:
        if word.lower() in text.lower():
            score += 3
    for word in MED_WEIGHT:
        if word.lower() in text.lower():
            score += 2
    for word in LOW_WEIGHT:
        if word.lower() in text.lower():
            score += 1
    return score


def filter_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """黑名单一票否决 + 权重阈值（live 2 分 / article 1 分）。"""
    kept = []
    for it in items:
        text = (it.get("text") or "").strip()
        if not text:
            continue
        if any(bad in text for bad in NEWS_BLACKLIST):
            continue
        kind = it.get("kind") or "live"
        threshold = 2 if kind == "live" else 1
        score = _weight_score(text)
        if score < threshold:
            continue
        it["importance"] = min(3, 1 + score // 3)
        it["score"] = score
        it["kind"] = kind
        kept.append(it)
    kept.sort(key=lambda x: (-(x.get("score") or 0), -(x.get("ts") or 0)))
    return kept


class ExtraMixin:
    """由 TradingService 继承：会话、上下文、盘中策略。"""

    # -- news storage ---------------------------------------------------
    @staticmethod
    def _news_ddl(conn: sqlite3.Connection) -> None:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS news (
              id TEXT PRIMARY KEY, ts REAL NOT NULL, channel TEXT, title TEXT NOT NULL,
              source TEXT DEFAULT '华尔街见闻', url TEXT, symbols TEXT, sentiment INTEGER DEFAULT 0,
              kind TEXT DEFAULT 'live', importance INTEGER DEFAULT 0, tags TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_news_ts ON news(ts);
            """
        )
        for stmt in (
            "ALTER TABLE news ADD COLUMN kind TEXT DEFAULT 'live'",
            "ALTER TABLE news ADD COLUMN importance INTEGER DEFAULT 0",
            "ALTER TABLE news ADD COLUMN tags TEXT",
        ):
            try:
                conn.execute(stmt)
            except sqlite3.OperationalError:
                pass

    def _news_migrate(self, conn) -> None:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(news)")}
        if "fp" not in cols:
            conn.execute("ALTER TABLE news ADD COLUMN fp TEXT")
        if "dup_of" not in cols:
            conn.execute("ALTER TABLE news ADD COLUMN dup_of TEXT")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_news_fp ON news(fp)")

    def save_news(self, items: list[dict[str, Any]]) -> int:
        if not items:
            return 0
        rows = []
        for it in items:
            text = (it.get("text") or "").strip()
            if not text:
                continue
            fp = news_fingerprint(text)
            nid = __import__("hashlib").sha256(f"{fp}|{int(it.get('ts') or 0) // 21600}".encode()).hexdigest()[:24]
            symbols = [s for s, kws in KEYWORDS.items() if any(k.lower() in text.lower() for k in kws)]
            tags = sorted({w for w in (HIGH_WEIGHT + MED_WEIGHT) if w.lower() in text.lower()})[:6]
            rows.append((nid, float(it.get("ts") or time.time()), it.get("channel") or "",
                         text[:1000], ",".join(symbols), score_text(text),
                         it.get("kind") or "live", int(it.get("importance") or 0), ",".join(tags), fp,
                         (it.get("url") or "").strip()))
        with self._connect() as conn:
            self._news_ddl(conn)
            self._news_migrate(conn)
            recent = [dict(r) for r in conn.execute(
                "SELECT id, ts, fp, symbols, sentiment FROM news"
                " WHERE ts > ? AND dup_of IS NULL AND fp IS NOT NULL",
                (time.time() - 21600,))]
            before = conn.total_changes
            new_items: list[dict[str, Any]] = []
            for r in rows:
                fp = r[9]
                dup = None
                for old in recent:
                    ofp = old.get("fp") or ""
                    if not ofp:
                        continue
                    if abs(float(old.get("ts") or 0) - r[1]) > 1800:
                        continue      # 只和半小时内的推送比对，跨时段的同类表述不算重复
                    old_senti = int(old.get("sentiment") or 0)
                    new_senti = int(r[5] or 0)
                    # 一多一空绝不合并：宁可重复显示，也不让利好被利空吃掉
                    if (old_senti > 0 and new_senti < 0) or (old_senti < 0 and new_senti > 0):
                        continue
                    ev_old, ev_new = news_events(ofp), news_events(fp)
                    # 事件词不同就不合并：例如「Arm 涨幅收窄」vs「Arm 涨幅收窄 + 被做空」是两条新闻
                    if ev_old != ev_new:
                        continue
                    if ofp.startswith(fp[:25]) or fp.startswith(ofp[:25]):
                        dup = old["id"]
                        break
                    try:
                        from difflib import SequenceMatcher
                        if SequenceMatcher(None, ofp[:120], fp[:120]).ratio() >= 0.82:
                            dup = old["id"]
                            break
                    except Exception:  # noqa: BLE001
                        pass
                    # 更激进的事件聚类：同一标的 + 同一半小时 + 关键词重叠 ≥0.28
                    old_syms = {x for x in str(old.get("symbols") or "").split(",") if x}
                    new_syms = {x for x in str(r[4] or "").split(",") if x}
                    if old_syms & new_syms:
                        a, b = news_tokens(ofp), news_tokens(fp)
                        if a and b and len(a & b) / len(a | b) >= 0.28:
                            dup = old["id"]
                            break
                if dup:
                    continue
                conn.execute(
                    "INSERT OR IGNORE INTO news(id, ts, channel, title, source, symbols,"
                    " sentiment, kind, importance, tags, fp, url)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (r[0], r[1], r[2], r[3], "华尔街见闻", r[4], r[5], r[6], r[7], r[8], r[9],
                     r[10] if len(r) > 10 else None),
                )
                recent.append({"id": r[0], "ts": r[1], "fp": fp, "symbols": r[4],
                               "sentiment": r[5]})
                new_items.append({"id": r[0], "title": r[3], "kind": r[6], "importance": r[7]})
            inserted = conn.total_changes - before
            conn.execute("DELETE FROM news WHERE ts < ?", (time.time() - NEWS_TTL_DAYS * 86400,))
        # LLM 二次判定（后台线程，失败不影响主链路，只写 llm_* 字段）
        if new_items:
            try:
                from .llm_news import enqueue as _llm_enqueue
                _llm_enqueue(self.db_path, list(KEYWORDS.keys()), new_items)
            except Exception:  # noqa: BLE001
                pass
        return inserted

    @staticmethod
    def _av_key() -> str:
        """读取 Alpha Vantage Key：环境变量 > var/av_key.txt > demo。"""
        env = (os.environ.get("ALPHAVANTAGE_API_KEY") or os.environ.get("AV_API_KEY") or "").strip()
        if env:
            return env
        for path in ("/home/ubuntu/binancetrade/var/av_key.txt", "var/av_key.txt"):
            try:
                val = pathlib.Path(path).read_text().strip()
                if val:
                    return val
            except Exception:  # noqa: BLE001
                continue
        return "demo"

    def _sync_earnings_av(self, key: str | None = None) -> dict:
        """Alpha Vantage 备源：CSV 解析后写入 events。"""
        rev = {v: k for k, v in EARNINGS_SYMBOLS.items()}
        added = matched = 0
        try:
            req = urllib.request.Request(
                EARNINGS_AV_URL.format(key=key or self._av_key()),
                headers={"User-Agent": "binancetrade-earnings/1.0"},
            )
            raw = urllib.request.urlopen(req, timeout=25).read().decode("utf-8", "replace")
        except Exception as exc:  # noqa: BLE001
            return {"source": "alphavantage", "error": str(exc)[:200], "added": 0}
        lines = raw.strip().splitlines()
        if len(lines) < 2 or "symbol" not in lines[0]:
            return {"source": "alphavantage", "error": "unexpected csv", "added": 0}
        with self._connect() as conn:
            conn.executescript(
                "CREATE TABLE IF NOT EXISTS events ("
                " id INTEGER PRIMARY KEY, symbol TEXT, kind TEXT, title TEXT,"
                " ts REAL NOT NULL, impact TEXT DEFAULT 'mid', created_at REAL DEFAULT 0);"
            )
            for line in lines[1:]:
                parts = line.split(",")
                if len(parts) < 7:
                    continue
                ticker = parts[0].strip().upper()
                if ticker not in rev:
                    continue
                try:
                    day = datetime.strptime(parts[2].strip(), "%Y-%m-%d")
                except ValueError:
                    continue
                tod = parts[6].strip()
                # Alpha Vantage 用 post-market / pre-market，Nasdaq 用 time-after-hours
                hour = 21 if ("after" in tod or "post" in tod) else 12
                ts = datetime(day.year, day.month, day.day, hour, 0, tzinfo=timezone.utc).timestamp()
                symbol = rev[ticker]
                if conn.execute(
                    "SELECT 1 FROM events WHERE symbol=? AND kind=? "
                    "AND date(ts,'unixepoch') = date(?, 'unixepoch')",
                    (symbol, "财报", ts),
                ).fetchone():
                    continue
                matched += 1
                title = f"{ticker} 财报（{parts[2].strip()} {tod or '时间未定'}，预期 EPS {parts[4].strip() or '-'}）"
                conn.execute(
                    "INSERT INTO events(symbol,kind,title,ts,impact,created_at) VALUES(?,?,?,?,?,?)",
                    (symbol, "财报", title[:200], ts, "high", time.time()),
                )
                added += 1
        return {"source": "alphavantage", "matched": matched, "added": added, "ts": time.time()}

# -- 财报日历 -------------------------------------------------------
    def sync_earnings(self, days: int = 21) -> dict[str, Any]:
        """从 Nasdaq 公开接口拉未来财报，写入 events 表（去重）。"""
        from datetime import date as _date, timedelta as _td

        rev = {v: k for k, v in EARNINGS_SYMBOLS.items()}
        added, scanned, days_with_data = 0, 0, 0
        today = datetime.now(timezone.utc).date()
        with self._connect() as conn:
            conn.executescript(
                "CREATE TABLE IF NOT EXISTS events ("
                " id INTEGER PRIMARY KEY, symbol TEXT, kind TEXT, title TEXT,"
                " ts REAL NOT NULL, impact TEXT DEFAULT 'mid', created_at REAL DEFAULT 0);"
            )
            for i in range(days):
                day = today + _td(days=i)
                url = EARNINGS_URL.format(date=day.isoformat())
                try:
                    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                    payload = json.loads(urllib.request.urlopen(req, timeout=15).read().decode())
                except Exception:  # noqa: BLE001
                    continue
                rows = (payload.get("data") or {}).get("rows") or []
                if rows:
                    days_with_data += 1
                for row in rows:
                    ticker = (row.get("symbol") or "").upper()
                    if ticker not in rev:
                        continue
                    scanned += 1
                    when = row.get("time") or ""
                    hour = 21 if "after" in when else 12
                    ts = datetime(day.year, day.month, day.day, hour, 0, tzinfo=timezone.utc).timestamp()
                    symbol = rev[ticker]
                    # 按「标的 + 类型 + 日期」去重，避免盘前/盘后时间差导致重复
                    exists = conn.execute(
                        "SELECT 1 FROM events WHERE symbol=? AND kind=? "
                        "AND date(ts,'unixepoch') = date(?, 'unixepoch')",
                        (symbol, "财报", ts),
                    ).fetchone()
                    if exists:
                        continue
                    eps = row.get("epsForecast") or "-"
                    title = f"{ticker} 财报（{day.isoformat()} {when or '时间未定'}，预期 EPS {eps}）"
                    conn.execute(
                        "INSERT INTO events(symbol,kind,title,ts,impact,created_at) VALUES(?,?,?,?,?,?)",
                        (symbol, "财报", title[:200], ts, "high", time.time()),
                    )
                    added += 1
        result = {"source": "nasdaq", "days": days, "days_with_data": days_with_data,
                  "matched": scanned, "added": added, "ts": time.time()}
        if scanned == 0:
            fb = self._sync_earnings_av()
            result["fallback"] = fb
            result["matched"] = fb.get("matched", 0)
            result["added"] = fb.get("added", 0)
        return result

    def earnings_view(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._connect() as conn:
            conn.executescript(
                "CREATE TABLE IF NOT EXISTS events ("
                " id INTEGER PRIMARY KEY, symbol TEXT, kind TEXT, title TEXT,"
                " ts REAL NOT NULL, impact TEXT DEFAULT 'mid', created_at REAL DEFAULT 0);"
            )
            return [dict(r) for r in conn.execute(
                "SELECT * FROM events WHERE kind='财报' AND ts >= ? ORDER BY ts LIMIT ?",
                (time.time() - 86400, limit),
            )]

# -- 候选发现 -------------------------------------------------------
    def _cand_ddl(self, conn) -> None:
        conn.executescript(
            "CREATE TABLE IF NOT EXISTS candidates ("
            " ticker TEXT PRIMARY KEY, symbol TEXT, name TEXT, sector TEXT,"
            " side TEXT, score REAL, mentions INTEGER, reason TEXT,"
            " status TEXT DEFAULT 'proposed', created_at REAL, updated_at REAL);"
        )

    def scan_candidates(self, limit_news: int = 60) -> dict:
        """从重要新闻中提取新标的，写入 candidates（proposed）。"""
        from .trading import us_ticker  # 延迟导入，避免与 trading.py 循环依赖

        news = self.news_recent(limit_news)
        existing = {r["symbol"] for r in self.symbols()}
        existing_tickers = {us_ticker(s) for s in existing}
        found: dict[str, dict] = {}

        for item in news:
            imp = int(item.get("importance") or 0)
            if imp < 2:
                continue
            text = str(item.get("title") or "")
            senti = int(item.get("sentiment") or 0)
            # 只认「标题里点名该公司」的新闻，并且按标题去重：
            # 大盘综述常在正文顺带提到公司，按正文匹配会把热度分刷虚（SKHY/6.0 就是这么来的）
            head = text.split("\n")[0][:90]
            body = text.lower()
            for name, ticker in COMPANY_MAP.items():
                low = name.lower()
                # 标题点名 → 直接算；只在正文出现 → 必须是重要度 ≥3 的大新闻才算
                if low not in head.lower() and not (imp >= 3 and low in body):
                    continue
                if ticker in existing_tickers:
                    continue
                rec = found.setdefault(ticker, {"ticker": ticker, "name": name, "mentions": 0,
                                                "sentiment": 0, "theme": "", "headlines": [],
                                                "seen": set(), "weight": 0})
                if head in rec["seen"]:
                    continue
                rec["seen"].add(head)
                rec["mentions"] += 1
                rec["weight"] += imp           # 重要度加权
                rec["sentiment"] += senti
                if len(rec["headlines"]) < 2:
                    rec["headlines"].append(text[:80])
                for words, direction, label in THEME_RULES:
                    if any(w in text for w in words):
                        rec["theme"] = f"{label}({'+' if direction > 0 else '-'})"
                        rec["direction"] = direction
                        break

        # 只在币安有对应永续合约的才纳入
        try:
            info = self._gw("GET", "/fapi/v1/exchangeInfo", signed=False)
            tradable = {s["symbol"] for s in info.get("symbols", []) if s.get("status") == "TRADING"}
        except Exception:  # noqa: BLE001
            tradable = set()

        added = 0
        with self._connect() as conn:
            self._cand_ddl(conn)
            for ticker, rec in found.items():
                symbol = ticker + "USDT"
                if tradable and symbol not in tradable:
                    continue
                direction = rec.get("direction", 0)
                if rec.get("direction", 0) != 0:
                    side = "LONG" if rec["direction"] > 0 else "SHORT"
                elif rec["sentiment"] > 0:
                    side = "LONG"
                elif rec["sentiment"] < 0:
                    side = "SHORT"
                else:
                    side = "WATCH"   # 方向不明，先观察
                # 打分口径：独立标题数 ×2 + 重要度 - 情绪绝对值的 1/2 + 主题加成
                score = (rec["mentions"] * 2
                         + round(rec.get("weight", 0) / 3.0, 1)
                         + abs(rec["sentiment"]) / 2
                         + (1 if rec.get("theme") else 0))
                reason = "；".join(filter(None, [
                    f"新闻提及 {rec['mentions']} 次",
                    f"情绪 {rec['sentiment']:+d}",
                    rec.get("theme") or "",
                    (rec["headlines"][0] if rec["headlines"] else ""),
                ]))
                rec.pop("seen", None)
                # 标的自检：合约存在 + 成交额 ≥1 亿 + 点差 ≤0.15%，通过才进「待加入宇宙」队列
                status, check_note = "pending_universe", ""
                try:
                    tk = self._gw("GET", "/fapi/v1/ticker/24hr", {"symbol": symbol}, signed=False)
                    vol = float(tk.get("quoteVolume") or 0)
                    book = self._gw("GET", "/fapi/v1/depth", {"symbol": symbol, "limit": 5}, signed=False)
                    bid = float(book["bids"][0][0]) if book.get("bids") else 0
                    ask = float(book["asks"][0][0]) if book.get("asks") else 0
                    spread = (ask - bid) / bid * 100 if bid and ask else 99
                    check_note = f"自检：成交额 {vol/1e8:.2f} 亿、点差 {spread:.3f}%"
                    if vol < 1e8 or spread > 0.15:
                        status = "rejected"
                        check_note += "（未达 1 亿/0.15% 门槛，仅观察）"
                except Exception as exc:  # noqa: BLE001
                    status = "rejected"
                    check_note = f"自检失败：{str(exc)[:60]}"
                reason = f"{reason}；{check_note}" if check_note else reason
                cur = conn.execute(
                    "INSERT INTO candidates(ticker,symbol,name,sector,side,score,mentions,reason,"
                    "status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)"
                    " ON CONFLICT(ticker) DO UPDATE SET score=excluded.score, side=excluded.side,"
                    " mentions=excluded.mentions, reason=excluded.reason, status=excluded.status,"
                    " updated_at=excluded.updated_at"
                    " WHERE candidates.status IN ('proposed','pending_universe')",
                    (ticker, symbol, rec["name"], "待分类", side, float(score), rec["mentions"],
                     reason[:400], status, time.time(), time.time()),
                )
                added += cur.rowcount
        # 过期清理：6 小时没再被点名、且仍处于待审的候选，标为 expired，
        # 避免「大盘综述刷出来的高分」长期挂在候选池里误导决策
        with self._connect() as conn:
            conn.execute("UPDATE candidates SET status='expired', updated_at=? "
                         "WHERE status IN ('proposed','pending_universe') AND updated_at < ?",
                         (time.time(), time.time() - 6 * 3600))
        auto = self._auto_adopt_candidates()
        return {"news_scanned": len(news), "matched": len(found), "upserted": added,
                "auto_adopted": auto}

    def _auto_adopt_candidates(self) -> list[dict]:
        """分数够高或情绪极端时自动进池；每次最多 AUTO_ADOPT_MAX_PER_SCAN 个。"""
        adopted: list[dict] = []
        with self._connect() as conn:
            self._cand_ddl(conn)
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM candidates WHERE status IN ('proposed','pending_universe')"
                " ORDER BY score DESC"
            )]
            for row in rows:
                if len(adopted) >= AUTO_ADOPT_MAX_PER_SCAN:
                    break
                side = row["side"]
                if side not in ("LONG", "SHORT"):
                    continue
                if row["symbol"] in EXCLUDED_SYMBOLS:
                    continue
                reason_text = row["reason"] or ""
                # 只有通过标的自检的候选才允许自动进池；被成交额门槛挡掉的
                # （reason 里带「未达 1 亿」）仍留在候选池等人工处理。
                if "自检：" not in reason_text or "未达 1 亿" in reason_text:
                    continue
                extreme = False
                for token in ("情绪 +3", "情绪 -3", "情绪 +4", "情绪 -4", "情绪 +5", "情绪 -5"):
                    if token in reason_text:
                        extreme = True
                        break
                if float(row["score"] or 0) < AUTO_ADOPT_SCORE and not extreme:
                    continue
                bias = 1 if side == "LONG" else -1
                conn.execute(
                    "INSERT INTO symbols(symbol,sector,bias,enabled,note) VALUES(?,?,?,1,?)"
                    " ON CONFLICT(symbol) DO UPDATE SET bias=excluded.bias, enabled=1,"
                    " note=CASE WHEN note IS NULL OR note='' OR note LIKE '自动采纳：%'"
                    " THEN excluded.note ELSE note END",
                    (row["symbol"], "新闻驱动", bias,
                     f"自动采纳：{reason_text[:120]}；等流动起来再评估"),
                )
                conn.execute(
                    "UPDATE candidates SET status='adopted', updated_at=?,"
                    " reason = reason || '｜自动采纳' WHERE ticker=?",
                    (time.time(), row["ticker"]),
                )
                adopted.append({"symbol": row["symbol"], "bias": bias, "score": row["score"]})
        return adopted

    def candidates_view(self, status: str = "proposed", limit: int = 50) -> list[dict]:
        with self._connect() as conn:
            self._cand_ddl(conn)
            if status == "all":
                rows = conn.execute(
                    "SELECT * FROM candidates ORDER BY score DESC LIMIT ?", (limit,)).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM candidates WHERE status=? ORDER BY score DESC LIMIT ?",
                    (status, limit)).fetchall()
            return [dict(r) for r in rows]

    def adopt_candidate(self, symbol: str, sector: str = "自选", bias: int | None = None) -> dict:
        """把候选写进 symbols 并启用；bias 不传则按候选方向。"""
        symbol = symbol.upper()
        if symbol in EXCLUDED_SYMBOLS:
            raise ValueError(EXCLUDED_SYMBOLS[symbol])
        with self._connect() as conn:
            self._cand_ddl(conn)
            row = conn.execute("SELECT * FROM candidates WHERE symbol=?", (symbol,)).fetchone()
            if not row:
                raise ValueError("候选不存在")
            side = row["side"]
            b = int(bias) if bias is not None else (1 if side == "LONG" else -1)
            conn.execute(
                "INSERT INTO symbols(symbol,sector,bias,enabled) VALUES(?,?,?,1)"
                " ON CONFLICT(symbol) DO UPDATE SET sector=excluded.sector, bias=excluded.bias, enabled=1",
                (symbol, sector, b),
            )
            conn.execute("UPDATE candidates SET status='adopted', updated_at=? WHERE symbol=?",
                         (time.time(), symbol))
        return {"symbol": symbol, "bias": b, "sector": sector, "status": "adopted"}

    def reject_candidate(self, symbol: str) -> dict:
        symbol = symbol.upper()
        with self._connect() as conn:
            self._cand_ddl(conn)
            conn.execute("UPDATE candidates SET status='rejected', updated_at=? WHERE symbol=?",
                         (time.time(), symbol))
        return {"symbol": symbol, "status": "rejected"}

    def news_sync(self) -> dict[str, Any]:
        """定时同步入口：抓取 → 过滤 → 结构化入库，返回统计。"""
        try:
            raw = fetch_news()
            kept = filter_items(raw)
            inserted = self.save_news(kept)
            result = {"fetched": len(raw), "kept": len(kept), "inserted": inserted,
                      "ts": time.time(), "error": None}
        except Exception as exc:  # noqa: BLE001
            result = {"fetched": 0, "kept": 0, "inserted": 0, "ts": time.time(),
                      "error": str(exc)[:200]}
        SYNC_STATE["last"] = result
        SYNC_STATE["error"] = result.get("error")
        return result

    def start_news_sync(self) -> None:
        """后台线程：启动即补抓一次，之后每 6 分钟同步。"""
        if SYNC_STATE.get("thread"):
            return

        def loop() -> None:
            time.sleep(5)
            try:
                self.sync_earnings()
            except Exception:  # noqa: BLE001
                pass
            last_earnings = time.time()
            while True:
                self.news_sync()
                # 新闻驱动 shadow：只记录，不触发任何真实交易。挂在同一个
                # news-sync 线程里，节流 60 秒（循环本身 360 秒一轮）。
                if time.time() - globals().get("_LAST_NEWS_SHADOW", 0) >= NEWS_SHADOW_INTERVAL_SECONDS:
                    try:
                        self.news_shadow_scan()
                    except Exception:  # noqa: BLE001
                        pass
                    globals()["_LAST_NEWS_SHADOW"] = time.time()
                if time.time() - globals().get("_LAST_PRUNE", 0) > 24 * 3600:
                    try:
                        self.prune_data()
                    except Exception:  # noqa: BLE001
                        pass
                    globals()["_LAST_PRUNE"] = time.time()
                if time.time() - globals().get("_LAST_SYMCHECK", 0) > 6 * 3600:
                    try:
                        self.validate_symbols()
                    except Exception:  # noqa: BLE001
                        pass
                    globals()["_LAST_SYMCHECK"] = time.time()
                if time.time() - globals().get("_LAST_SHADOW", 0) > 300:
                    try:
                        self.record_signal_outcomes()
                    except Exception:  # noqa: BLE001
                        pass
                    globals()["_LAST_SHADOW"] = time.time()
                if time.time() - globals().get("_LAST_CAND_SCAN", 0) > 3600:
                    try:
                        self.scan_candidates()
                    except Exception:  # noqa: BLE001
                        pass
                    globals()["_LAST_CAND_SCAN"] = time.time()
                if time.time() - last_earnings > 6 * 3600:
                    try:
                        self.sync_earnings()
                    except Exception:  # noqa: BLE001
                        pass
                    last_earnings = time.time()
                time.sleep(SYNC_INTERVAL_SECONDS)

        thread = __import__("threading").Thread(target=loop, name="news-sync", daemon=True)
        SYNC_STATE["thread"] = thread
        thread.start()

    def news_recent(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._connect() as conn:
            self._news_ddl(conn)
            return [dict(r) for r in conn.execute(
                "SELECT id,ts,channel,kind,title,url,symbols,sentiment,importance,tags"
                " FROM news WHERE dup_of IS NULL ORDER BY ts DESC LIMIT ?", (limit,)
            )]

    def news_stats(self) -> dict[str, Any]:
        with self._connect() as conn:
            self._news_ddl(conn)
            total = conn.execute("SELECT COUNT(*) FROM news").fetchone()[0]
            oldest = conn.execute("SELECT MIN(ts) FROM news").fetchone()[0]
        fmt = lambda v: datetime.fromtimestamp(v, tz=timezone.utc).strftime("%Y-%m-%d %H:%M") if v else None  # noqa: E731
        return {"total": total, "oldest": fmt(oldest), "ttl_days": NEWS_TTL_DAYS}

    # -- context --------------------------------------------------------
    def context_cards(self, *, refresh: bool = False) -> dict[str, Any]:
        now = time.time()
        if not refresh and now - _CONTEXT_MEMORY["ts"] < CONTEXT_CACHE_SECONDS and _CONTEXT_MEMORY["cards"]:
            return {"generated_at": _CONTEXT_MEMORY["ts"], "cards": _CONTEXT_MEMORY["cards"],
                    "news": self.news_stats()}
        raw_items = fetch_news()
        items = filter_items(raw_items)
        self.save_news(items)
        cards: dict[str, Any] = {}
        for symbol, kws in KEYWORDS.items():
            hits_raw = [it["text"] for it in items if any(k.lower() in it["text"].lower() for k in kws)]
            seen_fp: set[str] = set()
            hits: list[str] = []
            for h in hits_raw:
                f = news_fingerprint(h)
                if f in seen_fp:
                    continue        # 同一事件的重复推送只算一次
                seen_fp.add(f)
                hits.append(h)
            # 同一事件只计一次情绪；若同时出现利多与利空，取「更占优的一侧」而不是正负相抵，
            # 避免一条强利空被两条弱利多抵消后变成中性（会误放行）
            per = [score_text(h) for h in hits]
            pos = sum(x for x in per if x > 0)
            neg = sum(x for x in per if x < 0)
            if pos and neg:
                senti = max(-3, min(3, pos if pos >= abs(neg) else neg))
                conflict = True
            else:
                senti = max(-3, min(3, pos + neg))
                conflict = False
            # 事件标志必须「点名该公司」，否则泛泛的行情综述（含国会/听证等词）会造成误否决
            strict_kws = [k for k in kws if k not in GENERIC_KEYWORDS]
            # 只看标题（正文首行）：泛泛的行情综述常在正文提到公司，用正文会造成误否决
            titles = [h.split("\n")[0][:90] for h in hits]
            named_hits = [t for t in titles if any(k.lower() in t.lower() for k in strict_kws)]
            event_flags = sorted({w for t in named_hits for w in EVENT_WORDS if w in t})
            upcoming = self._upcoming_events(symbol)
            if upcoming:
                event_flags = sorted(set(event_flags) | {e["kind"] for e in upcoming})
            base = self._symbol_fundamentals().get(symbol) or FUNDAMENTALS.get(symbol, {})
            f_score = int(base.get("fund_score", base.get("score", 0)) or 0)
            high_impact = any(e.get("impact") == "high" for e in upcoming) if upcoming else False
            soon = bool(base.get("event_soon")) or bool(upcoming)
            e_score = -2 if (soon and (event_flags or high_impact)) else (0 if not soon else -1)
            n_score = 1 if senti >= 2 else (-1 if senti <= -2 else 0)
            total = f_score + e_score + n_score
            bias = -1 if total <= -2 else (1 if total >= 2 else 0)
            cards[symbol] = {
                "fundamental": f_score, "event": e_score, "news": n_score, "total": total,
                "bias": bias, "veto": e_score <= -2, "news_hits": len(hits),
                "event_flags": event_flags, "headline": hits[0][:90] if hits else "",
                "news_conflict": conflict,
                "event_evidence": [h[:70] for h in named_hits[:2]],
                "note": base.get("note", ""),
            }
        _CONTEXT_MEMORY["ts"] = now
        _CONTEXT_MEMORY["cards"] = cards
        return {"generated_at": now, "cards": cards, "news": self.news_stats()}

    def context_view(self) -> dict[str, Any]:
        return self.context_cards(refresh=True)

    def _symbol_fundamentals(self) -> dict[str, dict[str, Any]]:
        """从 symbols 表读基本面，DB 不可用时回退常量。"""
        try:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT symbol, fund_score, event_soon, earnings_date, note FROM symbols"
                ).fetchall()
            out = {}
            for r in rows:
                out[r["symbol"]] = {
                    "fund_score": int(r["fund_score"] or 0),
                    "event_soon": bool(r["event_soon"]),
                    "earnings_date": r["earnings_date"],
                    "note": r["note"] or "",
                }
            return out
        except Exception:  # noqa: BLE001
            return {}

    def _upcoming_events(self, symbol: str, hours: int = 72) -> list[dict[str, Any]]:
        """读取 72 小时内的事件（财报/听证/发布会等）。"""
        try:
            now = time.time()
            with self._connect() as conn:
                conn.executescript(
                    "CREATE TABLE IF NOT EXISTS events ("
                    " id INTEGER PRIMARY KEY, symbol TEXT, kind TEXT, title TEXT,"
                    " ts REAL NOT NULL, impact TEXT DEFAULT 'mid',"
                    " created_at REAL DEFAULT 0);"
                )
                rows = conn.execute(
                    "SELECT symbol, kind, title, ts, impact FROM events "
                    "WHERE symbol IN (?, 'ALL') AND ts BETWEEN ? AND ? ORDER BY ts",
                    (symbol, now - hours * 3600, now + hours * 3600),
                ).fetchall()
            return [dict(r) for r in rows]
        except Exception:  # noqa: BLE001
            return []

    def events_view(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as conn:
            conn.executescript(
                "CREATE TABLE IF NOT EXISTS events ("
                " id INTEGER PRIMARY KEY, symbol TEXT, kind TEXT, title TEXT,"
                " ts REAL NOT NULL, impact TEXT DEFAULT 'mid', created_at REAL DEFAULT 0);"
            )
            return [dict(r) for r in conn.execute(
                "SELECT * FROM events ORDER BY ts DESC LIMIT ?", (limit,)
            )]

    def add_event(self, symbol: str, kind: str, title: str, ts: float, impact: str = "mid") -> dict[str, Any]:
        with self._connect() as conn:
            conn.executescript(
                "CREATE TABLE IF NOT EXISTS events ("
                " id INTEGER PRIMARY KEY, symbol TEXT, kind TEXT, title TEXT,"
                " ts REAL NOT NULL, impact TEXT DEFAULT 'mid', created_at REAL DEFAULT 0);"
            )
            cur = conn.execute(
                "INSERT INTO events(symbol,kind,title,ts,impact,created_at) VALUES(?,?,?,?,?,?)",
                (symbol.upper(), kind, title[:200], float(ts), impact, time.time()),
            )
            return {"id": cur.lastrowid, "symbol": symbol.upper(), "kind": kind,
                    "title": title, "ts": float(ts), "impact": impact}

    # -- 崩盘反弹影子模块（只记录、不下单）--------------------------------
    SHADOW_SYMBOLS = ("BTCUSDT", "ETHUSDT", "COINUSDT", "MSTRUSDT", "HOODUSDT")

    def _shadow_ddl(self, conn) -> None:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS shadow_reversal("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, symbol TEXT, price REAL,"
            " cond_json TEXT, r5 REAL, r15 REAL, r30 REAL, r60 REAL, note TEXT)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_shadow_ts ON shadow_reversal(ts)")

    def shadow_scan(self, probe: bool = False) -> list[dict[str, Any]]:
        """六条力竭条件全满足才记一条，用于验证「杀跌反弹」是否真有正期望。"""
        out: list[dict[str, Any]] = []
        now = time.time()
        with self._connect() as conn:
            self._shadow_ddl(conn)
            recent = {r["symbol"] for r in conn.execute(
                "SELECT symbol FROM shadow_reversal WHERE ts > ?", (now - 7200,))}
        for symbol in self.SHADOW_SYMBOLS:
            if symbol in recent and not probe:
                continue
            try:
                tk = self._gw("GET", "/fapi/v1/ticker/24hr", {"symbol": symbol}, signed=False)
                drop = float(tk.get("priceChangePercent") or 0)
                prem = self._gw("GET", "/fapi/v1/premiumIndex", {"symbol": symbol}, signed=False)
                f_apr = float(prem.get("lastFundingRate") or 0) * 3 * 365 * 100
                ks = self._klines(symbol, "5m", 40)
                closes = [float(k[4]) for k in ks]
                highs = [float(k[2]) for k in ks]
                lows = [float(k[3]) for k in ks]
                vols = [float(k[5]) for k in ks]
                if len(closes) < 25:
                    continue
                rng = highs[-1] - lows[-1]
                lower_wick = min(closes[-1], highs[-1]) - lows[-1]
                base = sorted(vols[-21:-1])[len(vols[-21:-1]) // 2] or 1
                climax = vols[-1] >= 2.5 * base
                no_new_low = closes[-1] > lows[-2] and closes[-1] > lows[-1]
                reclaim = closes[-1] > highs[-2] and closes[-1] > self._ema(closes[-20:], 20)
                try:
                    taker = self._gw("GET", "/futures/data/takerlongshortRatio",
                                     {"symbol": symbol, "period": "5m", "limit": 2}, signed=False)
                    buy_ratio = float(taker[-1].get("buySellRatio") or 0) if taker else 0.0
                except Exception:  # noqa: BLE001
                    buy_ratio = 0.0
                try:
                    oi = self._gw("GET", "/futures/data/openInterestHist",
                                  {"symbol": symbol, "period": "1h", "limit": 2}, signed=False)
                    oi_chg = (float(oi[-1]["sumOpenInterest"]) / float(oi[0]["sumOpenInterest"]) - 1) * 100 if len(oi) >= 2 else 0.0
                except Exception:  # noqa: BLE001
                    oi_chg = 0.0
                cond = {
                    "drop24_pct": round(drop, 2),
                    "funding_apr": round(f_apr, 1),
                    "volume_climax": climax,
                    "lower_wick_ratio": round(lower_wick / rng, 2) if rng else 0,
                    "no_new_low": no_new_low,
                    "reclaim": reclaim,
                    "taker_buy_ratio": round(buy_ratio, 2),
                    "oi_1h_change": round(oi_chg, 2),
                }
                passed = (drop <= -8 and f_apr <= -30 and climax
                          and (lower_wick / rng >= 0.5 if rng else False)
                          and no_new_low and reclaim and buy_ratio >= 1.2 and oi_chg <= -5)
                if probe:
                    out.append({"symbol": symbol, "passed": bool(passed), **cond})
                if passed and not probe:
                    with self._connect() as conn:
                        self._shadow_ddl(conn)
                        conn.execute(
                            "INSERT INTO shadow_reversal(ts,symbol,price,cond_json) VALUES(?,?,?,?)",
                            (now, symbol, float(tk.get("lastPrice") or 0), json.dumps(cond, ensure_ascii=False)))
                    out.append({"symbol": symbol, **cond})
            except Exception:  # noqa: BLE001
                continue
        self._shadow_fill_outcomes()
        return out

    def _shadow_fill_outcomes(self) -> None:
        """回填 5/15/30/60 分钟收益，形成可统计的样本。"""
        now = time.time()
        with self._connect() as conn:
            self._shadow_ddl(conn)
            rows = [dict(r) for r in conn.execute(
                "SELECT id,ts,symbol,price,r5,r15,r30,r60 FROM shadow_reversal"
                " WHERE ts > ? AND (r5 IS NULL OR r15 IS NULL OR r30 IS NULL OR r60 IS NULL)",
                (now - 7200,))]
        for r in rows:
            try:
                tk = self._gw("GET", "/fapi/v1/ticker/24hr", {"symbol": r["symbol"]}, signed=False)
                cur = float(tk.get("lastPrice") or 0)
                if not cur or not r["price"]:
                    continue
                ret = (cur / float(r["price"]) - 1) * 100
                age = (now - float(r["ts"])) / 60
                sets = []
                for col, mins in (("r5", 5), ("r15", 15), ("r30", 30), ("r60", 60)):
                    if r[col] is None and age >= mins:
                        sets.append((col, round(ret, 3)))
                if sets:
                    with self._connect() as conn:
                        conn.execute(
                            "UPDATE shadow_reversal SET " + ",".join(f"{c}=?" for c, _ in sets)
                            + " WHERE id=?", [v for _, v in sets] + [r["id"]])
            except Exception:  # noqa: BLE001
                continue

    def _ctx_allows(self, symbol: str, side: str, cards: dict[str, Any]) -> tuple[bool, str]:
        card = (cards or {}).get(symbol) or {}
        if card.get("veto"):
            ev = int(card.get("event") or 0)
            aligned = (ev < 0 and side == "SHORT") or (ev > 0 and side == "LONG")
            if not aligned:
                return False, f"上下文否决（事件：{','.join(card.get('event_flags') or []) or '事件风险'}）"
        bias = int(card.get("bias") or 0)
        if bias and ((bias > 0) != (side == "LONG")):
            return False, f"上下文偏好{'多' if bias > 0 else '空'}，与信号方向冲突"
        return True, ""

    # -- 新闻驱动 shadow（只记录，不下单）--------------------------------
    def _news_shadow_ddl(self, conn) -> None:
        conn.executescript(
            "CREATE TABLE IF NOT EXISTS news_shadow ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " symbol TEXT NOT NULL, ticker TEXT, side TEXT NOT NULL,"
            " score REAL DEFAULT 0, sentiment INTEGER DEFAULT 0,"
            " trigger_ts REAL NOT NULL, entry_ref REAL, tp REAL, sl REAL,"
            " vol_ratio REAL, key_level REAL,"
            " status TEXT NOT NULL DEFAULT 'open',"
            " exit_ts REAL, exit_price REAL, ret_pct REAL, outcome TEXT,"
            " reason TEXT, equity REAL, notional REAL, created_at REAL);"
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_news_shadow_ts "
                     "ON news_shadow(trigger_ts)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_news_shadow_status "
                     "ON news_shadow(status)")

    def _news_shadow_score(self, symbol: str) -> tuple[float, int, str]:
        """取候选池里该标的的分数/情绪；没有候选时按最近新闻现算一个口径。"""
        with self._connect() as conn:
            try:
                row = conn.execute(
                    "SELECT score, reason FROM candidates WHERE symbol=?"
                    " ORDER BY updated_at DESC LIMIT 1", (symbol,)).fetchone()
            except sqlite3.OperationalError:
                row = None
        if row is not None:
            reason = str(row["reason"] or "")
            m = re.search(r"情绪\s*([+-]?\d+)", reason)
            senti = int(m.group(1)) if m else 0
            return round(float(row["score"] or 0), 2), senti, reason[:180]
        # 兜底：最近 80 条新闻里标题点名该标的的次数 + 情绪
        try:
            from .trading import us_ticker

            ticker = us_ticker(symbol)
        except Exception:  # noqa: BLE001
            ticker = symbol.removesuffix("USDT")
        kws = [ticker] + list(KEYWORDS.get(symbol) or [])
        mentions, senti_sum = 0, 0
        try:
            for item in self.news_recent(80):
                title = str(item.get("title") or "").lower()
                if any(k.lower() in title for k in kws):
                    mentions += 1
                    senti_sum += int(item.get("sentiment") or 0)
        except Exception:  # noqa: BLE001
            pass
        score = round(mentions * 2 + abs(senti_sum) / 2, 2)
        return score, senti_sum, f"新闻标题命中 {mentions} 次"

    def _news_shadow_equity(self) -> float:
        """虚拟权益：优先账户总保证金余额，取不到则用最近一次权益快照。"""
        try:
            acct = self.account()
            eq = float(acct.get("totalMarginBalance") or 0)
            if eq > 0:
                return eq
        except Exception:  # noqa: BLE001
            pass
        try:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT margin FROM equity_curve ORDER BY ts DESC LIMIT 1").fetchone()
            return float(row["margin"] or 0) if row else 0.0
        except Exception:  # noqa: BLE001
            return 0.0

    @staticmethod
    def _news_shadow_us_close(ts: float) -> float:
        """触发时刻之后最近一次美股常规收盘（ET 16:00）的 UTC 时间戳。"""
        try:
            from zoneinfo import ZoneInfo

            et = datetime.fromtimestamp(ts, timezone.utc).astimezone(ZoneInfo("America/New_York"))
        except Exception:  # noqa: BLE001
            et = datetime.fromtimestamp(ts, timezone.utc)
        close = et.replace(hour=16, minute=0, second=0, microsecond=0)
        if et >= close:
            close += timedelta(days=1)
        while close.weekday() >= 5:
            close += timedelta(days=1)
        return close.timestamp()

    def _news_shadow_insert(self, conn, rec: dict[str, Any]) -> int:
        cur = conn.execute(
            "INSERT INTO news_shadow(symbol,ticker,side,score,sentiment,trigger_ts,"
            "entry_ref,tp,sl,vol_ratio,key_level,status,exit_ts,exit_price,ret_pct,"
            "outcome,reason,equity,notional,created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (rec["symbol"], rec.get("ticker"), rec["side"], rec.get("score", 0),
             rec.get("sentiment", 0), rec["trigger_ts"], rec.get("entry_ref"),
             rec.get("tp"), rec.get("sl"), rec.get("vol_ratio"), rec.get("key_level"),
             rec.get("status", "open"), rec.get("exit_ts"), rec.get("exit_price"),
             rec.get("ret_pct"), rec.get("outcome"), rec.get("reason"),
             rec.get("equity"), rec.get("notional"), rec.get("created_at", time.time())),
        )
        return int(cur.lastrowid or 0)

    def _news_shadow_settle_row(self, row: dict[str, Any], now: float) -> bool:
        """按 tp/sl 先到者，或 1h/4h/当日收盘分档结算；只写本地表。"""
        trigger = float(row["trigger_ts"])
        entry = float(row.get("entry_ref") or 0)
        side = str(row.get("side") or "LONG").upper()
        tp = float(row.get("tp") or 0)
        sl = float(row.get("sl") or 0)
        if entry <= 0 or tp <= 0 or sl <= 0:
            return False
        close_ts = self._news_shadow_us_close(trigger)
        # 三档结算时点，先到先结：正常盘中 1h 先到，4h/收盘是停机后的兜底。
        deadline = min(trigger + 3600, trigger + 4 * 3600, close_ts)
        if deadline >= trigger + 4 * 3600:
            tier = "4h"
        elif deadline >= close_ts:
            tier = "收盘"
        else:
            tier = "1h"
        if now < trigger + 30:
            return False
        end = min(now, deadline)
        ks: list[list] = []
        try:
            ks = self._gw("GET", "/fapi/v1/klines", {
                "symbol": row["symbol"], "interval": "1m",
                "startTime": int(trigger * 1000), "endTime": int(end * 1000),
                "limit": 1000,
            }, signed=False) or []
        except Exception:  # noqa: BLE001
            ks = []
        deadline_ms = int(deadline * 1000)
        trigger_ms = int(trigger * 1000) - 60_000
        exit_ts = None
        exit_price = None
        reason = ""
        for k in ks:
            try:
                bar_open = int(k[0])
                if bar_open < trigger_ms or bar_open > deadline_ms:
                    continue
                high, low = float(k[2]), float(k[3])
            except (TypeError, ValueError, IndexError):
                continue
            if side == "LONG":
                hit_sl, hit_tp = low <= sl, high >= tp
            else:
                hit_sl, hit_tp = high >= sl, low <= tp
            if hit_sl and hit_tp:
                # 同一根 K 线无法判断先后，按不利方向（先打止损）保守记账。
                exit_price, reason = sl, "触及SL（同根先按止损保守记）"
            elif hit_sl:
                exit_price, reason = sl, "触及SL"
            elif hit_tp:
                exit_price, reason = tp, "触及TP"
            if exit_price is not None:
                exit_ts = bar_open / 1000.0
                break
        if exit_price is None:
            if now < deadline:
                return False
            if ks:
                in_range = [k for k in ks
                            if trigger_ms <= int(k[0]) <= deadline_ms]
                if in_range:
                    exit_price = float(in_range[-1][4])
                    exit_ts = deadline
            if exit_price is None:
                exit_price, exit_ts = entry, deadline
                reason = f"到期结算({tier})：无K线数据，按入场价记平"
            else:
                reason = f"到期结算({tier})"
        ret_pct = round((exit_price / entry - 1) * 100 * (1 if side == "LONG" else -1), 4)
        outcome = "win" if ret_pct > 0.05 else ("lose" if ret_pct < -0.05 else "flat")
        with self._connect() as conn:
            conn.execute(
                "UPDATE news_shadow SET status='settled', exit_ts=?, exit_price=?,"
                " ret_pct=?, outcome=?, reason=? WHERE id=? AND status='open'",
                (exit_ts, round(exit_price, 8), ret_pct, outcome,
                 (str(row.get("reason") or "") + "；" + reason)[:600], row["id"]),
            )
        return True

    def _news_shadow_settle(self, now: float | None = None) -> int:
        now = time.time() if now is None else now
        with self._connect() as conn:
            self._news_shadow_ddl(conn)
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM news_shadow WHERE status='open' ORDER BY trigger_ts")]
        done = 0
        for row in rows:
            try:
                if self._news_shadow_settle_row(row, now):
                    done += 1
            except Exception:  # noqa: BLE001
                continue
        return done

    def news_shadow_scan(self, now: float | None = None) -> dict[str, Any]:
        """触发检查：RTH + 新鲜报价 + 15m 放量 + 方向确认，全部满足才记一条。

        SHADOW_ONLY 恒为 True；这里只 INSERT 本地 SQLite，没有任何下单分支。
        """
        if not SHADOW_ONLY:   # pragma: no cover - 防御性开关，正常不会进入
            return {"triggered": 0, "settled": 0, "skipped": 0, "error": "shadow disabled"}
        from .trading import us_ticker  # 延迟导入，避免循环依赖
        now = time.time() if now is None else float(now)
        settled = self._news_shadow_settle(now)
        result = {"triggered": 0, "settled": settled, "skipped": 0, "checked": 0,
                  "ts": now, "session": self._us_session(datetime.fromtimestamp(now, timezone.utc))}
        # 休市不记录；但上面的结算照常跑（持仓可能跨到收盘后结算）。
        if result["session"] != "rth":
            result["reason"] = "非美股 RTH，不触发新 shadow"
            return result
        with self._connect() as conn:
            self._news_shadow_ddl(conn)
            symbols = [dict(r) for r in conn.execute(
                "SELECT symbol,sector,bias,enabled FROM symbols"
                " WHERE sector='新闻驱动' AND enabled=1 AND COALESCE(bias,0)<>0"
                " ORDER BY symbol")]
            recent = {r["symbol"]: float(r["trigger_ts"]) for r in conn.execute(
                "SELECT symbol, MAX(trigger_ts) AS trigger_ts FROM news_shadow"
                " WHERE status IN ('open','settled') AND trigger_ts > ? GROUP BY symbol",
                (now - NEWS_SHADOW_DEDUP_SECONDS,))}
        for sym in symbols:
            symbol = str(sym["symbol"])
            result["checked"] += 1
            if symbol in EXCLUDED_SYMBOLS:
                continue
            if now - recent.get(symbol, 0.0) < NEWS_SHADOW_DEDUP_SECONDS:
                continue
            bias = int(sym.get("bias") or 0)
            side = "LONG" if bias > 0 else "SHORT"
            try:
                close, raw = self._us_quote(symbol)
                age = raw.get("age_minutes")
                if close is None or age is None or float(age) > 15:
                    continue
                ks = self._klines(symbol, "15m", 40)
                if len(ks) < 22:
                    continue
                closes = [float(k[4]) for k in ks]
                highs = [float(k[2]) for k in ks]
                lows = [float(k[3]) for k in ks]
                vols = [float(k[7] or 0) for k in ks]
                base = sum(vols[-21:-1]) / 20.0
                vol_ratio = (vols[-1] / base) if base > 0 else 0.0
                if vol_ratio < NEWS_SHADOW_VOL_MULT:
                    continue
                last_close = closes[-1]
                prior = closes[-21:-1]
                level = max(prior) if side == "LONG" else min(prior)
                breakout = last_close > level if side == "LONG" else last_close < level
                vwap_num = sum(((highs[i] + lows[i] + closes[i]) / 3.0) * vols[i]
                               for i in range(len(ks) - 20, len(ks)))
                vwap_den = sum(vols[-20:])
                vwap = vwap_num / vwap_den if vwap_den > 0 else last_close
                vwap_ok = last_close > vwap if side == "LONG" else last_close < vwap
                if not breakout and not vwap_ok:
                    continue
                key_level = level if breakout else vwap
                score, senti, score_note = self._news_shadow_score(symbol)
                entry = round(last_close, 8)
                tp = round(entry * (1 + NEWS_SHADOW_TP_PCT / 100 if side == "LONG"
                                    else 1 - NEWS_SHADOW_TP_PCT / 100), 8)
                sl = round(entry * (1 - NEWS_SHADOW_SL_PCT / 100 if side == "LONG"
                                    else 1 + NEWS_SHADOW_SL_PCT / 100), 8)
                equity = self._news_shadow_equity()
                notional = round(equity * NEWS_SHADOW_NOTIONAL_PCT / 100, 2)
                with self._connect() as conn:
                    self._news_shadow_ddl(conn)
                    open_rows = conn.execute(
                        "SELECT COUNT(*) AS n, COALESCE(SUM(notional),0) AS used"
                        " FROM news_shadow WHERE status='open'").fetchone()
                    open_count = int(open_rows["n"] or 0)
                    used = float(open_rows["used"] or 0)
                    cap = equity * NEWS_SHADOW_TOTAL_PCT / 100
                    parts = [
                        f"RTH 报价年龄 {float(age):.1f}min",
                        f"15m量比 {vol_ratio:.2f}x≥{NEWS_SHADOW_VOL_MULT:.0f}x",
                        (f"突破20根最高收盘 {key_level:.4f}" if breakout
                         else f"上穿VWAP {key_level:.4f}") if side == "LONG"
                        else (f"跌破20根最低收盘 {key_level:.4f}" if breakout
                              else f"下穿VWAP {key_level:.4f}"),
                        f"评分 {score:.1f}/情绪 {senti:+d}",
                        score_note,
                        f"虚拟 notional {notional:.2f}U（权益 {equity:.2f}×"
                        f"{NEWS_SHADOW_NOTIONAL_PCT:.0f}%，杠杆{NEWS_SHADOW_LEVERAGE}）",
                    ]
                    skip_why = ""
                    if equity <= 0 or notional <= 0:
                        skip_why = "权益不可用，无法计算虚拟 notional"
                    elif open_count >= NEWS_SHADOW_MAX_OPEN:
                        skip_why = f"同时 open {open_count} 条已达上限 {NEWS_SHADOW_MAX_OPEN}"
                    elif used + notional > cap + 1e-9:
                        skip_why = (f"open 合计 {used + notional:.2f}U 超过权益×"
                                    f"{NEWS_SHADOW_TOTAL_PCT:.0f}%={cap:.2f}U")
                    rec = {
                        "symbol": symbol, "ticker": us_ticker(symbol),
                        "side": side, "score": score, "sentiment": senti,
                        "trigger_ts": now, "entry_ref": entry, "tp": tp, "sl": sl,
                        "vol_ratio": round(vol_ratio, 2),
                        "key_level": round(key_level, 8),
                        "status": "skipped" if skip_why else "open",
                        "reason": (f"跳过：{skip_why}；" if skip_why else "触发：")
                                  + "；".join(p for p in parts if p)[:560],
                        "equity": round(equity, 4), "notional": notional,
                        "created_at": now,
                    }
                    self._news_shadow_insert(conn, rec)
                if skip_why:
                    result["skipped"] += 1
                else:
                    result["triggered"] += 1
            except Exception:  # noqa: BLE001
                continue
        return result

    def news_shadow_report(self, limit: int = 20) -> dict[str, Any]:
        """给 /api/public/pnl 用的只读汇总：统计 + 最近明细 + 累计走势。"""
        with self._connect() as conn:
            self._news_shadow_ddl(conn)
            agg = conn.execute(
                "SELECT COUNT(*) AS total,"
                " SUM(CASE WHEN status='open' THEN 1 ELSE 0 END) AS open,"
                " SUM(CASE WHEN status='settled' THEN 1 ELSE 0 END) AS settled,"
                " SUM(CASE WHEN status='skipped' THEN 1 ELSE 0 END) AS skipped,"
                " SUM(CASE WHEN status='settled' AND outcome='win' THEN 1 ELSE 0 END) AS wins,"
                " AVG(CASE WHEN status='settled' THEN ret_pct END) AS avg_ret,"
                " SUM(CASE WHEN status='settled' THEN ret_pct ELSE 0 END) AS total_ret,"
                " MAX(COALESCE(exit_ts,trigger_ts)) AS updated"
                " FROM news_shadow").fetchone()
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM news_shadow ORDER BY trigger_ts DESC, id DESC LIMIT ?",
                (max(1, min(int(limit), 200)),))]
            curve_rows = [dict(r) for r in conn.execute(
                "SELECT trigger_ts,exit_ts,ret_pct,symbol,outcome FROM news_shadow"
                " WHERE status='settled' ORDER BY COALESCE(exit_ts,trigger_ts), id")]
        total = int(agg["total"] or 0)
        settled = int(agg["settled"] or 0)
        wins = int(agg["wins"] or 0)
        for r in rows:
            if r.get("status") == "open":
                try:
                    with self._connect() as conn:
                        snap = conn.execute(
                            "SELECT perp_last FROM snapshots WHERE symbol=?"
                            " ORDER BY ts DESC LIMIT 1", (r["symbol"],)).fetchone()
                    if snap and snap["perp_last"]:
                        mark = float(snap["perp_last"])
                        r["mark_price"] = round(mark, 8)
                        entry = float(r.get("entry_ref") or 0)
                        if entry > 0:
                            r["ret_pct_live"] = round(
                                (mark / entry - 1) * 100
                                * (1 if r.get("side") == "LONG" else -1), 4)
                except Exception:  # noqa: BLE001
                    pass
        curve, cum = [], 0.0
        for r in curve_rows:
            cum += float(r.get("ret_pct") or 0)
            curve.append({"ts": float(r.get("exit_ts") or r.get("trigger_ts") or 0),
                          "cum": round(cum, 4), "ret_pct": round(float(r.get("ret_pct") or 0), 4),
                          "symbol": r.get("symbol"), "outcome": r.get("outcome")})
        return {
            "total": total, "open": int(agg["open"] or 0), "settled": settled,
            "skipped": int(agg["skipped"] or 0),
            "win_rate": round(wins / settled * 100, 1) if settled else 0.0,
            "avg_ret_pct": round(float(agg["avg_ret"] or 0), 4) if settled else 0.0,
            "total_ret_pct": round(float(agg["total_ret"] or 0), 4) if settled else 0.0,
            "updated_at": float(agg["updated"] or time.time()),
            "curve": curve, "latest": rows,
        }

    # -- intraday strategy ---------------------------------------------
    def _klines(self, symbol: str, interval: str = "15m", limit: int = 60) -> list[list]:
        return self._gw("GET", "/fapi/v1/klines",
                        {"symbol": symbol, "interval": interval, "limit": limit}, signed=False)

    @staticmethod
    def _ema(values: list[float], period: int) -> float:
        k = 2 / (period + 1)
        out = values[0]
        for v in values[1:]:
            out = v * k + out * (1 - k)
        return out

    def intraday_candidates(self, account: dict[str, Any]) -> list[dict[str, Any]]:
        equity = float(account.get("totalMarginBalance") or 0) or 0.0
        notional = equity * self.POSITION_MULT if hasattr(self, "POSITION_MULT") else equity * 5
        # 兼容：模块级常量未必挂在实例上，缺失时用默认值，避免整条链路静默失败
        vol_min = getattr(self, "VOLUME_MIN", None) or 100_000_000.0
        filters = self._contract_filters()
        cards = self.context_cards()["cards"]
        out: list[dict[str, Any]] = []
        with self._connect() as conn:
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM symbols WHERE enabled=1 ORDER BY sector,symbol"
            )]
        # 并发预取：ticker 与 15m K 线先并行拉一遍，随后的循环直接命中缓存
        try:
            from concurrent.futures import ThreadPoolExecutor
            def _pre(sym: str) -> None:
                try:
                    self._gw("GET", "/fapi/v1/ticker/24hr", {"symbol": sym}, signed=False)
                    self._klines(sym)
                except Exception:  # noqa: BLE001
                    pass
            with ThreadPoolExecutor(max_workers=8, thread_name_prefix="intraday") as pool:
                list(pool.map(_pre, [r["symbol"] for r in rows]))
        except Exception:  # noqa: BLE001
            pass
        for row in rows:
            symbol = row["symbol"]
            try:
                ticker = self._gw("GET", "/fapi/v1/ticker/24hr", {"symbol": symbol}, signed=False)
                volume = float(ticker.get("quoteVolume") or 0)
                # 薄盘分级：这些标的允许以 1500 万成交额入场（数量减半、只允许 1 只）
                thin_min = 15_000_000.0
                if symbol in {"RKLBUSDT"}:
                    if volume < thin_min:
                        continue
                elif volume < vol_min:
                    continue
                ks = self._klines(symbol)
                closes = [float(k[4]) for k in ks]
                if len(closes) < 30:
                    continue
                fast = self._ema(closes[-30:], 9)
                slow = self._ema(closes[-60:] if len(closes) >= 60 else closes, 21)
                last = closes[-1]
                funding = float(self._gw("GET", "/fapi/v1/premiumIndex", {"symbol": symbol},
                                         signed=False).get("lastFundingRate") or 0) * 3 * 365 * 100
                trend = "LONG" if fast > slow and last > fast else ("SHORT" if fast < slow and last < fast else None)
                fund_side = "SHORT" if funding >= 30 else ("LONG" if funding <= -30 else None)
                side = fund_side or trend
                if not side:
                    with self._connect() as conn:
                        conn.execute(
                            "INSERT INTO signals(ts,symbol,sector,basis_pct,funding_apr,quote_volume,"
                            "bias,side,triggered,skip_reason) VALUES(?,?,?,?,?,?,?,?,?,?)",
                            (time.time(), symbol, row["sector"], None, funding, volume,
                             int(row.get("bias") or 0), "", 0,
                             f"intraday:无信号（现价{'<' if last < fast else '>'}EMA9、"
                             f"EMA9{'<' if fast < slow else '>'}EMA21、费率{funding:+.0f}%）"))
                    continue
                reason = "资金费率" if fund_side else "趋势"
                tp_pct = float(row.get("tp_pct") or 2.0)
                sl_pct = float(row.get("sl_pct") or 1.5)
                entry = last
                tp = round(entry * (1 + tp_pct / 100 if side == "LONG" else 1 - tp_pct / 100), 2)
                sl = round(entry * (1 - sl_pct / 100 if side == "LONG" else 1 + sl_pct / 100), 2)
                step = filters.get(symbol, {}).get("step", 0.01)
                qty = math.floor(notional / entry / step + 1e-9) * step if entry else 0
                with self._connect() as conn:
                    cur = conn.execute(
                        "INSERT INTO signals(ts,symbol,sector,basis_pct,funding_apr,quote_volume,bias,side,triggered,skip_reason)"
                        " VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (time.time(), symbol, row["sector"], None, funding, volume,
                         int(row.get("bias") or 0), side, 1, f"intraday:{reason}"),
                    )
                    signal_id = cur.lastrowid
                out.append({
                    "signal_id": signal_id, "symbol": symbol, "sector": row["sector"], "side": side,
                    "entry": entry, "qty": qty, "tp": tp, "sl": sl, "tp_pct": tp_pct, "sl_pct": sl_pct,
                    "basis": 0.0, "vol": volume, "funding": funding, "reason": reason,
                    "signal_kind": "intraday", "ctx": cards.get(symbol, {}),
                })
            except Exception as exc:  # noqa: BLE001
                out.append({"symbol": symbol, "error": str(exc)[:200]})
        out.sort(key=lambda r: -abs(r.get("funding") or 0))
        return [c for c in out if "error" not in c]


def shadow_selftest() -> int:
    """新闻驱动 shadow 的离线 dry-run：临时 SQLite + 伪造 15m/1m K 线。

    只写临时库，不碰 var/trading.db，不发任何交易请求。用于证明：
    1) 放量 + 突破触发与打分；2) tp/sl 结算；3) 两条风控上限（open 数 / 合计 notional）。
    """
    import json as _json
    import shutil
    import tempfile

    from .trading import TradingService

    tmp = pathlib.Path(tempfile.mkdtemp(prefix="news-shadow-selftest-"))
    checks: list[dict[str, Any]] = []

    def check(name: str, ok: bool, detail: Any = None) -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    try:
        svc = TradingService.__new__(TradingService)
        svc.var_dir = tmp
        svc.db_path = tmp / "trading.db"
        svc._lock = __import__("threading").RLock()
        svc._init_db()
        with svc._connect() as conn:
            svc._cand_ddl(conn)
            conn.execute(
                "INSERT OR REPLACE INTO symbols(symbol,sector,bias,enabled)"
                " VALUES('TESTUSDT', '新闻驱动', 1, 1)")
            for sym in ("TESTUSDT", "TEST2USDT", "TEST3USDT"):
                conn.execute(
                    "INSERT OR REPLACE INTO candidates(ticker,symbol,name,sector,side,score,"
                    "mentions,reason,status,created_at,updated_at)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (sym.removesuffix("USDT"), sym, sym, "新闻驱动", "LONG", 8.5, 3,
                     "新闻提及 3 次；情绪 +3；离线自检", "adopted", 0, 0))

        now = datetime(2026, 12, 4, 15, 0, tzinfo=timezone.utc).timestamp()
        entry = 103.0
        equity = {"v": 1000.0}
        bars: dict[tuple[str, str], list[list]] = {}

        def mk15(symbol: str) -> list[list]:
            out: list[list] = []
            t0 = int((now - 22 * 900) * 1000)
            for i in range(21):
                c = 100.0 + (i % 5) * 0.05
                out.append([t0 + i * 900_000, str(c), str(c + 0.2), str(c - 0.2),
                            str(c), "1000", 0, "1000000"])
            out.append([t0 + 21 * 900_000, "100.5", "103.2", "100.4", "103.0",
                        "3500", 0, "3500000"])
            return out

        def mk1m(symbol: str, hit: str) -> list[list]:
            out: list[list] = []
            for i in range(90):
                t = int(now * 1000 + i * 60_000)
                if hit == "tp":
                    c = entry * (1 + 0.002 * (i + 1))
                    h = entry * 1.021 if i == 5 else c * 1.0005
                    low = entry * 0.999
                elif hit == "sl":
                    c = entry * (1 - 0.002 * (i + 1))
                    low = entry * 0.984 if i == 5 else c * 0.9995
                    h = entry * 1.001
                else:
                    c = entry * (1 + 0.0001 * ((i % 3) - 1))
                    h, low = c * 1.0005, c * 0.9995
                out.append([t, str(c), str(h), str(low), str(c), "10", 0, "1000"])
            return out

        for sym in ("TESTUSDT", "TEST2USDT", "TEST3USDT"):
            bars[(sym, "15m")] = mk15(sym)
            bars[(sym, "1m")] = mk1m(sym, "tp")

        def fake_gw(method, path, params=None, signed=False, confirm=False):
            p = params or {}
            if path == "/fapi/v1/klines":
                return bars.get((p.get("symbol"), p.get("interval")), [])
            return {}

        svc._gw = fake_gw
        svc.account = lambda: {"totalMarginBalance": equity["v"]}
        svc._us_quote = lambda symbol: (entry, {"age_minutes": 2.0})
        svc._us_session = lambda now=None: "rth"

        # 1) 触发 + 打分
        res = svc.news_shadow_scan(now=now)
        with svc._connect() as conn:
            row = dict(conn.execute(
                "SELECT * FROM news_shadow WHERE symbol='TESTUSDT'"
                " ORDER BY id DESC LIMIT 1").fetchone())
        check("触发写入 open", row["status"] == "open", {"status": row["status"]})
        check("方向 LONG", row["side"] == "LONG", {"side": row["side"]})
        check("15m 放量 3.5x", abs(float(row["vol_ratio"]) - 3.5) < 0.01,
              {"vol_ratio": row["vol_ratio"]})
        check("打分 8.5 / 情绪 +3",
              float(row["score"]) == 8.5 and int(row["sentiment"]) == 3,
              {"score": row["score"], "sentiment": row["sentiment"]})
        check("虚拟 notional = 权益×2%", abs(float(row["notional"]) - 20.0) < 0.01,
              {"notional": row["notional"], "equity": row["equity"]})
        check("TP/SL 2%/1.5%",
              abs(float(row["tp"]) - entry * 1.02) < 1e-6
              and abs(float(row["sl"]) - entry * 0.985) < 1e-6,
              {"tp": row["tp"], "sl": row["sl"]})

        # 2) tp 结算
        svc._gw = fake_gw
        settled = svc._news_shadow_settle(now=now + 1200)
        with svc._connect() as conn:
            row = dict(conn.execute(
                "SELECT * FROM news_shadow WHERE symbol='TESTUSDT'").fetchone())
        check("tp 结算 settled", row["status"] == "settled",
              {"status": row["status"], "settled_n": settled})
        check("tp 出场价=入场×1.02", abs(float(row["exit_price"]) - entry * 1.02) < 1e-6,
              {"exit_price": row["exit_price"]})
        check("tp ret=+2.0% / win",
              abs(float(row["ret_pct"]) - 2.0) < 0.01 and row["outcome"] == "win",
              {"ret_pct": row["ret_pct"], "outcome": row["outcome"]})

        # 3) sl 结算
        with svc._connect() as conn:
            svc._news_shadow_ddl(conn)
            svc._news_shadow_insert(conn, {
                "symbol": "TEST2USDT", "ticker": "TEST2", "side": "LONG",
                "score": 8.5, "sentiment": 3, "trigger_ts": now,
                "entry_ref": entry, "tp": entry * 1.02, "sl": entry * 0.985,
                "vol_ratio": 3.5, "key_level": 100.2, "status": "open",
                "reason": "离线自检：sl 用例",
            })
        bars[("TEST2USDT", "1m")] = mk1m("TEST2USDT", "sl")
        svc._news_shadow_settle(now=now + 1200)
        with svc._connect() as conn:
            row2 = dict(conn.execute(
                "SELECT * FROM news_shadow WHERE symbol='TEST2USDT'").fetchone())
        check("sl 结算 ret=-1.5% / lose",
              row2["status"] == "settled" and row2["outcome"] == "lose"
              and abs(float(row2["ret_pct"]) + 1.5) < 0.01,
              {"status": row2["status"], "ret_pct": row2["ret_pct"],
               "outcome": row2["outcome"]})

        # 4) 风控：open 条数上限（2 条）
        with svc._connect() as conn:
            conn.execute("DELETE FROM news_shadow")
            for sym in ("TEST2USDT", "TEST3USDT"):
                conn.execute(
                    "INSERT OR REPLACE INTO symbols(symbol,sector,bias,enabled)"
                    " VALUES(?, '新闻驱动', 1, 1)", (sym,))
            for i in range(2):
                svc._news_shadow_insert(conn, {
                    "symbol": f"HOLD{i}USDT", "ticker": f"HOLD{i}", "side": "LONG",
                    "score": 1, "sentiment": 0, "trigger_ts": now,
                    "entry_ref": entry, "tp": entry * 1.02, "sl": entry * 0.985,
                    "vol_ratio": 3.5, "key_level": 100.2, "status": "open",
                    "notional": 20.0, "equity": 1000.0, "reason": "占位",
                })
        bars[("TEST3USDT", "1m")] = mk1m("TEST3USDT", "flat")
        svc.news_shadow_scan(now=now + 60)
        with svc._connect() as conn:
            row3 = dict(conn.execute(
                "SELECT * FROM news_shadow WHERE symbol='TEST3USDT'"
                " ORDER BY id DESC LIMIT 1").fetchone())
        check("open 数达 2 条记 skipped",
              row3["status"] == "skipped" and "上限" in str(row3["reason"]),
              {"status": row3["status"], "reason": row3["reason"][:120]})

        # 5) 风控：合计 notional ≤ 权益×5%
        with svc._connect() as conn:
            conn.execute("DELETE FROM news_shadow")
            svc._news_shadow_insert(conn, {
                "symbol": "HOLDXUSDT", "ticker": "HOLDX", "side": "LONG",
                "score": 1, "sentiment": 0, "trigger_ts": now,
                "entry_ref": entry, "tp": entry * 1.02, "sl": entry * 0.985,
                "vol_ratio": 3.5, "key_level": 100.2, "status": "open",
                "notional": 45.0, "equity": 1000.0, "reason": "占位",
            })
        svc.news_shadow_scan(now=now + 60)
        with svc._connect() as conn:
            cap_rows = [dict(r) for r in conn.execute(
                "SELECT symbol,status,reason FROM news_shadow WHERE status='skipped'")]
        cap_ok = any(r["symbol"] == "TEST3USDT" and "5%" in str(r["reason"])
                     for r in cap_rows)
        check("合计 notional 超 5% 记 skipped", cap_ok,
              {"skipped": [(r["symbol"], str(r["reason"])[:80]) for r in cap_rows]})

        check("SHADOW_ONLY 常量", SHADOW_ONLY is True, {"SHADOW_ONLY": SHADOW_ONLY})
        ok = all(c["ok"] for c in checks)
        print(_json.dumps({"ok": ok, "mode": "dry-run/temp-sqlite", "checks": checks},
                          ensure_ascii=False, indent=2))
        return 0 if ok else 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":  # 允许 `python -m ...` 之外的直接自检入口
    raise SystemExit(shadow_selftest())
