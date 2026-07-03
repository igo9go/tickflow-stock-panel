"""全球市场行情 (美/日/韩/港 指数 + A50 期货) — 展示用, 不进 A股数据管道。

数据源: 新浪财经国际行情接口 (非官方, 国内直连, GBK 编码, 需 Referer)。
设计:
  - 按需拉取 + 60s 内存缓存 (API 调用触发, 无后台线程)
  - 失败返回上次缓存 (stale=true), 从未成功则空列表
  - 交易日历/时区各市场不同, 只展示现价与涨跌幅, 不做任何衍生计算

隔夜外盘 (尤其 A50 期货) 是 A股开盘情绪的直接参考 — 这是本模块存在的意义。
"""
from __future__ import annotations

import logging
import re
import threading
import time

import httpx

logger = logging.getLogger(__name__)

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_REFERER = "https://finance.sina.com.cn"
_CACHE_TTL = 60.0

# 展示的指数清单 (region: us=美股, asia=亚太, cn=中国相关)
# ⚠️ 代码选择有讲究: int_dji/int_nasdaq/int_sp500/int_nikkei 是**冻结的旧数据**
#    (实测落后真实值 10%+), 美股必须用 gb_ 系列, 日经用 znb_NKY;
#    int_hangseng 与 rt_hkHSI 实测一致 (活数据), 可用。
INDEX_DEFS: list[dict] = [
    {"code": "dji",      "sina": "gb_dji",       "name": "道琼斯",     "region": "us"},
    {"code": "nasdaq",   "sina": "gb_ixic",      "name": "纳斯达克",   "region": "us"},
    {"code": "sp500",    "sina": "gb_inx",       "name": "标普500",    "region": "us"},
    {"code": "nikkei",   "sina": "znb_NKY",      "name": "日经225",    "region": "asia"},
    {"code": "kospi",    "sina": "znb_KOSPI",    "name": "韩国KOSPI",  "region": "asia"},
    {"code": "hangseng", "sina": "int_hangseng", "name": "恒生指数",   "region": "cn"},
    # A50 期货 (新加坡, 接近 24h 交易) — A股盘前情绪最直接的参考
    {"code": "a50",      "sina": "hf_CHA50CFD",  "name": "富时A50期货", "region": "cn"},
]

_lock = threading.Lock()
_cache: dict | None = None          # 上次成功结果
_cache_at: float = 0.0              # monotonic

_LINE_RE = re.compile(r'hq_str_([A-Za-z0-9_]+)="([^"]*)"')


def _parse_int_fields(fields: list[str]) -> tuple[float | None, float | None, float | None]:
    """int_/znb_ 系列: 名称,现价,涨跌额,涨跌幅(%)。返回 (price, change_amount, change_pct小数)。"""
    try:
        price = float(fields[1])
        amount = float(fields[2])
        pct = float(fields[3]) / 100
        return price, amount, pct
    except (IndexError, ValueError):
        return None, None, None


def _parse_gb_fields(fields: list[str]) -> tuple[float | None, float | None, float | None]:
    """gb_ 系列 (美股实时): 名称,现价,涨跌幅(%),时间,涨跌额,开盘,...。

    注意与 int_ 的字段顺序不同: [2] 是涨跌幅, [4] 才是涨跌额。
    """
    try:
        price = float(fields[1])
        pct = float(fields[2]) / 100
        amount = float(fields[4])
        return price, amount, pct
    except (IndexError, ValueError):
        return None, None, None


def _parse_hf_fields(fields: list[str]) -> tuple[float | None, float | None, float | None]:
    """hf_ 系列 (外盘期货): f0=现价, f7=昨结算。涨跌从昨结算推算。"""
    try:
        price = float(fields[0])
        prev = float(fields[7])
        if prev <= 0:
            return price, None, None
        return price, price - prev, price / prev - 1
    except (IndexError, ValueError):
        return None, None, None


def _fetch() -> list[dict]:
    """拉取一轮全球行情。任何解析失败的条目跳过。"""
    codes = ",".join(d["sina"] for d in INDEX_DEFS)
    url = f"https://hq.sinajs.cn/list={codes}"
    resp = httpx.get(
        url,
        headers={"User-Agent": _UA, "Referer": _REFERER},
        timeout=10.0,
    )
    text = resp.content.decode("gbk", errors="replace")
    values: dict[str, list[str]] = {}
    for m in _LINE_RE.finditer(text):
        values[m.group(1)] = m.group(2).split(",")

    rows: list[dict] = []
    for d in INDEX_DEFS:
        fields = values.get(d["sina"])
        if not fields or len(fields) < 2:
            continue
        if d["sina"].startswith("hf_"):
            price, amount, pct = _parse_hf_fields(fields)
        elif d["sina"].startswith("gb_"):
            price, amount, pct = _parse_gb_fields(fields)
        else:
            price, amount, pct = _parse_int_fields(fields)
        if price is None:
            continue
        rows.append({
            "code": d["code"],
            "name": d["name"],
            "region": d["region"],
            "price": price,
            "change_amount": amount,
            "change_pct": pct,   # 小数 (0.012 = +1.2%)
        })
    return rows


def get_world_quotes(force: bool = False) -> dict:
    """返回全球行情 (60s 缓存)。失败时回退上次成功结果 (stale=true)。"""
    global _cache, _cache_at
    now = time.monotonic()
    with _lock:
        if not force and _cache is not None and now - _cache_at < _CACHE_TTL:
            return _cache

    try:
        rows = _fetch()
        error = None if rows else "接口返回为空"
    except Exception as e:  # noqa: BLE001
        logger.debug("全球行情拉取失败: %s", e)
        rows, error = [], str(e)[:120]

    with _lock:
        if rows:
            _cache = {
                "rows": rows,
                "updated_at": int(time.time() * 1000),
                "stale": False,
                "error": None,
            }
            _cache_at = now
            return _cache
        # 失败: 有旧缓存则标记 stale 返回, 否则空结果
        if _cache is not None:
            stale = {**_cache, "stale": True, "error": error}
            return stale
        return {"rows": [], "updated_at": None, "stale": False, "error": error}
