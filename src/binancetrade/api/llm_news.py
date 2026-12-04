"""LLM 新闻方向判定（利好/利空 + 命中标的）。

设计约束
- 只做「二次判定」，规则打分 score_text 仍是主链路；本模块异常绝不抛回主流程。
- 后台单线程队列 + 批量请求，不阻塞新闻同步。
- 结果只写 news 表的 llm_* 字段，不参与下单决策（需下游显式读取才生效）。
- 标的必须落在白名单内，防模型乱给票。

配置 var/llm_news.json
    {"enable": true, "min_importance": 1, "batch": 10, "per_cycle": 20,
     "model": "deepseek-chat", "api_base": "https://api.deepseek.com/v1"}

Key 读取顺序：env BINANCETRADE_LLM_KEY > env DEEPSEEK_API_KEY > var/llm_key.txt
"""

from __future__ import annotations

import json
import os
import pathlib
import queue
import sqlite3
import threading
import time
import urllib.request
from typing import Any, Iterable

VAR_DIR = pathlib.Path("/home/ubuntu/binancetrade/var")
CONFIG_PATH = VAR_DIR / "llm_news.json"
KEY_PATH = VAR_DIR / "llm_key.txt"
LOG_PATH = VAR_DIR / "llm_news.log"

DEFAULT_CFG: dict[str, Any] = {
    "enable": True,
    "min_importance": 1,
    "batch": 10,
    "per_cycle": 20,
    "model": "deepseek-chat",
    "api_base": "https://api.deepseek.com/v1",
    "timeout": 60,
}

_STATE: dict[str, Any] = {"thread": None, "q": None, "lock": threading.Lock(),
                          "last_error": None, "last_run": None, "count": 0}

SCHEMA_COLUMNS = {
    "llm_senti": "INTEGER",
    "llm_symbols": "TEXT",
    "llm_reason": "TEXT",
    "llm_conf": "REAL",
    "llm_ts": "REAL",
}


