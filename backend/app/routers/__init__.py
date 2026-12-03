"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。

固定前缀的路由（analysis/stats/simulation/admin）必须排在通用资源路由之前，
否则 /api/{module}/{entry_id} 会把 /api/analysis/dashboard 这类路径当成
条目编号解析并返回 422。通用资源路由作为兜底放在最后。
"""
from __future__ import annotations

from app.routers import resource, analysis, stats, simulation, admin

ROUTERS = [analysis, stats, simulation, admin, resource]
