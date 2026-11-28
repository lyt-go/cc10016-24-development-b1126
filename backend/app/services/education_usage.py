"""宣教使用归档凭据与年度总结交割引擎。

业务背景
--------
宣教资料下架（``已下架``）时，当天已经领出去、还在现场发放或等待核对的活
动会形成“在途发放”。以前下架动作只改状态，没有凭据能把在途发放结清，年度
总结也就收不到真实的“活动实际使用次数”。

本引擎补上这一层：

* ``登记发放``：资料处于 ``已发布`` 时登记实际领出发放的数量，这是用量证据。
  下架生效后不再允许对外新发，尝试登记会被驳回并留痕，但不计入用量。
* ``交回使用凭据``：活动完成后交回实际使用确认。资料即使已经下架，也仍然可以
  为“已完成活动”补交回执。
* ``年度总结受理``：以宣教使用归档凭据汇总实际用量。同一活动的多份回执只核销
  一次实际派发量；没有实际发放证据的回执不计用量；未结项的活动给出还需补收的
  回执数量，供编制员签认或交接给补收人。
* ``发布报告快照``：年报发布时冻结当时纳入的活动、用量与资料出处，之后回执再
  变化也不影响已发布年报；历史格式的发放凭据在读取时做字段兼容。

数据仍保存在进程内存里，与 ``store`` 的其他模块隔离，避免把辅助凭据当成第 19
个业务模块暴露给通用资源路由。所有写操作加锁，保证同一活动并发上报两份回执时
只有一份被核销。
"""
from __future__ import annotations

import copy
import threading
from datetime import date
from typing import Any

from app.store import store

PUBLIC_EDUCATION = "public_education"

DATE_FIELDS = ("distributed_at", "used_at", "发放日期", "使用日期", "日期", "date", "提交日期")
YEAR_FIELDS = ("year", "年份", "报告年份")
MATERIAL_ID_FIELDS = ("material_id", "materialId", "资料编号", "资料ID", "资料id")
MATERIAL_NAME_FIELDS = ("material_name", "materialName", "资料名称")
ACTIVITY_ID_FIELDS = ("activity_id", "activityId", "活动编号", "活动ID", "活动id")
ACTIVITY_NAME_FIELDS = ("activity_name", "activityName", "活动名称")
QUANTITY_FIELDS = ("quantity", "数量", "使用次数", "usage_count", "usage", "count")
DISTRIBUTOR_FIELDS = ("operator", "发放人", "领取人", "经办人", "distributed_by")
SUBMITTER_FIELDS = ("submitted_by", "提交人", "回执人", "确认人", "operator")
STATUS_FIELDS = ("status", "状态", "凭据状态")

VALID_EVIDENCE_STATUSES = ("有效", "在途", "已归档", "已发放", "已使用", "已核销", "已领用", "已提交", "已确认")
DUPLICATE_STATUS = "重复凭据"
CONFLICT_STATUS = "数量冲突"
BLOCKED_STATUS = "已驳回"

VALID_DECISIONS = ("签认", "交接")


def first(record: dict[str, Any], names: tuple[str, ...], default: Any = None) -> Any:
    for name in names:
        if name in record:
            value = record[name]
            if value is not None and str(value).strip() != "":
                return value
    return default


def as_int(value: Any, default: int = 0) -> int:
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return default


def parse_year(*values: Any) -> int | None:
    for value in values:
        if value is None or str(value).strip() == "":
            continue
        text = str(value).strip()
        for token in ("-", "/", "."):
            if token in text:
                head = text.split(token)[0]
                if head.isdigit():
                    return int(head)
        if text.isdigit() and len(text) >= 4:
            return int(text)
    return None


def today() -> str:
    return date.today().isoformat()


def material_status(material: dict[str, Any] | None) -> str:
    if not material:
        return ""
    return str(material.get("status") or material.get("报告状态") or "")


