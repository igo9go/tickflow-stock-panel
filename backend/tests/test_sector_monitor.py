"""板块异动 — 聚合/涨速/引擎评估测试。"""
from __future__ import annotations

import polars as pl

from app.services.sector_monitor import SectorHeatTracker, aggregate_sectors
from app.strategy.monitor import MonitorRuleEngine


def _enriched() -> pl.DataFrame:
    return pl.DataFrame({
        "symbol": ["A", "B", "C", "D", "E"],
        "name": ["甲", "乙", "丙", "丁", "戊"],
        "change_pct": [0.10, 0.05, 0.02, -0.01, 0.03],
        "signal_limit_up": [True, False, False, False, False],
        "vol_ratio_5d": [3.0, 2.0, 1.0, 0.8, 1.5],
    })


def _mapping() -> pl.DataFrame:
    # AI概念: A/B/C, 汽车: C/D/E (C 双板块)
    return pl.DataFrame({
        "symbol": ["A", "B", "C", "C", "D", "E"],
        "sector": ["AI", "AI", "AI", "汽车", "汽车", "汽车"],
    })


def test_aggregate_sectors():
    rows = aggregate_sectors(_enriched(), _mapping())
    by_name = {r["sector"]: r for r in rows}
    assert set(by_name) == {"AI", "汽车"}
    ai = by_name["AI"]
    assert ai["count"] == 3 and ai["limit_up"] == 1
    assert abs(ai["avg_pct"] - (0.10 + 0.05 + 0.02) / 3) < 1e-9
    # 领涨股按涨幅降序
    assert ai["top"][0]["symbol"] == "A"
    # 排序: AI 涨幅高于汽车
    assert rows[0]["sector"] == "AI"


def test_tracker_delta():
    t = SectorHeatTracker()
    t.record("concept", {"AI": 0.01, "汽车": 0.02})
    t.record("concept", {"AI": 0.03, "汽车": 0.015})
    d = t.delta("concept", lookback=0.0)  # lookback=0 → 用最早快照
    assert abs(d["AI"] - 0.02) < 1e-9
    assert abs(d["汽车"] - (-0.005)) < 1e-9
    # 单帧无法算涨速
    t2 = SectorHeatTracker()
    t2.record("concept", {"AI": 0.01})
    assert t2.delta("concept") == {}


def test_engine_sector_rule():
    engine = MonitorRuleEngine()
    engine.set_rules([{
        "id": "sec1", "name": "概念异动", "type": "sector", "enabled": True,
        "scope": "all", "dimension": "concept",
        "threshold": 0.01, "min_limit_up": 1, "cooldown_seconds": 600,
        "severity": "warn",
    }])
    assert engine.sector_dimensions_in_use() == {"concept"}

    heat = {"concept": [
        {"sector": "AI", "count": 30, "avg_pct": 0.04, "limit_up": 3,
         "delta_5m": 0.015, "top": [{"symbol": "A", "name": "甲", "change_pct": 0.1}]},
        {"sector": "汽车", "count": 20, "avg_pct": 0.01, "limit_up": 0,
         "delta_5m": 0.02, "top": []},   # 涨速够但涨停数不足 min_limit_up
        {"sector": "银行", "count": 40, "avg_pct": 0.002, "limit_up": 2,
         "delta_5m": 0.001, "top": []},  # 涨速不足
    ]}
    engine.set_sector_heat(heat)
    df = pl.DataFrame({"symbol": ["X"], "change_pct": [0.0]})  # 占位, sector 规则不用个股行
    events = engine.evaluate(df)
    assert len(events) == 1
    ev = events[0]
    assert ev["source"] == "sector" and ev["name"] == "AI"
    assert "5分钟拉升" in ev["message"] and "甲" in ev["message"]

    # cooldown: 同板块二次评估不重复触发
    engine.set_sector_heat(heat)
    assert engine.evaluate(df) == []


def test_scope_sector_filter():
    engine = MonitorRuleEngine()
    engine.set_sector_resolver(lambda dim, sec: {"A", "B"} if sec == "AI" else set())
    rule = {"id": "r1", "scope": "sector", "sector": "AI", "dimension": "concept"}
    df = _enriched()
    out = engine._apply_scope(df, rule)
    assert set(out["symbol"].to_list()) == {"A", "B"}
    # 未知板块 → 空结果
    rule2 = {"id": "r2", "scope": "sector", "sector": "不存在", "dimension": "concept"}
    assert engine._apply_scope(df, rule2).is_empty()
