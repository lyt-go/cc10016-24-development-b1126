"""宣教使用归档凭据与年度总结交割测试。

覆盖：
  - 发布讲义 -> 上午发放 12 本 -> 下架 -> 补两份相同使用确认 -> 下架后尝试新领
  - 同一活动多份回执只核销一次实际派发量
  - 并发上报两份回执不重复计量
  - 没有实际发放证据的回执不计用量
  - 未结项按差额给出待补收数量
  - 已发布年报冻结历史快照，后续回执不改变已发布口径
  - 历史发放凭据字段兼容
"""
from __future__ import annotations

import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services import service_for
from app.services.education_usage import (
    attach_published_usage_snapshot,
    build_education_usage_acceptance,
    published_usage_snapshot,
    usage_archive,
)
from app.store import store

YEAR = 2026


class EducationUsageBase(unittest.TestCase):
    def setUp(self) -> None:
        usage_archive.reset()
        # 每个用例用一份独立讲义，避免与其他种子数据串味。
        rows = store.rows("public_education")
        new_id = max(int(row.get("id", 0)) for row in rows) + 1
        self.material = {
            "id": new_id,
            "status": "制作中",
            "pending": True,
            "abnormal": False,
            "资料名称": f"野生动物保护讲义-{self._testMethodName}",
            "宣教主题": "校园保护教育",
            "目标受众": "小学生",
            "资料形式": "讲义",
            "发布日期": "",
            "制作人": "宣教员",
            "使用次数": "0",
            "备注说明": "",
        }
        rows.append(self.material)
        self.material_id = new_id
        self.svc = service_for("public_education")

    def _publish(self) -> None:
        self.svc.run_action(self.material_id, "发布资料")

    def _takedown(self) -> str:
        return self.svc.run_action(self.material_id, "下架资料")[1]

    def _distribute(self, quantity: int, activity_id: str, when: str = f"{YEAR}-06-01") -> dict:
        return usage_archive.register_distribution({
            "material_id": self.material_id,
            "activity_id": activity_id,
            "activity_name": f"活动{activity_id}",
            "quantity": quantity,
            "distributed_at": when,
            "operator": "工作人员",
        })

    def _receipt(self, quantity: int, activity_id: str, when: str = f"{YEAR}-06-02") -> dict:
        return usage_archive.submit_receipt({
            "material_id": self.material_id,
            "activity_id": activity_id,
            "activity_name": f"活动{activity_id}",
            "quantity": quantity,
            "used_at": when,
            "submitted_by": "工作人员",
        })


class TestTakedownScenario(EducationUsageBase):
    """用户给定的完整场景。"""

    def test_publish_distribute_takedown_duplicate_receipt_blocked_redistribution(self):
        self._publish()
        self.assertTrue(self._distribute(12, "A1")["ok"], "发布中应允许登记发放")
        self._takedown()

        first = self._receipt(12, "A1")
        second = self._receipt(12, "A1")
        self.assertTrue(first["ok"])
        self.assertFalse(first["duplicate"])
        self.assertTrue(second["duplicate"], "同场活动第二份相同回执应标记重复")

        blocked = self._distribute(3, "A2", when=f"{YEAR}-06-05")
        self.assertFalse(blocked["ok"])
        self.assertTrue(blocked["blocked"], "下架生效后不能对外新发")

        acceptance = build_education_usage_acceptance(YEAR)
        self.assertEqual(acceptance["summary"]["completed_activities"], 1)
        self.assertEqual(acceptance["summary"]["completed_usage"], 12, "同场两份回执只核销一次 12 本")
        self.assertEqual(acceptance["summary"]["supplement_quantity"], 0)
        self.assertEqual(acceptance["summary"]["blocked_attempts"], 1)
        self.assertEqual(acceptance["summary"]["blocked_quantity"], 3)
        completed = acceptance["completed_items"][0]
        self.assertEqual(completed["usage"], 12)
        self.assertEqual(completed["distributed_quantity"], 12)
        self.assertEqual(completed["material_source"], f"public_education#{self.material_id}")

    def test_takedown_archives_in_transit_without_receipt(self):
        self._publish()
        self._distribute(12, "A1")
        message = self._takedown()
        self.assertIn("宣教使用归档凭据", message)
        self.assertIn("待补回执 12", message)
        acceptance = build_education_usage_acceptance(YEAR)
        self.assertEqual(acceptance["summary"]["open_activities"], 1)
        self.assertEqual(acceptance["open_items"][0]["supplement_quantity"], 12)
        self.assertEqual(acceptance["takedown_batches"][0]["status"], "待结清")

    def test_receipt_after_takedown_settles_archive(self):
        self._publish()
        self._distribute(12, "A1")
        self._takedown()
        self._receipt(12, "A1")
        acceptance = build_education_usage_acceptance(YEAR)
        self.assertEqual(acceptance["takedown_batches"][0]["status"], "已结清")
        self.assertEqual(acceptance["summary"]["supplement_quantity"], 0)

    def test_repeated_takedown_does_not_duplicate_archive(self):
        self._publish()
        self._distribute(12, "A1")
        self._takedown()
        second = self._takedown()
        self.assertIn("不重复生成", second)
        self.assertEqual(len(build_education_usage_acceptance(YEAR)["takedown_batches"]), 1)

    def test_cross_year_receipt_settles_original_distribution_year(self):
        self._publish()
        self._distribute(10, "A1", when=f"{YEAR}-12-30")
        self._receipt(10, "A1", when=f"{YEAR + 1}-01-03")
        this_year = build_education_usage_acceptance(YEAR)
        next_year = build_education_usage_acceptance(YEAR + 1)
        self.assertEqual(this_year["summary"]["completed_usage"], 10, "按发放年份归属")
        self.assertEqual(this_year["summary"]["supplement_quantity"], 0)
        self.assertEqual(next_year["completed_items"], [], "跨年回执不在下一年重复计入")


