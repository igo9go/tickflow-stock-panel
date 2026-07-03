"""7x24 新闻快讯 — 拉取 + 存储 + AI 情绪标注 + 自选股关联提醒。

数据源 (非官方接口, 全部可降级, 失败静默跳过本轮):
  - 东方财富 7x24 快讯 (主)
  - 新浪财经 7x24 直播 (备)

设计:
  - 默认关闭 (preferences.news_feed_enabled), 用户在快讯页手动开启
  - 后台线程轮询 (90s), 一条一行追加 data/news/items.jsonl, 滚动清理
  - AI 情绪标注: 已配置 AI 时按批打分 (利好/中性/利空 + 强度 + 关联标的),
    未配置则跳过, 不影响快讯本身
  - 自选股关联: 用自选股名称/代码做文本匹配 (精确、量小), 命中且开启
    news_alert_watchlist 时走告警链路 (alerts.jsonl + SSE + 系统通知)
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
import time
from pathlib import Path

import httpx

logger = logging.getLogger(__name__)

POLL_INTERVAL = 90.0          # 轮询间隔 (秒)
MAX_ITEMS = 1000              # 存储上限 (条)
MAX_AGE_DAYS = 3              # 存储上限 (天)
SCORE_BATCH = 15              # 每轮最多送 AI 打分的条数
ALERT_COOLDOWN = 1800         # 同一自选股新闻提醒冷却 (秒)

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

SENTIMENTS = {"pos", "neu", "neg"}


def _news_path(data_dir: Path) -> Path:
    p = data_dir / "news" / "items.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


# ================================================================
# 数据源拉取 (纯函数, 失败返回 [])
# ================================================================

def _fetch_eastmoney() -> list[dict]:
    """东方财富 7x24 快讯。非官方接口, 结构变更时静默降级。"""
    url = (
        "https://np-listapi.eastmoney.com/comm/web/getFastNewsList"
        f"?client=web&biz=web_724&fastColumn=102&sortEnd=&pageSize=50&req_trace={int(time.time() * 1000)}"
    )
    try:
        resp = httpx.get(url, headers={"User-Agent": _UA}, timeout=10.0)
        data = resp.json()
        raw = (((data or {}).get("data") or {}).get("fastNewsList")) or []
    except Exception as e:  # noqa: BLE001
        logger.debug("东财快讯拉取失败: %s", e)
        return []
    out = []
    for it in raw:
        try:
            code = str(it.get("code") or "")
            show_time = str(it.get("showTime") or "")  # "2026-07-03 09:31:05"
            ts = int(time.mktime(time.strptime(show_time, "%Y-%m-%d %H:%M:%S")) * 1000) if show_time else 0
            title = (it.get("title") or "").strip()
            summary = (it.get("summary") or "").strip()
            if not (title or summary):
                continue
            out.append({
                "id": f"em_{code}",
                "ts": ts,
                "title": title or summary[:60],
                "content": summary,
                "source": "eastmoney",
            })
        except Exception:  # noqa: BLE001
            continue
    return out


def _fetch_sina() -> list[dict]:
    """新浪财经 7x24。非官方接口, 备用源。"""
    url = (
        "https://zhibo.sina.com.cn/api/zhibo/feed"
        "?page=1&page_size=50&zhibo_id=152&tag_id=0&dire=f&dpc=1"
    )
    try:
        resp = httpx.get(url, headers={"User-Agent": _UA}, timeout=10.0)
        data = resp.json()
        raw = ((((data or {}).get("result") or {}).get("data") or {}).get("feed") or {}).get("list") or []
    except Exception as e:  # noqa: BLE001
        logger.debug("新浪快讯拉取失败: %s", e)
        return []
    out = []
    for it in raw:
        try:
            rid = str(it.get("id") or "")
            create_time = str(it.get("create_time") or "")  # "2026-07-03 09:31:05"
            ts = int(time.mktime(time.strptime(create_time, "%Y-%m-%d %H:%M:%S")) * 1000) if create_time else 0
            text = re.sub(r"<[^>]+>", "", str(it.get("rich_text") or "")).strip()
            if not text:
                continue
            # 新浪快讯常见格式:【标题】正文
            m = re.match(r"^【([^】]+)】(.*)$", text, re.S)
            title, content = (m.group(1), m.group(2).strip()) if m else (text[:60], text)
            out.append({
                "id": f"sina_{rid}",
                "ts": ts,
                "title": title,
                "content": content,
                "source": "sina",
            })
        except Exception:  # noqa: BLE001
            continue
    return out


_FETCHERS = (_fetch_eastmoney, _fetch_sina)


# ================================================================
# AI 情绪标注
# ================================================================

_SCORE_PROMPT = """你是A股新闻分析师。对下面每条快讯做情绪判断,输出 JSON 数组,不要输出其他内容。
每个元素: {"id": "原样返回的id", "s": "pos|neu|neg", "strength": 1-3, "tags": ["关联板块或个股名, 最多3个"]}
判断口径: pos=对A股相关标的利好, neg=利空, neu=中性/无关。strength: 1=弱 2=中 3=强。

