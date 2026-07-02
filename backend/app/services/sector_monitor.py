"""板块 (概念/行业) 盘中热度与异动 — 聚合 + 短时拉升检测。

数据来源:
  - 成分映射: 内置扩展表 ext_gn_ths (概念) / ext_hy_ths (行业),
    复用 market_overview_builder 的 ext 读取逻辑, 10 分钟 TTL 缓存。
  - 行情: repo enriched 最新日缓存 (盘中由 quote_service 每轮更新)。

职责:
  - build_sector_heat(): 按板块聚合当前涨幅/涨停数/量比 + 5 分钟涨速
  - SectorHeatTracker: 内存快照环形缓冲, 支撑「5 分钟涨速」计算
  - get_sector_members(): 板块成分查询 (供监控规则 scope=sector 过滤)

不知道: API、监控引擎、前端。纯计算 + 模块级缓存。
"""
from __future__ import annotations

import logging
import threading
import time
from collections import deque

import polars as pl

from app.services.ext_data import ExtConfigStore
from app.services.market_overview_builder import (
    _dimension_field,
    _dimension_values,
    _read_ext_rows,
    _symbol_keys,
)

logger = logging.getLogger(__name__)

DIMENSIONS = ("concept", "industry")

# 内置扩展表 id (见 ext_presets.ensure_builtin_presets)
_PRESET_IDS = {"concept": "ext_gn_ths", "industry": "ext_hy_ths"}

# 成分映射 TTL 缓存: {dimension: (monotonic, DataFrame[symbol, sector])}
_mapping_cache: dict[str, tuple[float, pl.DataFrame]] = {}
_MAPPING_TTL = 600.0
_mapping_lock = threading.Lock()

# 板块最少成分数 (过小的板块噪声大, 不参与异动)
MIN_MEMBERS = 3


def _load_mapping(data_dir, dimension: str) -> pl.DataFrame:
    """读取 symbol → 板块 映射 (一行一对, 多板块已展开)。"""
    store = ExtConfigStore(data_dir)
    configs = store.load_all()
    preset_id = _PRESET_IDS.get(dimension)
    config = next((c for c in configs if preset_id and c.id == preset_id), None)
    if config is None:
        # 兜底: 按字段名探测任意含该维度列的扩展表
        config = next((c for c in configs if _dimension_field(c, dimension)), None)
    if config is None:
        return pl.DataFrame()

    field = _dimension_field(config, dimension)
    if not field:
        return pl.DataFrame()
    rows = _read_ext_rows(data_dir, config, field)
    if not rows:
        return pl.DataFrame()

    pairs: list[tuple[str, str]] = []
    for row in rows:
        sectors = _dimension_values(row.get(field))
        if not sectors:
            continue
        for key in _symbol_keys(row, config):
            # 只取带交易所后缀的完整 symbol (与 enriched 对齐)
            if "." not in key:
                continue
            for s in sectors:
                pairs.append((key, s))
            break  # 一行只取第一个完整 symbol
    if not pairs:
        return pl.DataFrame()
    return pl.DataFrame({"symbol": [p[0] for p in pairs], "sector": [p[1] for p in pairs]}).unique()


def get_sector_mapping(data_dir, dimension: str) -> pl.DataFrame:
    """带 TTL 缓存的成分映射。dimension: concept | industry。"""
    if dimension not in DIMENSIONS:
        return pl.DataFrame()
    now = time.monotonic()
    with _mapping_lock:
        hit = _mapping_cache.get(dimension)
        if hit and now - hit[0] < _MAPPING_TTL:
            return hit[1]
    try:
        df = _load_mapping(data_dir, dimension)
    except Exception as e:  # noqa: BLE001
        logger.warning("板块映射加载失败 (%s): %s", dimension, e)
        df = pl.DataFrame()
    with _mapping_lock:
        _mapping_cache[dimension] = (now, df)
    return df


def get_sector_members(data_dir, dimension: str, sector: str) -> set[str]:
    """返回指定板块的成分 symbol 集合 (供监控 scope=sector 过滤)。"""
    df = get_sector_mapping(data_dir, dimension)
    if df.is_empty() or not sector:
        return set()
    return set(df.filter(pl.col("sector") == sector)["symbol"].to_list())


