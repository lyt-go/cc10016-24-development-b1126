"""年度总结领域服务：编制、提交、审核、发布报告。

发布报告时冻结一份宣教使用归档快照，保留当时纳入的活动、实际用量与资料出处；
之后回执再变化也不影响已发布年报。历史已发布报告若没有快照，读取时按当时的
发放凭据做字段兼容。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.education_usage import attach_published_usage_snapshot


class AnnualSummaryService(BaseModuleService):
    MODULE = "annual_summary"
    ENTITY = "总结报告"
    OPERATION_TERM = "提交报告"
    LIST_FIELDS = ["报告年份", "覆盖物种", "主要发现", "数据总量", "保护建议", "编制人", "报告状态", "备注说明"]
    REQUIRED_FIELDS = ["报告年份", "覆盖物种", "主要发现"]
    STATUS_ORDER = ["编制中", "已提交", "已审核", "已发布"]
    ACTION_RULES = {"提交报告": "已提交", "审核通过": "已审核", "发布报告": "已发布"}
    NEGATIVE_ACTIONS = []

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry, message = super().run_action(entry_id, action)
        if entry is None or action != "发布报告":
            return entry, message
        snapshot = attach_published_usage_snapshot(entry).get("usage_archive_snapshot", {})
        summary = snapshot.get("summary", {})
        message = (
            f"{message}；已冻结宣教使用归档："
            f"完成 {summary.get('completed_activities', 0)} 项、"
            f"实际用量 {summary.get('completed_usage', 0)} 份、"
            f"待补收 {summary.get('supplement_quantity', 0)} 份"
        )
        return entry, message
