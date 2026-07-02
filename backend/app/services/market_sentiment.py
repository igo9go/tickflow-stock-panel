"""市场情绪历史序列 — 从 enriched 历史缓存计算情绪周期指标。

与 market_overview_builder 的分工:
  - overview: 单日全景快照 (涨跌家数/涨停/雷达/情绪分), 看板页用
  - 本模块: 多日时间序列 + 跨日赚钱效应, 情绪页用

核心指标 (每交易日一行):
  - 涨停/跌停/炸板家数, 封板率, 连板高度, 2板+家数
  - 涨跌家数, 两市成交额
  - 赚钱效应: 昨日涨停股今日平均/中位涨幅 (打板溢价)
  - 昨日炸板股今日平均涨幅
  - 晋级率: 昨日涨停股今日继续涨停的比例
  - 情绪分 (0-100, 公式透明, 权重见 _emotion_score)

数据源: repo.get_enriched_range (启动时预计算的 ~210 交易日历史缓存,
含全部信号列)。缓存未就绪时返回空结果, 前端显示空态。
"""
from __future__ import annotations

import logging
import math
import time
from datetime import date, timedelta

import polars as pl

from app.services.market_overview_builder import _score

logger = logging.getLogger(__name__)

# 模块级 TTL 缓存: 盘中 enriched 每轮更新, 60s 内复用上次计算结果
_cache: dict[int, tuple[float, dict]] = {}
_CACHE_TTL = 60.0

_REQUIRED_COLS = [
    "symbol", "date", "change_pct", "amount", "volume",
    "signal_limit_up", "signal_limit_down", "signal_broken_limit_up",
    "consecutive_limit_ups",
]


def _f(v) -> float | None:
    """转 float, NaN/Inf → None (JSON 安全)。"""
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _emotion_score(limit_up: int, seal_rate: float, promo_rate: float | None,
                   yl_avg_pct: float | None, up_ratio: float) -> int:
    """单日情绪综合分 (0-100)。

    权重: 涨停数 30% + 封板率 25% + 晋级率 20% + 打板溢价 15% + 上涨占比 10%。
    晋级率/溢价缺失 (窗口首日) 时按中性 50 计。
    """
    parts = [
        (0.30, _score(limit_up, 5, 90)),
        (0.25, _score(seal_rate * 100, 30, 85)),
        (0.20, _score(promo_rate * 100, 5, 40) if promo_rate is not None else 50),
        (0.15, _score(yl_avg_pct * 100, -3, 5) if yl_avg_pct is not None else 50),
        (0.10, _score(up_ratio * 100, 20, 80)),
    ]
    return round(sum(w * s for w, s in parts))


def _emotion_label(score: int) -> str:
    """与 overview 的分档口径一致。"""
    if score >= 70:
        return "强势"
    if score >= 55:
        return "偏暖"
    if score >= 45:
        return "震荡"
    if score >= 30:
        return "偏冷"
    return "冰点"


