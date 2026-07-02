"""市场情绪 API — 情绪周期序列 + 赚钱效应。

端点:
  GET /api/sentiment/history?days=30 — 近 N 交易日情绪指标序列
  GET /api/sentiment/limit-review    — 昨日涨停股今日表现明细
"""
from __future__ import annotations

from fastapi import APIRouter, Query, Request

from app.services import market_sentiment

router = APIRouter(prefix="/api/sentiment", tags=["sentiment"])


@router.get("/history")
def sentiment_history(
    request: Request,
    days: int = Query(30, ge=5, le=120, description="最近 N 个交易日(5-120)"),
) -> dict:
    """情绪指标序列: 涨停/炸板/封板率/连板高度/赚钱效应/晋级率/情绪分。"""
    return market_sentiment.build_sentiment_history(request.app.state.repo, days)


@router.get("/limit-review")
def limit_review(
    request: Request,
    limit: int = Query(60, ge=10, le=200, description="最多返回条数"),
) -> dict:
    """昨日涨停股今日表现明细 (按今日涨幅降序)。"""
    return market_sentiment.build_yesterday_limit_detail(request.app.state.repo, limit)
