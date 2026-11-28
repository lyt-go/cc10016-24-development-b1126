"""宣教资料领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

下架动作额外生成“宣教使用归档凭据”，把当天已经领出、还在现场发放的在途数量
固化成可结清的凭据，年度总结据此收取实际活动使用次数。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.education_usage import archive_education_usage_on_takedown
from app.store import store


class PublicEducationService(BaseModuleService):
    MODULE = "public_education"
    ENTITY = "宣教资料"
    OPERATION_TERM = "发布资料"
    LIST_FIELDS = ["资料名称", "宣教主题", "目标受众", "资料形式", "发布日期", "制作人", "使用次数", "备注说明"]
    REQUIRED_FIELDS = ["资料名称", "宣教主题", "目标受众"]
    STATUS_ORDER = ["制作中", "已发布", "已下架", "待更新"]
    ACTION_RULES = {"发布资料": "已发布", "下架资料": "已下架", "更新内容": "待更新"}
    NEGATIVE_ACTIONS = []

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        previous = store.find(self.MODULE, entry_id)
        was_taken_down = bool(previous and previous.get("status") == "已下架")
        entry, message = super().run_action(entry_id, action)
        if entry is None or action != "下架资料":
            return entry, message
        if was_taken_down:
            return entry, f"{message}；该资料此前已下架，归档凭据不重复生成"
        archived = archive_education_usage_on_takedown(entry_id)
        if archived.get("batch"):
            batch = archived["batch"]
            in_transit = batch["in_transit_quantity"]
            supplement = batch["supplement_quantity"]
            message = (
                f"{message}；已生成宣教使用归档凭据，在途发放 {in_transit} 份"
                + (f"，待补回执 {supplement} 份" if supplement else "，已可结清")
            )
        else:
            message = f"{message}；{archived.get('message', '归档凭据生成失败')}"
        return entry, message
