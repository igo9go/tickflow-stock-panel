"""news_feed 测试 — 假抓取器 + 隔离数据目录, 不触网。"""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from app.services import news_feed
from app.services.news_feed import NewsFeedService


@pytest.fixture(autouse=True)
def _no_real_ai(monkeypatch):
    """禁用真实 AI 调用 — fetch_once 里 ai_configured() 可能读到 .env 真 key。"""
    from app.services import ai_provider
    monkeypatch.setattr(ai_provider, "ai_configured", lambda provider=None: False)


def _svc(tmp_path) -> NewsFeedService:
    svc = NewsFeedService()
    svc._data_dir = lambda: tmp_path  # 隔离到测试目录
    return svc


def _item(i: int, ts_offset_ms: int = 0, **kw) -> dict:
    return {
        "id": f"t_{i}",
        "ts": int(time.time() * 1000) + ts_offset_ms,
        "title": kw.pop("title", f"标题{i}"),
        "content": kw.pop("content", f"内容{i}"),
        "source": "test",
        **kw,
    }


def test_fetch_dedupe_and_list(tmp_path, monkeypatch):
    svc = _svc(tmp_path)
    batch = [_item(1), _item(2)]
    monkeypatch.setattr(news_feed, "_FETCHERS", (lambda: batch,))
    monkeypatch.setattr(svc, "_watchlist_names", lambda: {})

    assert svc.fetch_once() == 2
    # 第二轮同样数据 → 全部去重
    assert svc.fetch_once() == 0

    items = svc.list_items()
    assert len(items) == 2
    # 时间倒序
    assert items[0]["ts"] >= items[1]["ts"]


def test_watchlist_match_and_alert(tmp_path, monkeypatch):
    svc = _svc(tmp_path)
    batch = [_item(1, title="贵州茅台发布公告", content="拟回购股份")]
    monkeypatch.setattr(news_feed, "_FETCHERS", (lambda: batch,))
    monkeypatch.setattr(svc, "_watchlist_names", lambda: {"600519.SH": "贵州茅台"})
    # 开启自选提醒
    from app.services import preferences
    monkeypatch.setattr(preferences, "load", lambda: {"news_alert_watchlist": True})

    captured: list[dict] = []

    class _QS:
        def _broadcast_alerts(self, evs):
            captured.extend(evs)

    svc.set_quote_service(_QS())
    svc.fetch_once()

    items = svc.list_items(watchlist_only=True)
    assert len(items) == 1 and items[0]["matched_symbols"] == ["600519.SH"]
    assert len(captured) == 1
    assert captured[0]["source"] == "news" and captured[0]["symbol"] == "600519.SH"
    # 冷却: 同一自选股 30 分钟内不重复提醒
    batch2 = [_item(2, title="贵州茅台再发公告")]
    monkeypatch.setattr(news_feed, "_FETCHERS", (lambda: batch2,))
    svc.fetch_once()
    assert len(captured) == 1


def test_prune_by_age_and_count(tmp_path, monkeypatch):
    svc = _svc(tmp_path)
    old = _item(1, ts_offset_ms=-(news_feed.MAX_AGE_DAYS + 1) * 86400 * 1000)
    fresh = _item(2)
    monkeypatch.setattr(news_feed, "_FETCHERS", (lambda: [old, fresh],))
    monkeypatch.setattr(svc, "_watchlist_names", lambda: {})
    svc.fetch_once()
    items = svc.list_items()
    # 过期条目被 prune
    assert [it["id"] for it in items] == ["t_2"]


def test_score_parse_fenced_json(monkeypatch):
    async def fake_generate(messages, **kw):
        return (
            "```json\n"
            '[{"id": "t_1", "s": "neg", "strength": 3, "tags": ["白酒"]},'
            ' {"id": "t_2", "s": "bad", "strength": 9}]\n'
            "```"
        )

    from app.services import ai_provider
    monkeypatch.setattr(ai_provider, "generate_ai_text", fake_generate)
    scores = asyncio.run(news_feed._score_batch_async([_item(1), _item(2)]))
    # t_1 合法; t_2 情绪值非法被丢弃
    assert scores == {"t_1": {"sentiment": "neg", "strength": 3, "tags": ["白酒"]}}


def test_sentiment_filter(tmp_path, monkeypatch):
    svc = _svc(tmp_path)
    p = news_feed._news_path(tmp_path)
    rows = [
        {**_item(1), "sentiment": "pos"},
        {**_item(2), "sentiment": "neg"},
        _item(3),
    ]
    with p.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    assert len(svc.list_items(sentiment="pos")) == 1
    assert len(svc.list_items(sentiment="neg")) == 1
    assert len(svc.list_items()) == 3
