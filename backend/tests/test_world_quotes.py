"""world_quotes 解析测试 — 固定响应样本, 不触网。"""
from __future__ import annotations

import httpx

from app.services import world_quotes


_SAMPLE_GBK = (
    'var hq_str_int_dji="道琼斯,46247.29,299.97,0.65";\n'
    'var hq_str_int_nasdaq="纳斯达克,22484.07,99.37,0.44";\n'
    'var hq_str_int_sp500="标普500,6643.70,38.98,0.59";\n'
    'var hq_str_int_nikkei="日经225,44946.64,-408.35,-0.90";\n'
    'var hq_str_znb_KOSPI="首尔综合指数,7674.12,25.80,0.34,2:27 AM,1759127220,2026-07-03";\n'
    'var hq_str_int_hangseng="恒生指数,23055.03,173.68,0.76";\n'
    'var hq_str_hf_CHA50CFD="14701.23,,14700.0,14702.5,14720.0,14680.0,'
    '17:14:59,14694.0,14695.0,10000,200,300,2026-07-03,新华富时中国A50指数";\n'
).encode("gbk")


def test_parse_all_indices(monkeypatch):
    def fake_get(url, headers=None, timeout=None):
        return httpx.Response(200, content=_SAMPLE_GBK)

    monkeypatch.setattr(world_quotes.httpx, "get", fake_get)
    # 清缓存
    world_quotes._cache = None
    world_quotes._cache_at = 0.0

    result = world_quotes.get_world_quotes(force=True)
    rows = {r["code"]: r for r in result["rows"]}
    assert set(rows) == {"dji", "nasdaq", "sp500", "nikkei", "kospi", "hangseng", "a50"}
    assert rows["dji"]["price"] == 46247.29
    assert abs(rows["dji"]["change_pct"] - 0.0065) < 1e-9
    assert abs(rows["nikkei"]["change_pct"] - (-0.009)) < 1e-9
    # hf_ 期货: 涨跌从昨结算 (f7=14694.0) 推算
    a50 = rows["a50"]
    assert a50["price"] == 14701.23
    assert abs(a50["change_pct"] - (14701.23 / 14694.0 - 1)) < 1e-9
    assert result["stale"] is False and result["error"] is None


def test_fetch_failure_falls_back_to_stale_cache(monkeypatch):
    # 先灌一次成功缓存
    monkeypatch.setattr(
        world_quotes.httpx, "get",
        lambda url, headers=None, timeout=None: httpx.Response(200, content=_SAMPLE_GBK),
    )
    world_quotes._cache = None
    world_quotes._cache_at = 0.0
    ok = world_quotes.get_world_quotes(force=True)
    assert len(ok["rows"]) == 7

    # 再模拟失败 → 回退 stale
    def boom(url, headers=None, timeout=None):
        raise httpx.ConnectError("network down")

    monkeypatch.setattr(world_quotes.httpx, "get", boom)
    stale = world_quotes.get_world_quotes(force=True)
    assert stale["stale"] is True
    assert len(stale["rows"]) == 7
    assert stale["error"]


def test_no_cache_and_failure_returns_empty(monkeypatch):
    def boom(url, headers=None, timeout=None):
        raise httpx.ConnectError("network down")

    monkeypatch.setattr(world_quotes.httpx, "get", boom)
    world_quotes._cache = None
    world_quotes._cache_at = 0.0
    r = world_quotes.get_world_quotes(force=True)
    assert r["rows"] == [] and r["error"]
