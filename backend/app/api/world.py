"""全球市场行情 API。

端点:
  GET /api/world/quotes — 美/日/韩/港 指数 + A50 期货 (60s 缓存)
"""
from __future__ import annotations

from fastapi import APIRouter

from app.services import world_quotes

router = APIRouter(prefix="/api/world", tags=["world"])


@router.get("/quotes")
def get_quotes() -> dict:
    """全球指数行情。非官方数据源, 失败时返回上次成功结果 (stale=true)。"""
    return world_quotes.get_world_quotes()