def normalize_evidence(raw: dict[str, Any], *, kind: str) -> dict[str, Any]:
    """把历史发放凭据的别名字段收敛成统一结构（只读兼容，不改原始数据）。"""
    material_id = first(raw, MATERIAL_ID_FIELDS)
    material_name = str(first(raw, MATERIAL_NAME_FIELDS, default="") or "")
    quantity = as_int(first(raw, QUANTITY_FIELDS, default=0))
    when = str(first(raw, DATE_FIELDS, default="") or "")
    year = parse_year(first(raw, YEAR_FIELDS), when)
    status = str(first(raw, STATUS_FIELDS, default="") or "")
    if not status:
        status = "有效"
    if status in ("已发放", "已使用", "已核销", "已领用", "已提交", "已确认"):
        status = "有效"

    activity_id = first(raw, ACTIVITY_ID_FIELDS)
    activity_name = str(first(raw, ACTIVITY_NAME_FIELDS, default="") or "")
    explicit_key = str(raw.get("activity_key") or "").strip()
    if explicit_key:
        activity_key = explicit_key
    elif activity_id is not None and str(activity_id).strip() != "":
        activity_key = f"id:{str(activity_id).strip()}"
    elif activity_name:
        activity_key = f"name:{activity_name}"
    else:
        activity_key = f"legacy:{raw.get('id')}"

    return {
        "id": as_int(raw.get("id")),
        "kind": kind,
        "material_id": as_int(material_id, 0) or None,
        "material_name": material_name,
        "activity_key": activity_key,
        "activity_id": activity_id,
        "activity_name": activity_name,
        "quantity": quantity,
        "date": when,
        "year": year,
        "operator": str(first(raw, DISTRIBUTOR_FIELDS if kind == "distribution" else SUBMITTER_FIELDS, default="") or ""),
        "status": status,
        "reason": str(raw.get("reason") or raw.get("原因") or ""),
        "raw": raw,
    }


def material_provenance(material: dict[str, Any] | None, fallback_id: Any, fallback_name: Any) -> dict[str, Any]:
    """资料出处：年报里要能追溯到当时用的是哪份宣教资料。"""
    if material:
        mid = as_int(material.get("id"))
        return {
            "material_id": mid,
            "material_name": str(material.get("资料名称", "")),
            "material_source": f"{PUBLIC_EDUCATION}#{mid}",
            "material_status": material_status(material),
            "material_creator": str(material.get("制作人", "")),
            "material_published_at": str(material.get("发布日期", "")),
        }
    mid = as_int(fallback_id, 0)
    return {
        "material_id": mid or None,
        "material_name": str(fallback_name or ""),
        "material_source": f"{PUBLIC_EDUCATION}#{mid}" if mid else "",
        "material_status": "",
        "material_creator": "",
        "material_published_at": "",
    }