def build_sentiment_history(repo, days: int = 30) -> dict:
    """构建近 N 个交易日的情绪指标序列。

    Returns:
        {"days": [ {date, limit_up, ..., emotion_score, emotion_label}, ... ],
         "as_of": "YYYY-MM-DD" | None}
        days 按日期升序 (方便前端直接画时间轴)。
    """
    now = time.monotonic()
    hit = _cache.get(days)
    if hit and now - hit[0] < _CACHE_TTL:
        return hit[1]

    latest = repo.enriched_latest_date()
    if latest is None:
        return {"days": [], "as_of": None}

    # 多取一段日历天: 覆盖 N 交易日 + shift(1) 需要的前一日
    start = latest - timedelta(days=int(days * 1.8) + 14)
    df = repo.get_enriched_range(start, latest, columns=_REQUIRED_COLS)
    if df is None or df.is_empty() or "date" not in df.columns:
        return {"days": [], "as_of": str(latest)}

    df = (
        df.sort(["symbol", "date"])
        .with_columns([
            pl.col("signal_limit_up").fill_null(False),
            pl.col("signal_limit_down").fill_null(False),
            pl.col("signal_broken_limit_up").fill_null(False),
            pl.col("consecutive_limit_ups").fill_null(0),
        ])
        # 昨日状态: 按 symbol 窗口取前一交易日 (停牌股的"昨日"会更早, 边缘情况可接受)
        .with_columns([
            pl.col("signal_limit_up").shift(1).over("symbol").alias("_prev_limit_up"),
            pl.col("signal_broken_limit_up").shift(1).over("symbol").alias("_prev_broken"),
        ])
        # 停牌过滤: 与 overview 口径一致 (volume=0 且涨跌幅=0 视为停牌)
        .filter(
            (pl.col("volume").fill_null(0) > 0)
            | (pl.col("change_pct").fill_null(0) != 0)
        )
    )

    daily = (
        df.group_by("date")
        .agg([
            pl.len().alias("total"),
            (pl.col("change_pct") > 0).sum().alias("up"),
            (pl.col("change_pct") < 0).sum().alias("down"),
            pl.col("signal_limit_up").sum().alias("limit_up"),
            pl.col("signal_limit_down").sum().alias("limit_down"),
            pl.col("signal_broken_limit_up").sum().alias("broken"),
            pl.col("consecutive_limit_ups").max().alias("max_boards"),
            (pl.col("consecutive_limit_ups") >= 2).sum().alias("tier2_plus"),
            pl.col("amount").sum().alias("amount"),
            # 跨日赚钱效应
            pl.col("change_pct").filter(pl.col("_prev_limit_up")).mean().alias("yl_avg_pct"),
            pl.col("change_pct").filter(pl.col("_prev_limit_up")).median().alias("yl_median_pct"),
            pl.col("_prev_limit_up").sum().alias("yl_count"),
            pl.col("change_pct").filter(pl.col("_prev_broken")).mean().alias("yb_avg_pct"),
            (pl.col("_prev_limit_up") & pl.col("signal_limit_up")).sum().alias("promoted"),
        ])
        .sort("date")
        .tail(days)
    )

    out_days: list[dict] = []
    for r in daily.iter_rows(named=True):
        limit_up = int(r["limit_up"] or 0)
        broken = int(r["broken"] or 0)
        total = int(r["total"] or 0)
        yl_count = int(r["yl_count"] or 0)
        seal_rate = limit_up / (limit_up + broken) if (limit_up + broken) > 0 else 0.0
        promo_rate = (int(r["promoted"] or 0) / yl_count) if yl_count > 0 else None
        yl_avg = _f(r["yl_avg_pct"])
        up_ratio = (int(r["up"] or 0) / total) if total > 0 else 0.0
        score = _emotion_score(limit_up, seal_rate, promo_rate, yl_avg, up_ratio)
        out_days.append({
            "date": str(r["date"]),
            "total": total,
            "up": int(r["up"] or 0),
            "down": int(r["down"] or 0),
            "limit_up": limit_up,
            "limit_down": int(r["limit_down"] or 0),
            "broken": broken,
            "seal_rate": round(seal_rate, 4),
            "max_boards": int(r["max_boards"] or 0),
            "tier2_plus": int(r["tier2_plus"] or 0),
            "amount": _f(r["amount"]),
            "yl_avg_pct": yl_avg,                       # 昨日涨停今日均涨幅 (小数)
            "yl_median_pct": _f(r["yl_median_pct"]),
            "yl_count": yl_count,
            "yb_avg_pct": _f(r["yb_avg_pct"]),          # 昨日炸板今日均涨幅 (小数)
            "promo_rate": round(promo_rate, 4) if promo_rate is not None else None,
            "emotion_score": score,
            "emotion_label": _emotion_label(score),
        })

    result = {"days": out_days, "as_of": str(latest)}
    _cache[days] = (now, result)
    return result


def build_yesterday_limit_detail(repo, limit: int = 60) -> dict:
    """昨日涨停股今日表现明细 (情绪页表格)。

    Returns:
        {"as_of", "prev_date", "rows": [{symbol, name, boards, change_pct, close, amount}]}
        rows 按今日涨幅降序, 最多 limit 条。
    """
    latest = repo.enriched_latest_date()
    if latest is None:
        return {"as_of": None, "prev_date": None, "rows": []}

    start = latest - timedelta(days=14)
    cols = [*_REQUIRED_COLS, "close"]
    df = repo.get_enriched_range(start, latest, columns=cols)
    if df is None or df.is_empty():
        return {"as_of": str(latest), "prev_date": None, "rows": []}

    dates = sorted(df["date"].unique().to_list())
    if len(dates) < 2:
        return {"as_of": str(latest), "prev_date": None, "rows": []}
    prev_date = dates[-2]

    prev = df.filter(
        (pl.col("date") == prev_date) & pl.col("signal_limit_up").fill_null(False)
    ).select([
        "symbol",
        pl.col("consecutive_limit_ups").fill_null(0).alias("boards"),
    ])
    if prev.is_empty():
        return {"as_of": str(latest), "prev_date": str(prev_date), "rows": []}

    today = df.filter(pl.col("date") == latest).select(
        ["symbol", "change_pct", "close", "amount",
         pl.col("signal_limit_up").fill_null(False).alias("limit_up_today")]
    )
    joined = prev.join(today, on="symbol", how="inner")

    # 回填股票名
    inst = repo.get_instruments()
    if inst is not None and not inst.is_empty() and "name" in inst.columns:
        joined = joined.join(
            inst.select(["symbol", "name"]).unique(subset=["symbol"]),
            on="symbol", how="left",
        )

    joined = joined.sort("change_pct", descending=True, nulls_last=True).head(limit)
    rows = [
        {
            "symbol": r["symbol"],
            "name": r.get("name"),
            "boards": int(r["boards"] or 0),
            "change_pct": _f(r["change_pct"]),
            "close": _f(r["close"]),
            "amount": _f(r["amount"]),
            "limit_up_today": bool(r["limit_up_today"]),
        }
        for r in joined.iter_rows(named=True)
    ]
    return {"as_of": str(latest), "prev_date": str(prev_date), "rows": rows}
