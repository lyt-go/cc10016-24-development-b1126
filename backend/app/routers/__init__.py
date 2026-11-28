"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。

固定路径的跨模块路由必须先注册：资源路由含动态段 ``/api/{module}/{entry_id}``，
若排在前面会把 ``/api/cross/annual-summary`` 当成模块 "cross" 的条目查询并返回 422。
"""
from __future__ import annotations

from app.routers import cross_module, resource

ROUTERS = [cross_module, resource]