class SectorHeatTracker:
    """板块涨幅快照环形缓冲 — 支撑 5 分钟涨速计算。

    每轮行情评估时 record() 当前 {sector: avg_pct}; delta() 取
    lookback 秒之前最近的快照与当前做差。非交易时段快照自然过期。
    """

    KEEP_SECONDS = 900.0  # 保留 15 分钟

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # dimension → deque[(monotonic_ts, {sector: avg_pct})]
        self._snapshots: dict[str, deque] = {d: deque() for d in DIMENSIONS}

    def record(self, dimension: str, values: dict[str, float]) -> None:
        now = time.monotonic()
        with self._lock:
            dq = self._snapshots.setdefault(dimension, deque())
            dq.append((now, values))
            while dq and now - dq[0][0] > self.KEEP_SECONDS:
                dq.popleft()

    def delta(self, dimension: str, lookback: float = 300.0) -> dict[str, float]:
        """当前值 - lookback 秒前的值 (缺快照的板块不返回)。"""
        with self._lock:
            dq = self._snapshots.get(dimension)
            if not dq or len(dq) < 2:
                return {}
            now_ts, now_vals = dq[-1]
            base_vals = None
            # 找 lookback 之前最近的一帧 (排除当前帧自身); 都不够老则用最老的一帧
            for ts, vals in list(dq)[:-1]:
                if now_ts - ts >= lookback:
                    base_vals = vals
                else:
                    break
            if base_vals is None:
                base_vals = dq[0][1]
        out: dict[str, float] = {}
        for sector, v in now_vals.items():
            b = base_vals.get(sector)
            if b is not None:
                out[sector] = v - b
        return out


# 进程级单例
tracker = SectorHeatTracker()


def aggregate_sectors(enriched: pl.DataFrame, mapping: pl.DataFrame, top_n: int = 3) -> list[dict]:
    """按板块聚合当前行情。

    Returns: [{sector, count, avg_pct, up, limit_up, top: [{symbol,name,change_pct}]}]
    按 avg_pct 降序。
    """
    if enriched.is_empty() or mapping.is_empty():
        return []
    cols = [c for c in ["symbol", "name", "change_pct", "signal_limit_up", "vol_ratio_5d"]
            if c in enriched.columns]
    if "symbol" not in cols or "change_pct" not in cols:
        return []
    df = enriched.select(cols).join(mapping, on="symbol", how="inner")
    if df.is_empty():
        return []

    agg_exprs = [
        pl.len().alias("count"),
        pl.col("change_pct").mean().alias("avg_pct"),
        (pl.col("change_pct") > 0).sum().alias("up"),
    ]
    if "signal_limit_up" in df.columns:
        agg_exprs.append(pl.col("signal_limit_up").fill_null(False).sum().alias("limit_up"))
    if "vol_ratio_5d" in df.columns:
        agg_exprs.append(pl.col("vol_ratio_5d").mean().alias("avg_vol_ratio"))

    grouped = (
        df.group_by("sector")
        .agg(agg_exprs)
        .filter(pl.col("count") >= MIN_MEMBERS)
        .sort("avg_pct", descending=True)
    )

    # 领涨股: 每板块取涨幅前 top_n
    top_map: dict[str, list[dict]] = {}
    try:
        tops = (
            df.sort("change_pct", descending=True, nulls_last=True)
            .group_by("sector", maintain_order=True)
            .head(top_n)
        )
        for r in tops.iter_rows(named=True):
            top_map.setdefault(r["sector"], []).append({
                "symbol": r["symbol"],
                "name": r.get("name"),
                "change_pct": r.get("change_pct"),
            })
    except Exception:  # noqa: BLE001
        pass

    out = []
    for r in grouped.iter_rows(named=True):
        out.append({
            "sector": r["sector"],
            "count": int(r["count"]),
            "avg_pct": float(r["avg_pct"]) if r["avg_pct"] is not None else None,
            "up": int(r["up"] or 0),
            "limit_up": int(r.get("limit_up") or 0),
            "avg_vol_ratio": float(r["avg_vol_ratio"]) if r.get("avg_vol_ratio") is not None else None,
            "top": top_map.get(r["sector"], []),
        })
    return out


def build_sector_heat(repo, data_dir, dimension: str = "concept",
                      record_snapshot: bool = False) -> dict:
    """构建板块热度榜 (含 5 分钟涨速)。

    Args:
        record_snapshot: True 时把本次聚合记入 tracker (行情评估轮调用);
                         API 只读查询传 False, 避免请求节奏污染涨速窗口。
    """
    if dimension not in DIMENSIONS:
        return {"as_of": None, "dimension": dimension, "rows": []}

    enriched, as_of = repo.get_enriched_latest()
    mapping = get_sector_mapping(data_dir, dimension)
    if enriched.is_empty() or mapping.is_empty():
        return {"as_of": str(as_of) if as_of else None, "dimension": dimension,
                "rows": [], "mapping_ready": not mapping.is_empty()}

    # name 列 enriched 可能没有 → 从 instruments 回填
    if "name" not in enriched.columns:
        inst = repo.get_instruments()
        if inst is not None and not inst.is_empty() and "name" in inst.columns:
            enriched = enriched.join(
                inst.select(["symbol", "name"]).unique(subset=["symbol"]),
                on="symbol", how="left",
            )

    rows = aggregate_sectors(enriched, mapping)
    if record_snapshot:
        tracker.record(dimension, {r["sector"]: r["avg_pct"] for r in rows if r["avg_pct"] is not None})

    deltas = tracker.delta(dimension)
    for r in rows:
        r["delta_5m"] = deltas.get(r["sector"])

    return {
        "as_of": str(as_of) if as_of else None,
        "dimension": dimension,
        "rows": rows,
        "mapping_ready": True,
    }
