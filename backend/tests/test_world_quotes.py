"""world_quotes 解析测试 — 固定响应样本, 不触网。"""
from __future__ import annotations

import httpx

from app.services import world_quotes

# 样本取自真实响应 (2026-07-03 实测):
# - gb_ (美股实时): 名称,现价,涨跌幅%,时间,涨跌额,开盘,... ← [2] 是涨跌幅
# - znb_/int_ : 名称,现价,涨跌额,涨跌幅% ← [3] 是涨跌幅
# - hf_ (外盘期货): 现价,...,f7=昨结算, 涨跌自行推算
# ⚠️ int_dji/int_nasdaq/int_sp500/int_nikkei 是冻结旧数据, 不能使用 (见 world_quotes.py)
_SAMPLE_GBK = (
    'var hq_str_gb_dji="道琼斯,52900.0703,1.14,2026-07-03 04:43:05,594.8300,52395.2188,'
    '52903.8516,52395.2188,52742.6602,43340.6797,548821105,692977251,0,0.00";\n'
    'var hq_str_gb_ixic="纳斯达克,25832.6716,-0.80,2026-07-03 05:30:30,-207.3598,26047.3823,'
    '26261.0906,25630.5065,27190.2070,20323.0156,8342344853,10215682927,0,0.00";\n'
    'var hq_str_gb_inx="标普500指数,7483.2402,0.00,2026-07-03 04:42:23,0.0100,7495.1401,'
    '7540.7500,7427.5498,7620.8999,6201.0000,3414978865,4104074418,0,0.00";\n'
    'var hq_str_znb_NKY="日经225,69243.4600,510.31,0.74,2:12 AM,1759126320,2026-07-03,10:30:01";\n'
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
    # gb_ 布局: [1]=现价, [2]=涨跌幅%, [4]=涨跌额
    assert rows["dji"]["price"] == 52900.0703
    assert abs(rows["dji"]["change_pct"] - 0.0114) < 1e-9
    assert abs(rows["dji"]["change_amount"] - 594.83) < 1e-9
    assert abs(rows["nasdaq"]["change_pct"] - (-0.008)) < 1e-9
    # znb_ 布局: [1]=现价, [2]=涨跌额, [3]=涨跌幅%
    assert rows["nikkei"]["price"] == 69243.46
    assert abs(rows["nikkei"]["change_pct"] - 0.0074) < 1e-9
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