class EducationUsageArchive:
    """宣教发放、使用回执、受理结果与发布快照的内存仓库。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._distributions: list[dict[str, Any]] = []
        self._receipts: list[dict[str, Any]] = []
        self._takedown_batches: list[dict[str, Any]] = []
        self._decisions: dict[tuple[Any, Any, str], dict[str, Any]] = {}
        self._next_id = 1

    # ------------------------------------------------------------------ 工具
    def reset(self) -> None:
        """清空归档（测试与本地演示可复现）。"""
        with self._lock:
            self._distributions.clear()
            self._receipts.clear()
            self._takedown_batches.clear()
            self._decisions.clear()
            self._next_id = 1

    def _new_id(self) -> int:
        value = self._next_id
        self._next_id += 1
        return value

    def _resolve_material(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        material_id = first(payload, MATERIAL_ID_FIELDS)
        if material_id is not None and str(material_id).strip() != "":
            material = store.find(PUBLIC_EDUCATION, as_int(material_id, -1))
            if material is not None:
                return material
        name = str(first(payload, MATERIAL_NAME_FIELDS, default="") or "").strip()
        if name:
            for row in store.rows(PUBLIC_EDUCATION):
                if str(row.get("资料名称", "")) == name:
                    return row
        return None

    @staticmethod
    def _activity(raw: dict[str, Any]) -> tuple[Any, str, str]:
        norm = normalize_evidence(raw, kind="distribution")
        return norm["activity_id"], norm["activity_name"], norm["activity_key"]

    # -------------------------------------------------------------- 发放登记
    def register_distribution(self, payload: dict[str, Any]) -> dict[str, Any]:
        """登记一次实际发放。只有 ``已发布`` 的资料能对外新发。"""
        with self._lock:
            material = self._resolve_material(payload)
            quantity = as_int(first(payload, QUANTITY_FIELDS, default=0))
            when = str(first(payload, DATE_FIELDS, default="") or "") or today()
            year = parse_year(first(payload, YEAR_FIELDS), when)
            activity_id, activity_name, activity_key = self._activity(payload)
            provenance = material_provenance(
                material,
                first(payload, MATERIAL_ID_FIELDS),
                first(payload, MATERIAL_NAME_FIELDS, default=""),
            )

            if material is None and not provenance["material_name"]:
                return {"ok": False, "message": "未找到对应宣教资料，无法登记发放", "record": None}
            if quantity <= 0:
                return {"ok": False, "message": "发放数量必须大于 0", "record": None}

            status = material_status(material)
            blocked = status != "已发布"
            record = {
                "id": self._new_id(),
                **provenance,
                "activity_id": activity_id,
                "activity_name": activity_name,
                "activity_key": activity_key,
                "quantity": quantity,
                "date": when,
                "year": year,
                "operator": str(first(payload, DISTRIBUTOR_FIELDS, default="") or ""),
                "status": BLOCKED_STATUS if blocked else "有效",
                "reason": (
                    f"资料当前状态为{status or '未知'}，下架生效后不能对外新发"
                    if blocked else str(first(payload, ("remark", "备注说明"), default="") or "")
                ),
                "created_at": today(),
            }
            self._distributions.append(record)
            if blocked:
                return {
                    "ok": False,
                    "blocked": True,
                    "message": record["reason"],
                    "record": copy.deepcopy(record),
                }
            return {
                "ok": True,
                "blocked": False,
                "message": f"已登记发放 {quantity} 份",
                "record": copy.deepcopy(record),
            }

    def import_legacy_distributions(self, records: list[dict[str, Any]]) -> dict[str, Any]:
        """导入历史发放凭据（兼容别名字段），供已发布年报沿用当时的纳入范围。"""
        with self._lock:
            imported = 0
            for raw in records or []:
                norm = normalize_evidence(raw, kind="distribution")
                if norm["quantity"] <= 0:
                    continue
                record = {
                    "id": self._new_id(),
                    **material_provenance(self._resolve_material({**raw, **norm}), norm["material_id"], norm["material_name"]),
                    "activity_id": norm["activity_id"],
                    "activity_name": norm["activity_name"],
                    "activity_key": norm["activity_key"],
                    "quantity": norm["quantity"],
                    "date": norm["date"],
                    "year": norm["year"],
                    "operator": norm["operator"],
                    "status": "有效",
                    "reason": "历史凭据导入",
                    "legacy": True,
                    "raw": copy.deepcopy(raw),
                    "created_at": today(),
                }
                self._distributions.append(record)
                imported += 1
            return {"ok": True, "imported": imported}

    # -------------------------------------------------------------- 使用回执
    def submit_receipt(self, payload: dict[str, Any]) -> dict[str, Any]:
        """交回活动实际使用凭据；资料已下架也接受，供已完成活动结清在途发放。"""
        with self._lock:
            material = self._resolve_material(payload)
            quantity = as_int(first(payload, QUANTITY_FIELDS, default=0))
            when = str(first(payload, DATE_FIELDS, default="") or "") or today()
            year = parse_year(first(payload, YEAR_FIELDS), when)
            activity_id, activity_name, activity_key = self._activity(payload)
            provenance = material_provenance(
                material,
                first(payload, MATERIAL_ID_FIELDS),
                first(payload, MATERIAL_NAME_FIELDS, default=""),
            )
            if material is None and not provenance["material_name"]:
                return {"ok": False, "message": "未找到对应宣教资料，无法登记使用回执", "record": None}
            if quantity <= 0:
                return {"ok": False, "message": "使用数量必须大于 0", "record": None}

            key = (provenance["material_id"], activity_key)
            same_activity = [
                normalize_evidence(item, kind="receipt")
                for item in self._receipts
                if (item["material_id"], item["activity_key"]) == key
                and item["status"] in ("有效", DUPLICATE_STATUS, CONFLICT_STATUS)
            ]
            duplicate = any(
                item["quantity"] == quantity and item["status"] == "有效"
                for item in same_activity
            )
            conflict = (
                bool(same_activity)
                and not duplicate
                and all(item["quantity"] != quantity for item in same_activity)
            )

            record = {
                "id": self._new_id(),
                **provenance,
                "activity_id": activity_id,
                "activity_name": activity_name,
                "activity_key": activity_key,
                "quantity": quantity,
                "date": when,
                "year": year,
                "operator": str(first(payload, SUBMITTER_FIELDS, default="") or ""),
                "status": DUPLICATE_STATUS if duplicate else (CONFLICT_STATUS if conflict else "有效"),
                "reason": (
                    "同一活动已有相同数量回执，只核销一次实际派发量"
                    if duplicate else ("同一活动回执数量不一致，待核对" if conflict else "")
                ),
                "created_at": today(),
            }
            self._receipts.append(record)
            message = (
                "重复回执已登记，按同一活动只核销一次"
                if duplicate else ("回执数量与同活动已有回执不一致，已标记冲突" if conflict else f"已收悉使用回执 {quantity} 份")
            )
            return {
                "ok": True,
                "duplicate": duplicate,
                "conflict": conflict,
                "message": message,
                "record": copy.deepcopy(record),
            }

    # -------------------------------------------------------------- 下架归档
    def archive_on_takedown(self, material_id: int, archived_at: str | None = None) -> dict[str, Any]:
        """下架时固化在途发放，生成可结清的宣教使用归档凭据。"""
        with self._lock:
            material = store.find(PUBLIC_EDUCATION, material_id)
            if material is None:
                return {"ok": False, "message": f"宣教资料 {material_id} 不存在", "batch": None}
            valid = [
                normalize_evidence(item, kind="distribution")
                for item in self._distributions
                if item["material_id"] == material_id and item["status"] == "有效"
            ]
            receipts = [normalize_evidence(item, kind="receipt") for item in self._receipts]
            items: list[dict[str, Any]] = []
            for activity_key in sorted({item["activity_key"] for item in valid}):
                tied = [item for item in valid if item["activity_key"] == activity_key]
                distributed = sum(item["quantity"] for item in tied)
                certified = max(
                    (r["quantity"] for r in receipts
                     if r["material_id"] == material_id
                     and r["activity_key"] == activity_key
                     and r["status"] == "有效"),
                    default=0,
                )
                items.append({
                    "activity_key": activity_key,
                    "activity_id": tied[0]["activity_id"],
                    "activity_name": tied[0]["activity_name"],
                    "distributed_quantity": distributed,
                    "receipt_quantity": min(distributed, certified),
                    "supplement_quantity": max(distributed - certified, 0),
                })
            batch = {
                "id": self._new_id(),
                "material_id": material_id,
                "material_name": str(material.get("资料名称", "")),
                "material_source": f"{PUBLIC_EDUCATION}#{material_id}",
                "archived_at": archived_at or today(),
                "items": items,
                "in_transit_quantity": sum(item["distributed_quantity"] for item in items),
                "supplement_quantity": sum(item["supplement_quantity"] for item in items),
                "status": "待结清" if any(item["supplement_quantity"] for item in items) else "已结清",
            }
            self._takedown_batches.append(batch)
            return {"ok": True, "message": "已生成宣教使用归档凭据", "batch": copy.deepcopy(batch)}

    # -------------------------------------------------------------- 年度受理
    def acceptance(self, year: int | None = None) -> dict[str, Any]:
        """年度总结受理：按归档凭据汇总实际用量，列出完成项与待补收数量。"""
        with self._lock:
            groups: dict[tuple[Any, str], dict[str, Any]] = {}

            def group_for(material_id: Any, activity_key: str) -> dict[str, Any]:
                key = (material_id, activity_key)
                if key not in groups:
                    groups[key] = {
                        "material_id": material_id,
                        "activity_key": activity_key,
                        "activity_id": None,
                        "activity_name": "",
                        "material_name": "",
                        "material_source": "",
                        "distributed_quantity": 0,
                        "certified_quantity": 0,
                        "duplicate_receipts": 0,
                        "conflict_receipts": 0,
                        "blocked_attempts": 0,
                        "blocked_quantity": 0,
                        "_dist_years": [],
                        "_receipt_years": [],
                    }
                return groups[key]

            # 实际发放证据：只认有效发放；被驳回的下架后新发不计用量，单列留痕。
            for item in self._distributions:
                norm = normalize_evidence(item, kind="distribution")
                group = group_for(norm["material_id"], norm["activity_key"])
                group["activity_id"] = group["activity_id"] or norm["activity_id"]
                group["activity_name"] = group["activity_name"] or norm["activity_name"]
                group["material_name"] = group["material_name"] or norm["material_name"]
                if norm["status"] in VALID_EVIDENCE_STATUSES:
                    group["distributed_quantity"] += norm["quantity"]
                    if norm["year"] is not None:
                        group["_dist_years"].append(norm["year"])
                elif norm["status"] == BLOCKED_STATUS:
                    group["blocked_attempts"] += 1
                    group["blocked_quantity"] += norm["quantity"]

            # 使用回执：同一活动按最大有效回执核销一次，重复/冲突只留痕。
            for item in self._receipts:
                norm = normalize_evidence(item, kind="receipt")
                group = group_for(norm["material_id"], norm["activity_key"])
                group["activity_id"] = group["activity_id"] or norm["activity_id"]
                group["activity_name"] = group["activity_name"] or norm["activity_name"]
                group["material_name"] = group["material_name"] or norm["material_name"]
                if norm["year"] is not None:
                    group["_receipt_years"].append(norm["year"])
                if norm["status"] == "有效":
                    group["certified_quantity"] = max(group["certified_quantity"], norm["quantity"])
                elif norm["status"] == DUPLICATE_STATUS:
                    group["duplicate_receipts"] += 1
                elif norm["status"] == CONFLICT_STATUS:
                    group["conflict_receipts"] += 1

            completed: list[dict[str, Any]] = []
            open_items: list[dict[str, Any]] = []
            unverified: list[dict[str, Any]] = []
            for group in groups.values():
                dist_years = sorted(set(group.pop("_dist_years")))
                receipt_years = sorted(set(group.pop("_receipt_years")))
                # 活动归属以实际发放年份为准；跨年补交的回执只结清原发放年度，
                # 不会在下一年重复列入。只有回执、没有发放证据的才按回执年份单列。
                years = dist_years or receipt_years
                group["year"] = years[0] if years else None
                years_field = years
                group["receipt_years"] = receipt_years

                material = store.find(PUBLIC_EDUCATION, group["material_id"]) if group["material_id"] else None
                provenance = material_provenance(material, group["material_id"], group["material_name"])
                group["material_name"] = provenance["material_name"] or group["material_name"]
                group["material_source"] = provenance["material_source"] or ""
                group["material_status"] = provenance["material_status"]
                group["material_creator"] = provenance["material_creator"]
                group["material_published_at"] = provenance["material_published_at"]

                distributed = group["distributed_quantity"]
                certified = group["certified_quantity"]

                if distributed <= 0 and certified > 0:
                    unverified.append({
                        **group,
                        "years": years_field,
                        "usage": 0,
                        "supplement_quantity": 0,
                        "counter_evidence_quantity": certified,
                        "status": "不计用量",
                        "reason": "没有实际发放证据，回执不得计为用量",
                    })
                    continue
                if distributed <= 0:
                    continue

                usage = min(distributed, certified)
                remaining = max(distributed - certified, 0)
                entry = {**group, "years": years_field, "usage": usage}
                if certified <= 0:
                    open_items.append({
                        **entry,
                        "supplement_quantity": remaining,
                        "counter_evidence_quantity": 0,
                        "status": "待补收",
                        "reason": "已实际发放但缺少活动回执",
                    })
                elif remaining > 0:
                    open_items.append({
                        **entry,
                        "supplement_quantity": remaining,
                        "counter_evidence_quantity": 0,
                        "status": "待补收",
                        "reason": "活动回执数量不足",
                    })
                else:
                    completed.append({
                        **entry,
                        "supplement_quantity": 0,
                        "counter_evidence_quantity": 0,
                        "status": "已结项",
                        "reason": "",
                    })

            def in_year(item: dict[str, Any]) -> bool:
                if year is None:
                    return True
                years = item.get("years") or []
                return not years or int(year) in [int(y) for y in years]

            completed = [item for item in completed if in_year(item)]
            open_items = [item for item in open_items if in_year(item)]
            unverified = [item for item in unverified if in_year(item)]

            for item in (*completed, *open_items, *unverified):
                decision = self._decision_for(year if year is not None else item.get("year"), item["material_id"], item["activity_key"])
                item["decision"] = decision
                item["signed_off"] = bool(
                    decision
                    and decision.get("decision") == "签认"
                    and item["status"] == "已结项"
                )

            # 下架归档凭据按当前回执重算结清状态，便于编制员看到最新进度。
            batches = [
                self._refresh_batch(batch) for batch in self._takedown_batches
                if year is None or parse_year(batch.get("archived_at")) == int(year)
            ]

            blocked = []
            for item in self._distributions:
                norm = normalize_evidence(item, kind="distribution")
                if norm["status"] == BLOCKED_STATUS and (year is None or norm["year"] == int(year)):
                    blocked.append({**copy.deepcopy(norm), "raw": copy.deepcopy(norm["raw"])})

            return {
                "ok": True,
                "year": year,
                "summary": {
                    "completed_activities": len(completed),
                    "completed_usage": sum(item["usage"] for item in completed),
                    "open_activities": len(open_items),
                    "supplement_quantity": sum(item["supplement_quantity"] for item in open_items),
                    "unverified_activities": len(unverified),
                    "unverified_claim_quantity": sum(item["counter_evidence_quantity"] for item in unverified),
                    "blocked_attempts": len(blocked),
                    "blocked_quantity": sum(item["quantity"] for item in blocked),
                },
                "completed_items": completed,
                "open_items": open_items,
                "unverified_items": unverified,
                "takedown_batches": batches,
                "blocked_distributions": blocked,
            }

    def _refresh_batch(self, batch: dict[str, Any]) -> dict[str, Any]:
        """按最新回执重算归档凭据的已核销与待补收数量。"""
        refreshed = copy.deepcopy(batch)
        receipts = [normalize_evidence(item, kind="receipt") for item in self._receipts]
        for item in refreshed["items"]:
            certified = max(
                (r["quantity"] for r in receipts
                 if r["material_id"] == refreshed["material_id"]
                 and r["activity_key"] == item["activity_key"]
                 and r["status"] == "有效"),
                default=0,
            )
            item["receipt_quantity"] = min(item["distributed_quantity"], certified)
            item["supplement_quantity"] = max(item["distributed_quantity"] - certified, 0)
        refreshed["supplement_quantity"] = sum(item["supplement_quantity"] for item in refreshed["items"])
        refreshed["status"] = "待结清" if refreshed["supplement_quantity"] else "已结清"
        return refreshed

    # -------------------------------------------------------------- 编制决策
    def record_decision(self, payload: dict[str, Any]) -> dict[str, Any]:
        """编制员按受理结果决定签认本年的使用，或交接给补收人。"""
        with self._lock:
            decision = str(first(payload, ("decision", "决定", "处理"), default="") or "").strip()
            if decision not in VALID_DECISIONS:
                return {"ok": False, "message": f"处理方式只能是{'/'.join(VALID_DECISIONS)}", "decision": None}
            material = self._resolve_material(payload)
            if material is None:
                return {"ok": False, "message": "未找到对应宣教资料", "decision": None}
            year = parse_year(first(payload, YEAR_FIELDS))
            activity_id, activity_name, activity_key = self._activity(payload)
            record = {
                "year": year,
                "material_id": as_int(material.get("id")),
                "material_name": str(material.get("资料名称", "")),
                "activity_key": activity_key,
                "activity_id": activity_id,
                "activity_name": activity_name,
                "decision": decision,
                "decided_by": str(first(payload, ("decided_by", "编制人", "签认人", "assignee", "补收人"), default="") or ""),
                "note": str(first(payload, ("note", "备注", "备注说明"), default="") or ""),
                "material_source": f"{PUBLIC_EDUCATION}#{as_int(material.get('id'))}",
                "decided_at": str(first(payload, DATE_FIELDS, default="") or "") or today(),
            }
            self._decisions[(year, record["material_id"], activity_key)] = record
            return {"ok": True, "message": f"已{decision}该活动使用", "decision": copy.deepcopy(record)}

    def _decision_for(self, year: Any, material_id: Any, activity_key: str) -> dict[str, Any] | None:
        value = self._decisions.get((year, material_id, activity_key))
        return copy.deepcopy(value) if value else None

    # -------------------------------------------------------------- 发布快照
    def snapshot(self, year: int | None) -> dict[str, Any]:
        """生成可写入已发布年报的冻结快照，保留活动、用量与资料出处。"""
        with self._lock:
            data = self.acceptance(year)
            return {
                "snapshot_at": today(),
                "year": year,
                "completed_items": copy.deepcopy(data["completed_items"]),
                "open_items": copy.deepcopy(data["open_items"]),
                "unverified_items": copy.deepcopy(data["unverified_items"]),
                "takedown_batches": copy.deepcopy(data["takedown_batches"]),
                "summary": copy.deepcopy(data["summary"]),
            }

    # -------------------------------------------------------------- 查询归档
    def list_records(self, *, year: int | None = None, material_id: int | None = None) -> dict[str, Any]:
        with self._lock:
            def keep(raw: dict[str, Any], kind: str) -> bool:
                norm = normalize_evidence(raw, kind=kind)
                if year is not None and norm["year"] not in (None, year):
                    return False
                if material_id is not None and norm["material_id"] != material_id:
                    return False
                return True

            return {
                "ok": True,
                "year": year,
                "material_id": material_id,
                "distributions": [copy.deepcopy(item) for item in self._distributions if keep(item, "distribution")],
                "receipts": [copy.deepcopy(item) for item in self._receipts if keep(item, "receipt")],
                "takedown_batches": [
                    self._refresh_batch(item) for item in self._takedown_batches
                    if (material_id is None or item["material_id"] == material_id)
                    and (year is None or parse_year(item.get("archived_at")) == int(year))
                ],
            }


usage_archive = EducationUsageArchive()


# ------------------------------------------------------------------ 跨模块入口
def register_education_distribution(payload: dict[str, Any]) -> dict[str, Any]:
    return usage_archive.register_distribution(payload)


def submit_education_usage_receipt(payload: dict[str, Any]) -> dict[str, Any]:
    return usage_archive.submit_receipt(payload)


def archive_education_usage_on_takedown(material_id: int, archived_at: str | None = None) -> dict[str, Any]:
    return usage_archive.archive_on_takedown(material_id, archived_at)


def build_education_usage_acceptance(year: int | None = None) -> dict[str, Any]:
    """年度总结受理接口：汇总实际用量、完成项和待补收数量。"""
    return usage_archive.acceptance(year)


def record_education_usage_decision(payload: dict[str, Any]) -> dict[str, Any]:
    return usage_archive.record_decision(payload)


def build_education_usage_snapshot(year: int | None) -> dict[str, Any]:
    return usage_archive.snapshot(year)


def list_education_usage_archive(*, year: int | None = None, material_id: int | None = None) -> dict[str, Any]:
    return usage_archive.list_records(year=year, material_id=material_id)


def attach_published_usage_snapshot(entry: dict[str, Any]) -> dict[str, Any]:
    """发布年报时冻结宣教使用归档；已冻结或历史快照不覆盖。"""
    if "usage_archive_snapshot" in entry or "宣教使用归档快照" in entry:
        return entry
    year = parse_year(entry.get("报告年份"), entry.get("year"))
    entry["usage_archive_snapshot"] = build_education_usage_snapshot(year)
    return entry


def published_usage_snapshot(entry: dict[str, Any]) -> dict[str, Any] | None:
    """读取已发布年报里的宣教使用快照，兼容历史发放凭据格式。"""
    raw = entry.get("usage_archive_snapshot") or entry.get("宣教使用归档快照")
    if not raw:
        return None
    return normalize_published_snapshot(raw)


HISTORICAL_COMPLETED_FIELDS = ("completed_items", "已完成活动", "完成项", "activities")
HISTORICAL_OPEN_FIELDS = ("open_items", "待补收项", "未结项", "pending_items")
HISTORICAL_USAGE_FIELDS = ("usage", "actual_usage", "实际用量", "实际使用次数")
HISTORICAL_QUANTITY_FIELDS = QUANTITY_FIELDS + ("distributed_quantity", "发放数量")


def normalize_published_snapshot(raw: dict[str, Any]) -> dict[str, Any]:
    """把已发布年报里的历史快照收敛成当前结构，保留活动、用量与资料出处。"""
    snapshot = copy.deepcopy(raw)
    completed = list(first(raw, HISTORICAL_COMPLETED_FIELDS, default=[]) or [])
    open_items = list(first(raw, HISTORICAL_OPEN_FIELDS, default=[]) or [])
    normalized_completed = []
    for item in completed:
        normalized_completed.append({
            "activity_id": first(item, ACTIVITY_ID_FIELDS),
            "activity_name": str(first(item, ACTIVITY_NAME_FIELDS, default="") or ""),
            "material_id": as_int(first(item, MATERIAL_ID_FIELDS), 0) or None,
            "material_name": str(first(item, MATERIAL_NAME_FIELDS, default="") or ""),
            "material_source": str(first(item, ("material_source", "资料出处", "来源"), default="") or ""),
            "usage": as_int(first(item, HISTORICAL_USAGE_FIELDS, default=0)),
            "supplement_quantity": as_int(first(item, ("supplement_quantity", "待补收数量"), default=0)),
            "status": str(first(item, STATUS_FIELDS, default="已结项") or "已结项"),
            "reason": str(item.get("reason") or ""),
        })
    normalized_open = []
    for item in open_items:
        normalized_open.append({
            "activity_id": first(item, ACTIVITY_ID_FIELDS),
            "activity_name": str(first(item, ACTIVITY_NAME_FIELDS, default="") or ""),
            "material_id": as_int(first(item, MATERIAL_ID_FIELDS), 0) or None,
            "material_name": str(first(item, MATERIAL_NAME_FIELDS, default="") or ""),
            "material_source": str(first(item, ("material_source", "资料出处", "来源"), default="") or ""),
            "usage": as_int(first(item, HISTORICAL_USAGE_FIELDS, default=0)),
            "supplement_quantity": as_int(first(item, ("supplement_quantity", "待补收数量"), default=0)),
            "status": str(first(item, STATUS_FIELDS, default="待补收") or "待补收"),
            "reason": str(item.get("reason") or ""),
        })
    snapshot["completed_items"] = normalized_completed
    snapshot["open_items"] = normalized_open
    snapshot.setdefault("snapshot_at", str(first(raw, ("snapshot_at", "归档时间", "日期"), default="") or ""))
    snapshot.setdefault("year", parse_year(first(raw, YEAR_FIELDS)))
    return snapshot
