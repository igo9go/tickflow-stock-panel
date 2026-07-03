"""market_sentiment 计算逻辑测试 — 用桩 repo 验证跨日指标。"""
from __future__ import annotations

from datetime import date

import polars as pl

from app.services import market_sentiment


class _StubRepo:
    """桩 repo: 两个交易日 x 4 只股票。

    D1 (2026-07-01):
      A 涨停(1板)  B 涨停(2板)  C 炸板  D 普通上涨
    D2 (2026-07-02):
      A 继续涨停(2板, 晋级)  B 下跌 -5%  C 上涨 +2%  D 下跌 -1%

    D2 期望:
      limit_up=1, broken=0, 昨日涨停(A,B)今日均涨幅=(0.10-0.05)/2=0.025
      晋级率 = 1/2 = 0.5, 昨日炸板(C)今日涨幅=0.02
    """

    D1 = date(2026, 7, 1)
    D2 = date(2026, 7, 2)

    def _frame(self) -> pl.DataFrame:
        rows = [
            # D1
            dict(symbol="A", date=self.D1, change_pct=0.10, amount=1e8, volume=1e6,
                 close=11.0, signal_limit_up=True, signal_limit_down=False,
                 signal_broken_limit_up=False, consecutive_limit_ups=1),
            dict(symbol="B", date=self.D1, change_pct=0.10, amount=2e8, volume=1e6,
                 close=22.0, signal_limit_up=True, signal_limit_down=False,
                 signal_broken_limit_up=False, consecutive_limit_ups=2),
            dict(symbol="C", date=self.D1, change_pct=0.05, amount=1e8, volume=1e6,
                 close=33.0, signal_limit_up=False, signal_limit_down=False,
                 signal_broken_limit_up=True, consecutive_limit_ups=0),
            dict(symbol="D", date=self.D1, change_pct=0.02, amount=1e8, volume=1e6,
                 close=44.0, signal_limit_up=False, signal_limit_down=False,
                 signal_broken_limit_up=False, consecutive_limit_ups=0),
            # D2
            dict(symbol="A", date=self.D2, change_pct=0.10, amount=1e8, volume=1e6,
                 close=12.1, signal_limit_up=True, signal_limit_down=False,
                 signal_broken_limit_up=False, consecutive_limit_ups=2),
            dict(symbol="B", date=self.D2, change_pct=-0.05, amount=1e8, volume=1e6,
                 close=20.9, signal_limit_up=False, signal_limit_down=False,
                 signal_broken_limit_up=False, consecutive_limit_ups=0),
            dict(symbol="C", date=self.D2, change_pct=0.02, amount=1e8, volume=1e6,
                 close=33.7, signal_limit_up=False, signal_limit_down=False,
                 signal_broken_limit_up=False, consecutive_limit_ups=0),
            dict(symbol="D", date=self.D2, change_pct=-0.01, amount=1e8, volume=1e6,
                 close=43.6, signal_limit_up=False, signal_limit_down=False,
                 signal_broken_limit_up=False, consecutive_limit_ups=0),
        ]
        return pl.DataFrame(rows)

    def enriched_latest_date(self):
        return self.D2

    def get_enriched_range(self, start, end, symbols=None, columns=None):
        df = self._frame().filter(
            (pl.col("date") >= start) & (pl.col("date") <= end)
        )
        if columns:
            keep = [c for c in columns if c in df.columns]
            return df.select(keep)
        return df

    def get_instruments(self):
        return pl.DataFrame({
            "symbol": ["A", "B", "C", "D"],
            "name": ["甲", "乙", "丙", "丁"],
        })


def _fresh_repo():
    market_sentiment._cache.clear()
    return _StubRepo()


def test_history_cross_day_metrics():
    result = market_sentiment.build_sentiment_history(_fresh_repo(), days=30)
    days = result["days"]
    assert len(days) == 2
    d1, d2 = days
    # D1: 2 涨停 1 炸板, 封板率 2/3
    assert d1["limit_up"] == 2 and d1["broken"] == 1
    assert abs(d1["seal_rate"] - 2 / 3) < 1e-3  # 服务端 round(…, 4)
    assert d1["max_boards"] == 2 and d1["tier2_plus"] == 1
    # D1 无前一日 → 赚钱效应/晋级率为 None 或 0 样本
    assert d1["yl_count"] == 0 and d1["promo_rate"] is None

    # D2: 昨日涨停 A/B → 均涨幅 (0.10 - 0.05)/2 = 0.025, 晋级 1/2
    assert d2["limit_up"] == 1
    assert d2["yl_count"] == 2
    assert abs(d2["yl_avg_pct"] - 0.025) < 1e-9
    assert abs(d2["promo_rate"] - 0.5) < 1e-9
    # 昨日炸板 C → 今日 +2%
    assert abs(d2["yb_avg_pct"] - 0.02) < 1e-9
    assert 0 <= d2["emotion_score"] <= 100
    assert d2["emotion_label"] in ("强势", "偏暖", "震荡", "偏冷", "冰点")


def test_limit_review_detail():
    result = market_sentiment.build_yesterday_limit_detail(_fresh_repo(), limit=10)
    assert result["prev_date"] == "2026-07-01"
    rows = result["rows"]
    # 昨日涨停 A/B 两只, 按今日涨幅降序 → A 在前
    assert [r["symbol"] for r in rows] == ["A", "B"]
    assert rows[0]["name"] == "甲" and rows[0]["limit_up_today"] is True
    assert rows[0]["boards"] == 1  # boards 取昨日的连板数 (A 在 D1 是 1 板)
    assert rows[1]["change_pct"] == -0.05


def test_empty_repo():
    class _Empty:
        def enriched_latest_date(self):
            return None

    market_sentiment._cache.clear()
    assert market_sentiment.build_sentiment_history(_Empty(), 30) == {"days": [], "as_of": None}
