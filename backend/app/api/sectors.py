"""板块热度 API。

端点:
  GET /api/sectors/heat?dimension=concept|industry — 板块热度榜 (含 5 分钟涨速)
"""
from __future__ import annotations

from fastapi import APIRouter, Query, Request

from app.services import sector_monitor

router = APIRouter(prefix="/api/sectors", tags=["sectors"])


@router.get("/heat")
def sector_heat(
    request: Request,
    dimension: str = Query("concept", pattern="^(concept|industry)$"),
) -> dict:
    """板块热度榜: 按板块聚合涨幅/涨停数/量比 + 5 分钟涨速。

    映射数据来自内置 ths 概念/行业扩展表 (概念/行业分析页「获取数据」拉取);
    未拉取时返回 mapping_ready=false, 前端引导用户先获取数据。
    """
    repo = request.app.state.repo
    return sector_monitor.build_sector_heat(
        repo, repo.store.data_dir, dimension, record_snapshot=False,
    )
