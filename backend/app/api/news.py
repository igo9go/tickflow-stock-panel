"""7x24 新闻快讯 API。

端点:
  GET  /api/news              — 快讯列表 (支持情绪/自选过滤)
  GET  /api/news/status       — 服务状态
  POST /api/news/refresh      — 手动拉取一轮
  PUT  /api/news/config       — 开关 (拉取 / 自选提醒)
"""
from __future__ import annotations

from fastapi import APIRouter, Query
from pydantic import BaseModel

from app.services import preferences
from app.services.news_feed import news_service

router = APIRouter(prefix="/api/news", tags=["news"])


@router.get("")
def list_news(
    limit: int = Query(100, ge=10, le=500),
    sentiment: str | None = Query(None, pattern="^(pos|neu|neg)$"),
    watchlist_only: bool = Query(False),
) -> dict:
    """快讯列表 (时间倒序)。"""
    items = news_service.list_items(limit=limit, sentiment=sentiment, watchlist_only=watchlist_only)
    return {"items": items, **news_service.status()}


@router.get("/status")
def news_status() -> dict:
    return news_service.status()


@router.post("/refresh")
def refresh_news() -> dict:
    """手动拉取一轮 (未开启服务也可单次拉取)。"""
    added = news_service.fetch_once()
    return {"added": added, **news_service.status()}


class NewsConfigIn(BaseModel):
    enabled: bool | None = None
    alert_watchlist: bool | None = None


@router.put("/config")
def update_config(req: NewsConfigIn) -> dict:
    """更新快讯开关; enabled 变更时同步启停后台轮询。"""
    updates: dict = {}
    if req.enabled is not None:
        updates["news_feed_enabled"] = req.enabled
    if req.alert_watchlist is not None:
        updates["news_alert_watchlist"] = req.alert_watchlist
    if updates:
        preferences.save(updates)
    if req.enabled is True and not news_service.running:
        news_service.start()
    elif req.enabled is False and news_service.running:
        news_service.stop()
    return news_service.status()