def _log(msg: str) -> None:
    try:
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n"
        with open(LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(line)
        if LOG_PATH.stat().st_size > 512 * 1024:
            lines = LOG_PATH.read_text(encoding="utf-8", errors="replace").splitlines()[-800:]
            LOG_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def load_config() -> dict[str, Any]:
    cfg = dict(DEFAULT_CFG)
    try:
        raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            cfg.update({k: v for k, v in raw.items() if k in DEFAULT_CFG})
    except Exception:  # noqa: BLE001
        pass
    return cfg


def _api_key() -> str:
    for env in ("BINANCETRADE_LLM_KEY", "DEEPSEEK_API_KEY"):
        val = (os.environ.get(env) or "").strip()
        if val:
            return val
    try:
        return KEY_PATH.read_text(encoding="utf-8").strip()
    except Exception:  # noqa: BLE001
        return ""


def ensure_columns(db_path: str) -> None:
    with sqlite3.connect(db_path, timeout=20) as conn:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(news)")}
        if not cols:
            return
        for name, typ in SCHEMA_COLUMNS.items():
            if name not in cols:
                try:
                    conn.execute(f"ALTER TABLE news ADD COLUMN {name} {typ}")
                except sqlite3.OperationalError:
                    pass


PROMPT_HEAD = """你是美股/AI 产业链的新闻交易分析师。下面是若干条中文财经新闻标题，判断每条对股价的方向影响。

要求：
1. senti 是该新闻整体的利好利空强度：-2 强烈利空、-1 温和利空、0 中性或不确定、1 温和利好、2 强烈利好。
2. dirs 只填这条新闻直接指向的标的，从给定标的列表里选，禁止自创代码；没有明确指向就留空数组。
3. 单条标的的方向也是 -2..2。供应链传闻、订单、产能、监管、财报等按对该公司的影响判断。
4. 纯宏观（利率/汇率/大盘）但会传导到具体标的时，可以填 dirs，但 conf 要相应降低。
5. 标题里出现「否认/辟谣/澄清/撤销/结束调查」等，方向按澄清后的结果判断，不要被负面词带偏。
6. conf 为 0-1 的把握度；拿不准就给 0 和低 conf。why 不超过 20 个汉字。
7. 纯国内 A 股、商品、债券、汇率、政策文件类新闻，除非标题明确点名美股公司或其算力/芯片供应链，否则 dirs 留空；确实只是情绪传导的，conf 不得高于 0.4。
8. 只输出 JSON，格式：
{"items":[{"i":0,"senti":1,"dirs":[{"sym":"NVDAUSDT","senti":2}],"conf":0.8,"why":"数据中心订单超预期"}]}
"""


def _call_model(cfg: dict[str, Any], key: str, titles: list[str], allowed: list[str]) -> list[dict[str, Any]]:
    allowed_txt = "标的列表：" + ", ".join(allowed)
    lines = "\n".join(f"{i}. {t}" for i, t in enumerate(titles))
    payload = {
        "model": cfg.get("model") or "deepseek-chat",
        "messages": [
            {"role": "system", "content": PROMPT_HEAD},
            {"role": "user", "content": f"{allowed_txt}\n\n新闻标题：\n{lines}\n\n请输出 json。"},
        ],
        "temperature": 0,
        "max_tokens": 1200,
        "response_format": {"type": "json_object"},
    }
    base = (cfg.get("api_base") or DEFAULT_CFG["api_base"]).rstrip("/")
    req = urllib.request.Request(
        base + "/chat/completions",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=int(cfg.get("timeout") or 60)) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    text = body["choices"][0]["message"]["content"].strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text[text.find("{"):]
    data = json.loads(text)
    items = data.get("items")
    return items if isinstance(items, list) else []


def _clamp_int(v: Any) -> int:
    try:
        return max(-2, min(2, int(round(float(v)))))
    except Exception:  # noqa: BLE001
        return 0


def _normalize(raw: list[dict[str, Any]], count: int, allowed: set[str]) -> dict[int, dict[str, Any]]:
    out: dict[int, dict[str, Any]] = {}
    for it in raw:
        try:
            idx = int(it.get("i"))
        except Exception:  # noqa: BLE001
            continue
        if idx < 0 or idx >= count:
            continue
        dirs = []
        for d in it.get("dirs") or []:
            if not isinstance(d, dict):
                continue
            sym = str(d.get("sym") or "").strip().upper()
            if sym in allowed:
                dirs.append((sym, _clamp_int(d.get("senti"))))
        try:
            conf = float(it.get("conf"))
        except Exception:  # noqa: BLE001
            conf = 0.0
        out[idx] = {
            "senti": _clamp_int(it.get("senti")),
            "dirs": dirs,
            "conf": max(0.0, min(1.0, conf)),
            "why": str(it.get("why") or "")[:60],
        }
    return out


def _write_results(db_path: str, rows: list[tuple[Any, ...]]) -> None:
    if not rows:
        return
    ensure_columns(db_path)
    with sqlite3.connect(db_path, timeout=30) as conn:
        conn.executemany(
            "UPDATE news SET llm_senti=?, llm_symbols=?, llm_reason=?, llm_conf=?, llm_ts=?"
            " WHERE id=?",
            rows,
        )


def _worker(db_path: str, allowed: Iterable[str], q: "queue.Queue") -> None:
    allowed_set = {s.upper() for s in allowed}
    while True:
        task = q.get()
        if task is None:
            q.task_done()
            return
        try:
            cfg = load_config()
            if not cfg.get("enable"):
                q.task_done()
                continue
            key = _api_key()
            if not key:
                _log("skip: no api key")
                q.task_done()
                continue
            batch_size = max(1, int(cfg.get("batch") or 10))
            pending = [t for t in task if t]
            for start in range(0, len(pending), batch_size):
                chunk = pending[start:start + batch_size]
                titles = [c["title"] for c in chunk]
                try:
                    raw = _call_model(cfg, key, titles, sorted(allowed_set))
                except Exception as exc:  # noqa: BLE001
                    _STATE["last_error"] = f"{type(exc).__name__}: {exc}"[:300]
                    _log(f"call failed: {_STATE['last_error']}")
                    continue
                norm = _normalize(raw, len(chunk), allowed_set)
                now = time.time()
                rows = []
                for i, cell in enumerate(chunk):
                    res = norm.get(i)
                    if not res:
                        continue
                    syms = ",".join(f"{s}:{v:+d}" for s, v in res["dirs"])
                    rows.append((res["senti"], syms, res["why"], res["conf"], now, cell["id"]))
                try:
                    _write_results(db_path, rows)
                    with _STATE["lock"]:
                        _STATE["count"] = int(_STATE["count"]) + len(rows)
                        _STATE["last_run"] = now
                    _log(f"batch={len(chunk)} answered={len(norm)} written={len(rows)}")
                except Exception as exc:  # noqa: BLE001
                    _log(f"write failed: {type(exc).__name__}: {exc}")
                time.sleep(1.0)
        except Exception as exc:  # noqa: BLE001
            _log(f"worker error: {type(exc).__name__}: {exc}")
        finally:
            try:
                q.task_done()
            except Exception:  # noqa: BLE001
                pass


def enqueue(db_path: str, allowed: Iterable[str], items: list[dict[str, Any]]) -> int:
    """把新入库新闻丢给后台线程；任何异常都被吞掉，不影响新闻同步。"""
    try:
        cfg = load_config()
        if not cfg.get("enable") or not items:
            return 0
        need = []
        for it in items:
            if str(it.get("kind") or "live") == "live" and int(it.get("importance") or 0) < int(cfg.get("min_importance") or 0):
                continue
            need.append({"id": it["id"], "title": str(it.get("title") or "")[:400]})
        if not need:
            return 0
        need = need[: int(cfg.get("per_cycle") or 20)]
        with _STATE["lock"]:
            if _STATE["q"] is None:
                _STATE["q"] = queue.Queue()
            if not (_STATE["thread"] and _STATE["thread"].is_alive()):
                t = threading.Thread(target=_worker, args=(db_path, list(allowed), _STATE["q"]),
                                     name="llm-news", daemon=True)
                t.start()
                _STATE["thread"] = t
            _STATE["q"].put(need)
        return len(need)
    except Exception as exc:  # noqa: BLE001
        _log(f"enqueue error: {type(exc).__name__}: {exc}")
        return 0


def status() -> dict[str, Any]:
    return {
        "config": load_config(),
        "key_present": bool(_api_key()),
        "thread_alive": bool(_STATE["thread"] and _STATE["thread"].is_alive()),
        "queued_written": _STATE["count"],
        "last_run": _STATE["last_run"],
        "last_error": _STATE["last_error"],
    }


def backfill(db_path: str, allowed: Iterable[str], limit: int = 40, hours: int = 48) -> int:
    """给已经入库、还没判过的新闻补跑（手动触发用）。"""
    ensure_columns(db_path)
    limit = max(1, min(200, int(limit)))
    with sqlite3.connect(db_path, timeout=20) as conn:
        rows = conn.execute(
            "SELECT id, title, kind, importance FROM news"
            " WHERE llm_ts IS NULL AND ts > ? AND dup_of IS NULL"
            " ORDER BY ts DESC LIMIT ?",
            (time.time() - int(hours) * 3600, limit),
        ).fetchall()
    items = [{"id": r[0], "title": r[1], "kind": r[2], "importance": r[3]} for r in rows]
    if items:
        return enqueue(db_path, allowed, items)
    return 0


def recent(db_path: str, limit: int = 30) -> list[dict[str, Any]]:
    ensure_columns(db_path)
    with sqlite3.connect(db_path, timeout=20) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT id, ts, title, symbols, sentiment, importance,"
            " llm_senti, llm_symbols, llm_reason, llm_conf, llm_ts"
            " FROM news WHERE dup_of IS NULL ORDER BY ts DESC LIMIT ?",
            (max(1, min(200, int(limit))),),
        ).fetchall()
    return [dict(r) for r in rows]