class TestDeduplication(EducationUsageBase):
    """同一活动/同一版资料不能多计。"""

    def test_partial_receipt_yields_supplement_difference(self):
        self._publish()
        self._distribute(12, "A1")
        self._receipt(7, "A1")
        acceptance = build_education_usage_acceptance(YEAR)
        open_item = acceptance["open_items"][0]
        self.assertEqual(open_item["usage"], 7)
        self.assertEqual(open_item["supplement_quantity"], 5, "未结项按差额补收")
        self.assertEqual(acceptance["summary"]["supplement_quantity"], 5)

    def test_greater_receipt_does_not_exceed_distribution(self):
        self._publish()
        self._distribute(4, "A1")
        self._receipt(9, "A1")
        acceptance = build_education_usage_acceptance(YEAR)
        self.assertEqual(acceptance["completed_items"][0]["usage"], 4, "核销不得超过实际派发量")

    def test_shared_version_by_several_people_counts_once(self):
        self._publish()
        self._distribute(5, "A1")
        self._receipt(5, "A1")
        self._receipt(5, "A1")
        self._receipt(5, "A1")
        acceptance = build_education_usage_acceptance(YEAR)
        self.assertEqual(acceptance["summary"]["completed_usage"], 5, "多人共用同一版不能重复计")

    def test_concurrent_duplicate_receipts_count_once(self):
        self._publish()
        self._distribute(12, "A1")
        results: list[dict] = []

        def submit() -> None:
            results.append(self._receipt(12, "A1"))

        threads = [threading.Thread(target=submit) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        acceptance = build_education_usage_acceptance(YEAR)
        self.assertEqual(acceptance["summary"]["completed_usage"], 12)
        self.assertEqual(len(acceptance["completed_items"]), 1)
        self.assertEqual(acceptance["completed_items"][0]["duplicate_receipts"], 1)

    def test_conflicting_receipts_are_flagged_and_count_max(self):
        self._publish()
        self._distribute(12, "A1")
        self._receipt(12, "A1")
        conflict = self._receipt(8, "A1")
        self.assertTrue(conflict["conflict"])
        acceptance = build_education_usage_acceptance(YEAR)
        self.assertEqual(acceptance["completed_items"][0]["usage"], 12)
        self.assertEqual(acceptance["completed_items"][0]["conflict_receipts"], 1)


class TestNoDistributionEvidence(EducationUsageBase):
    """没有实际发放证据不得计为用量。"""

    def test_receipt_without_distribution_is_not_usage(self):
        self._publish()
        self._receipt(6, "A9")
        acceptance = build_education_usage_acceptance(YEAR)
        self.assertEqual(acceptance["summary"]["completed_usage"], 0)
        self.assertEqual(acceptance["summary"]["unverified_activities"], 1)
        item = acceptance["unverified_items"][0]
        self.assertEqual(item["usage"], 0)
        self.assertEqual(item["counter_evidence_quantity"], 6)

    def test_blocked_distribution_never_counts_as_evidence(self):
        self._publish()
        self._takedown()
        self._distribute(3, "A2")
        self._receipt(3, "A2")
        acceptance = build_education_usage_acceptance(YEAR)
        self.assertEqual(acceptance["summary"]["completed_usage"], 0, "驳回的新发不能作为发放证据")
        self.assertEqual(acceptance["summary"]["unverified_activities"], 1)


class TestAnnualSummarySnapshot(EducationUsageBase):
    """已发布年报兼容历史凭据并冻结当时口径。"""

    def _annual_entry(self, year: int) -> dict:
        rows = store.rows("annual_summary")
        new_id = max(int(row.get("id", 0)) for row in rows) + 1
        entry = {
            "id": new_id,
            "status": "编制中",
            "pending": True,
            "abnormal": False,
            "报告年份": str(year),
            "覆盖物种": "目标物种",
            "主要发现": "全年汇总",
            "数据总量": "0",
            "保护建议": "持续监测",
            "编制人": "编制员",
            "报告状态": "编制中",
            "备注说明": "",
        }
        rows.append(entry)
        return entry

    def test_publish_freezes_snapshot_even_if_receipts_change_later(self):
        self._publish()
        self._distribute(12, "A1")
        entry = self._annual_entry(YEAR)
        summary_svc = service_for("annual_summary")
        summary_svc.run_action(entry["id"], "发布报告")
        frozen = published_usage_snapshot(entry)
        self.assertIsNotNone(frozen, "发布报告应冻结宣教使用归档快照")
        self.assertEqual(frozen["open_items"][0]["supplement_quantity"], 12)

        # 发布之后补交回执：已发布年报里的口径保持不变。
        self._receipt(12, "A1")
        self.assertEqual(published_usage_snapshot(entry)["open_items"][0]["supplement_quantity"], 12)
        self.assertEqual(published_usage_snapshot(entry)["completed_items"], [])
        live = build_education_usage_acceptance(YEAR)
        self.assertEqual(live["summary"]["completed_usage"], 12)

    def test_historical_snapshot_is_readable(self):
        legacy = {
            "snapshot_at": "2025-12-31",
            "year": 2025,
            "已完成活动": [
                {"活动名称": "旧年宣讲", "实际使用次数": 8, "资料出处": "public_education#2"}
            ],
            "待补收项": [
                {"活动名称": "旧年补收", "待补收数量": 3, "资料出处": "public_education#3"}
            ],
        }
        entry = {"id": 999, "报告年份": "2025", "status": "已发布", "宣教使用归档快照": legacy}
        snapshot = published_usage_snapshot(entry)
        self.assertEqual(snapshot["completed_items"][0]["activity_name"], "旧年宣讲")
        self.assertEqual(snapshot["completed_items"][0]["usage"], 8)
        self.assertEqual(snapshot["completed_items"][0]["material_source"], "public_education#2")
        self.assertEqual(snapshot["open_items"][0]["supplement_quantity"], 3)

    def test_legacy_distribution_fields_are_accepted(self):
        usage_archive.import_legacy_distributions([
            {"资料编号": self.material_id, "活动名称": "历史活动", "使用次数": 4, "发放日期": f"{YEAR}-03-01"}
        ])
        acceptance = build_education_usage_acceptance(YEAR)
        self.assertEqual(acceptance["summary"]["open_activities"], 1)
        self.assertEqual(acceptance["open_items"][0]["distributed_quantity"], 4)


class TestDecision(EducationUsageBase):
    """编制员按受理结果签认或交接。"""

    def test_sign_off_completed_activity(self):
        self._publish()
        self._distribute(12, "A1")
        self._receipt(12, "A1")
        result = usage_archive.record_decision({
            "year": YEAR,
            "material_id": self.material_id,
            "activity_id": "A1",
            "decision": "签认",
            "decided_by": "编制员",
        })
        self.assertTrue(result["ok"])
        acceptance = build_education_usage_acceptance(YEAR)
        self.assertTrue(acceptance["completed_items"][0]["signed_off"])

    def test_handover_open_activity_to_collector(self):
        self._publish()
        self._distribute(12, "A1")
        self._receipt(5, "A1")
        result = usage_archive.record_decision({
            "year": YEAR,
            "material_id": self.material_id,
            "activity_id": "A1",
            "decision": "交接",
            "assignee": "补收人",
        })
        self.assertTrue(result["ok"])
        acceptance = build_education_usage_acceptance(YEAR)
        open_item = acceptance["open_items"][0]
        self.assertEqual(open_item["decision"]["decision"], "交接")
        self.assertEqual(open_item["decision"]["decided_by"], "补收人")
        self.assertEqual(open_item["supplement_quantity"], 7)


class TestAnnualSummaryIntegration(EducationUsageBase):
    """年度总结接口把受理结果纳入汇总。"""

    def test_annual_summary_exposes_education_usage(self):
        from app.cross_module import build_annual_summary

        self._publish()
        self._distribute(12, "A1")
        result = build_annual_summary(YEAR)
        self.assertEqual(result["summary"]["education_actual_usage"], 0)
        self.assertEqual(result["summary"]["education_supplement_quantity"], 12)
        self.assertEqual(result["education_usage"]["open_items"][0]["supplement_quantity"], 12)


if __name__ == "__main__":
    unittest.main(verbosity=2)