快讯列表:
"""


async def _score_batch_async(items: list[dict]) -> dict[str, dict]:
    """AI 批量打分, 返回 {id: {sentiment, strength, tags}}。失败返回 {}。"""
    from app.services.ai_provider import generate_ai_text

    lines = [
        json.dumps(
            {"id": it["id"], "text": f"{it.get('title', '')} {it.get('content', '')}"[:200]},
            ensure_ascii=False,
        )
        for it in items
    ]
    prompt = _SCORE_PROMPT + "\n".join(lines)
    try:
        text = await generate_ai_text(
            [{"role": "user", "content": prompt}],
            temperature=0.1, max_tokens=2000, timeout=90.0,
        )
    except Exception as e:  # noqa: BLE001
        logger.debug("新闻 AI 打分失败: %s", e)
        return {}

    # 容错解析: 剥 code fence, 找第一个 [ 到最后一个 ]
    try:
        raw = text.strip()
        if "```" in raw:
            raw = raw.split("```")[1]
            raw = raw.removeprefix("json").strip()
        start, end = raw.find("["), raw.rfind("]")
        if start < 0 or end <= start:
            return {}
        arr = json.loads(raw[start:end + 1])
    except Exception as e:  # noqa: BLE001
        logger.debug("新闻 AI 打分结果解析失败: %s", e)
        return {}

    out: dict[str, dict] = {}
    for r in arr if isinstance(arr, list) else []:
        if not isinstance(r, dict):
            continue
        rid = str(r.get("id") or "")
        s = str(r.get("s") or "").lower()
        if not rid or s not in SENTIMENTS:
            continue
        try:
            strength = max(1, min(3, int(r.get("strength") or 1)))
        except (TypeError, ValueError):
            strength = 1
        tags = [str(t)[:20] for t in (r.get("tags") or [])[:3] if t]
        out[rid] = {"sentiment": s, "strength": strength, "tags": tags}
    return out


# ================================================================
# 服务
# ================================================================

class NewsFeedService:
    """7x24 快讯服务 — 单例, lifespan 装配。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running = False
        self._thread: threading.Thread | None = None
        self._repo = None
        self._quote_service = None
        self._known_ids: set[str] = set()
        # 自选股新闻提醒冷却: symbol → 上次提醒时间戳(秒)
        self._alert_last: dict[str, float] = {}
        self._last_fetch_ms: float = 0.0
        self._last_error: str = ""

    # ── 装配 ─────────────────────────────────────────────
    def set_repo(self, repo) -> None:
        self._repo = repo

    def set_quote_service(self, qs) -> None:
        """注入 QuoteService — 复用其 SSE 订阅广播推自选股新闻告警。"""
        self._quote_service = qs

    def _data_dir(self) -> Path:
        from app.config import settings
        return Path(settings.data_dir)

    # ── 生命周期 ─────────────────────────────────────────
    def boot_check(self) -> None:
        from app.services import preferences
        if preferences.load().get("news_feed_enabled"):
            self.start()

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._known_ids = {it["id"] for it in self.list_items(limit=MAX_ITEMS)}
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        logger.info("新闻快讯服务已启动 (间隔 %.0fs)", POLL_INTERVAL)

    def stop(self) -> None:
        self._running = False
        if self._thread:
            self._thread.join(timeout=5)
            self._thread = None
        logger.info("新闻快讯服务已停止")

    @property
    def running(self) -> bool:
        return self._running

    def status(self) -> dict:
        from app.services import preferences
        from app.services.ai_provider import ai_configured
        prefs = preferences.load()
        return {
            "enabled": bool(prefs.get("news_feed_enabled")),
            "running": self._running,
            "alert_watchlist": bool(prefs.get("news_alert_watchlist")),
            "ai_enabled": ai_configured(),
            "last_fetch_ms": round(self._last_fetch_ms) or None,
            "last_error": self._last_error or None,
        }

    def _loop(self) -> None:
        while self._running:
            try:
                self.fetch_once()
            except Exception as e:  # noqa: BLE001
                logger.warning("新闻轮询异常: %s", e)
            waited = 0.0
            while self._running and waited < POLL_INTERVAL:
                time.sleep(0.5)
                waited += 0.5

    # ── 拉取主流程 ───────────────────────────────────────
    def fetch_once(self) -> int:
        """拉取一轮 → 去重 → 匹配自选 → 落盘 → AI 打分 → 提醒。返回新增条数。"""
        items: list[dict] = []
        for fetch in _FETCHERS:
            got = fetch()
            if got:
                items = got
                break  # 主源成功即用, 备源只在主源空时尝试
        self._last_fetch_ms = time.time() * 1000
        if not items:
            self._last_error = "所有快讯源均无数据"
            return 0
        self._last_error = ""

        with self._lock:
            fresh = [it for it in items if it["id"] not in self._known_ids]
            if not fresh:
                return 0
            self._known_ids.update(it["id"] for it in fresh)

        # 自选股关联匹配
        watch_names = self._watchlist_names()
        for it in fresh:
            text = f"{it.get('title', '')}{it.get('content', '')}"
            matched = [sym for sym, name in watch_names.items() if name and name in text]
            if matched:
                it["matched_symbols"] = matched

        # AI 打分 (未配置/失败都不阻断)
        try:
            from app.services.ai_provider import ai_configured
            if ai_configured() and fresh:
                scores = asyncio.run(_score_batch_async(fresh[:SCORE_BATCH]))
                for it in fresh:
                    sc = scores.get(it["id"])
                    if sc:
                        it.update(sc)
        except Exception as e:  # noqa: BLE001
            logger.debug("新闻打分跳过: %s", e)

        self._append(fresh)
        self._maybe_alert_watchlist(fresh, watch_names)
        logger.info("快讯更新: +%d 条", len(fresh))
        return len(fresh)

    def _watchlist_names(self) -> dict[str, str]:
        """自选股 symbol → 名称 (用于文本匹配)。失败返回空。"""
        try:
            from app.services import watchlist as watchlist_svc
            rows = watchlist_svc.list_symbols()
            symbols = [str((r or {}).get("symbol") or "").upper() for r in rows]
            symbols = [s for s in symbols if s]
            if not symbols or self._repo is None:
                return {}
            inst = self._repo.get_instruments()
            if inst is None or inst.is_empty() or "name" not in inst.columns:
                return {}
            name_map = {
                r["symbol"]: str(r["name"] or "")
                for r in inst.select(["symbol", "name"]).iter_rows(named=True)
            }
            return {s: name_map.get(s, "") for s in symbols}
        except Exception as e:  # noqa: BLE001
            logger.debug("自选名称加载失败: %s", e)
            return {}

    # ── 存储 ─────────────────────────────────────────────
    def _append(self, items: list[dict]) -> None:
        p = _news_path(self._data_dir())
        with self._lock:
            with p.open("a", encoding="utf-8") as f:
                for it in items:
                    f.write(json.dumps(it, ensure_ascii=False) + "\n")
            self._prune_locked(p)

    def _prune_locked(self, p: Path) -> None:
        """保留近 MAX_AGE_DAYS 天 + MAX_ITEMS 条 (持锁调用)。"""
        cutoff = (time.time() - MAX_AGE_DAYS * 86400) * 1000
        try:
            kept = []
            with p.open("r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        it = json.loads(line)
                    except Exception:  # noqa: BLE001
                        continue
                    if it.get("ts", 0) >= cutoff:
                        kept.append(it)
            if len(kept) > MAX_ITEMS:
                kept.sort(key=lambda x: x.get("ts", 0))
                kept = kept[-MAX_ITEMS:]
            tmp = p.with_name(p.name + ".tmp")
            with tmp.open("w", encoding="utf-8") as f:
                for it in kept:
                    f.write(json.dumps(it, ensure_ascii=False) + "\n")
            tmp.replace(p)
        except Exception as e:  # noqa: BLE001
            logger.warning("新闻清理失败: %s", e)

    def list_items(self, limit: int = 100, sentiment: str | None = None,
                   watchlist_only: bool = False) -> list[dict]:
        """读取快讯 (时间倒序)。"""
        p = _news_path(self._data_dir())
        if not p.exists():
            return []
        out: list[dict] = []
        try:
            with self._lock, p.open("r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        it = json.loads(line)
                    except Exception:  # noqa: BLE001
                        continue
                    if sentiment and it.get("sentiment") != sentiment:
                        continue
                    if watchlist_only and not it.get("matched_symbols"):
                        continue
                    out.append(it)
        except Exception as e:  # noqa: BLE001
            logger.warning("新闻读取失败: %s", e)
            return []
        out.sort(key=lambda x: x.get("ts", 0), reverse=True)
        return out[:limit]

    # ── 自选股新闻提醒 ───────────────────────────────────
    def _maybe_alert_watchlist(self, fresh: list[dict], watch_names: dict[str, str]) -> None:
        from app.services import preferences
        if not preferences.load().get("news_alert_watchlist"):
            return
        now = time.time()
        events: list[dict] = []
        for it in fresh:
            for sym in it.get("matched_symbols") or []:
                last = self._alert_last.get(sym)
                if last is not None and now - last < ALERT_COOLDOWN:
                    continue
                self._alert_last[sym] = now
                senti = it.get("sentiment")
                senti_label = {"pos": "利好", "neg": "利空", "neu": ""}.get(senti or "", "")
                events.append({
                    "ts": int(now * 1000),
                    "rule_id": "news_watchlist",
                    "rule_name": "自选股新闻",
                    "source": "news",
                    "type": senti or "news",
                    "symbol": sym,
                    "name": watch_names.get(sym) or sym,
                    "message": f"{senti_label + ' · ' if senti_label else ''}{it.get('title', '')}"[:120],
                    "price": None,
                    "change_pct": None,
                    "signals": [],
                    "severity": "warn" if senti == "neg" else "info",
                    "conditions": [],
                    "logic": "and",
                })
        if not events:
            return
        try:
            from app.services import alert_store
            alert_store.append_many(self._data_dir(), events)
        except Exception as e:  # noqa: BLE001
            logger.warning("新闻告警落盘失败: %s", e)
        qs = self._quote_service
        if qs is not None:
            try:
                qs._broadcast_alerts(events)
            except Exception as e:  # noqa: BLE001
                logger.debug("新闻告警 SSE 广播失败: %s", e)


# 进程级单例
news_service = NewsFeedService()
