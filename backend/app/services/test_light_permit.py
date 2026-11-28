"""试灯许可领域服务：按灯光点位与回路安排签发试灯许可。

- 单灯实测：一盏灯有一个接线位置即可；
- 联调验收：两盏灯同时接入两条固定照明回路；
- 临时回路单只可办单灯实测，不能办联调；
- 尚未登记回路不能按负荷为零放行，无配电点位不能领普通试灯许可，
  隔壁展位的同号回路不能代用。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services import exhibition
from app.store import store


class TestLightPermitService(BaseModuleService):
    MODULE = "test_light_permit"
    ENTITY = "试灯许可"
    OPERATION_TERM = "签发试灯许可"
    LIST_FIELDS = [
        "许可编号", "展位编号", "灯位点位", "试灯类型", "回路来源", "回路来源编号",
        "配电点位", "允许接入灯数", "关联交底", "关联临时试灯", "实测结果", "采用状态",
        "登记编号", "负责人", "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = ["许可编号", "展位编号", "灯位点位", "试灯类型"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {
        "签发试灯许可": "已确认",
        "记录单灯实测": "已确认",
        "采用单灯实测": "已确认",
        "撤回记录": "已撤回",
        "提交确认": "待确认",
    }
    NEGATIVE_ACTIONS = ["撤回记录"]
    RELATED_MODULES = ["lighting_briefing", "electrical", "temporary_circuit"]

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        normalized = exhibition.normalize_permit_payload(values)
        # 兼容前端字段名，归一化后按许可表列寄存。
        merged = {field: values.get(field, "") for field in self.LIST_FIELDS}
        for key, value in normalized.items():
            merged[key] = value
        merged["允许接入灯数"] = values.get("允许接入灯数", normalized["允许接入灯数"])
        merged["采用状态"] = values.get("采用状态") or "未实测"
        return super().create_entry(merged)

    def validate_entry(self, values: dict[str, Any]) -> list[str]:
        errors: list[str] = []
        normalized = exhibition.normalize_permit_payload(values)
        booth_no = normalized["展位编号"]
        if booth_no and store.find_booth(booth_no) is None:
            errors.append(f"展位 {booth_no} 不存在，请先登记展位")
        test_type = normalized["试灯类型"]
        if test_type not in (exhibition.SINGLE_TEST_TYPE, exhibition.JOINT_TEST_TYPE):
            errors.append(f"试灯类型 {test_type} 不在允许范围（单灯实测/联调验收）")
            return errors

        points = exhibition.parse_light_points(normalized["灯位点位"])
        required = 2 if test_type == exhibition.JOINT_TEST_TYPE else 1
        if len(points) < required:
            errors.append(f"{test_type}需要至少 {required} 个灯位，当前 {len(points)} 个")

        source = normalized["回路来源"]
        if source in ("", "待布线"):
            # 允许先登记待布线/联调单，签发时再按回路安排逐条拦。
            return errors
        if source not in (exhibition.PERMIT_SOURCE_FIXED, exhibition.PERMIT_SOURCE_TEMPORARY):
            errors.append(f"回路来源 {source} 不在允许范围（固定回路/临时回路）")
            return errors
        if not normalized["配电点位"]:
            errors.append(f"展位 {booth_no} 回路缺少配电点位，不能领普通试灯许可")
            return errors
        if not normalized["回路来源编号"]:
            errors.append("回路安排缺少回路编号，不能签发试灯许可")
            return errors

        # 登记时就按展位核对回路归属、配电点位与灯位数，禁止跨展位同号回路。
        allowance = normalized["允许接入灯数"] or required
        probe = {
            "展位编号": booth_no,
            "灯位点位": normalized["灯位点位"],
            "试灯类型": test_type,
            "回路来源": source,
            "回路来源编号": normalized["回路来源编号"],
            "配电点位": normalized["配电点位"],
            "允许接入灯数": allowance,
        }
        rows = store.rows("test_light_permit")
        temp_id = (max(int(r.get("id", 0)) for r in rows) if rows else 0) + 1_000_000
        rows.append({"id": temp_id, "status": "草稿", "pending": True, "abnormal": False, **probe})
        try:
            validation = exhibition.validate_test_light_permit(temp_id)
        finally:
            rows.pop()
        if not validation["ok"]:
            errors.append(validation["reason"])
        return errors

    def validate_action(self, entry_id: int, action: str) -> tuple[bool, str]:
        if action == "签发试灯许可":
            validation = exhibition.validate_test_light_permit(entry_id)
            if not validation["ok"]:
                return False, validation["reason"]
        elif action == "记录单灯实测":
            permit = store.find(self.MODULE, entry_id)
            if permit is None:
                return False, "试灯许可不存在"
            if str(permit.get("试灯类型", "")) != exhibition.SINGLE_TEST_TYPE:
                return False, "只有单灯实测许可可以记录单灯实测结果"
        elif action == "采用单灯实测":
            permit = store.find(self.MODULE, entry_id)
            if permit is None:
                return False, "试灯许可不存在"
            if str(permit.get("试灯类型", "")) != exhibition.JOINT_TEST_TYPE:
                return False, "只有联调验收许可可以采用单灯实测"
            if not str(permit.get("关联临时试灯", "")).strip():
                return False, "请先指定要采用的单灯实测许可"
        return True, ""

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        if action == "签发试灯许可":
            result = exhibition.issue_test_light_permit(entry_id)
            return (result.get("permit"), result.get("reason", "")) if result["ok"] \
                else (None, result["reason"])

        if action == "记录单灯实测":
            permit = store.find(self.MODULE, entry_id)
            if permit is None:
                return None, "试灯许可不存在"
            result_text = str(permit.get("实测结果", "")).strip() or "色温实测完成（现场登记）"
            result = exhibition.complete_single_test(
                entry_id, result_text, distribution_point=str(permit.get("配电点位", "")))
            return (result.get("permit"), result.get("reason", "")) if result["ok"] \
                else (None, result["reason"])

        if action == "采用单灯实测":
            permit = store.find(self.MODULE, entry_id)
            if permit is None:
                return None, "试灯许可不存在"
            linked = str(permit.get("关联临时试灯", "")).strip()
            single = None
            for candidate in store.booth_test_light_permits(str(permit.get("展位编号", ""))):
                if str(candidate.get("许可编号", "")) == linked or str(candidate.get("id")) == linked:
                    single = candidate
                    break
            if single is None:
                return None, f"找不到关联的单灯实测许可 {linked}"
            result = exhibition.adopt_single_test_for_joint(entry_id, int(single.get("id", 0)))
            return (result.get("permit"), result.get("reason", "")) if result["ok"] \
                else (None, result["reason"])

        return super().run_action(entry_id, action)

    def domain_snapshot(self) -> dict[str, Any]:
        base = super().domain_snapshot()
        rows = store.rows(self.MODULE)
        issued = [r for r in rows if r.get("status") == "已确认"]
        base["issued_count"] = len(issued)
        base["joint_count"] = sum(
            1 for r in rows if str(r.get("试灯类型", "")) == exhibition.JOINT_TEST_TYPE
        )
        base["single_tested_count"] = sum(
            1 for r in rows if str(r.get("实测结果", "")).strip()
        )
        base["invalidated_count"] = sum(
            1 for r in rows if str(r.get("采用状态", "")) == "已失效"
        )
        return base
