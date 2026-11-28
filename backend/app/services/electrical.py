"""用电配置领域服务：功率校验、展位负荷比对、断路器型号合规检查。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store
from app.services import exhibition


class ElectricalService(BaseModuleService):
    MODULE = "electrical"
    ENTITY = "用电回路"
    OPERATION_TERM = "核验用电"
    LIST_FIELDS = ["回路编号", "额定功率", "所属展位", "断路器型号", "回路用途", "配电点位",
                   "允许接入灯数", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["回路编号", "额定功率", "所属展位"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"核验用电": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = []
    RELATED_MODULES = ["booth", "design", "lighting_briefing", "test_light_permit"]

    def validate_entry(self, values: dict[str, Any]) -> list[str]:
        errors: list[str] = []
        booth_no = str(values.get("所属展位", "")).strip()
        if booth_no:
            booth = store.find_booth(booth_no)
            if booth is None:
                errors.append(f"所属展位 {booth_no} 不存在，请先登记展位")
        try:
            power = float(str(values.get("额定功率", "0")).replace("kW", "").replace("W", "").strip())
            if power <= 0:
                errors.append("额定功率必须大于0")
        except (ValueError, AttributeError):
            errors.append("额定功率格式不正确")
        return errors

    def validate_action(self, entry_id: int, action: str) -> tuple[bool, str]:
        if action == "核验用电":
            entry = store.find(self.MODULE, entry_id)
            if entry is None:
                return False, "用电回路不存在"
            # 照明回路要能安排试灯，必须有配电点位；没有配电点位不能领普通试灯许可。
            if str(entry.get("回路用途", "")) == "照明" and not str(entry.get("配电点位", "")).strip():
                return False, f"回路 {entry.get('回路编号', '')} 缺少配电点位，不能安排试灯许可"
            booth_no = str(entry.get("所属展位", ""))
            if booth_no:
                result = exhibition.check_electrical_quota(booth_no)
                if not result["ok"]:
                    return False, result["reason"]
        return True, ""

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        if action == "核验用电":
            entry = store.find(self.MODULE, entry_id)
            if entry is None:
                return None, "用电回路不存在"
            # 先做通用校验（含功率配额），通过后再补登记固定回路并作废临时回路单。
            allowed, reason = self.validate_action(entry_id, action)
            if not allowed:
                return None, reason
            result = super().run_action(entry_id, action)
            invalidated = []
            if result[0] is not None and str(entry.get("回路用途", "")) == "照明":
                invalidated = exhibition.supersede_temporary_circuits(
                    str(entry.get("所属展位", "")), entry_id)
            if invalidated:
                return result[0], f"{result[1]}；临时回路单及依赖许可已失效"
            return result
        return super().run_action(entry_id, action)

    def domain_snapshot(self) -> dict[str, Any]:
        base = super().domain_snapshot()
        rows = store.rows(self.MODULE)
        confirmed = [r for r in rows if r.get("status") == "已确认"]
        total_power = 0.0
        for c in confirmed:
            try:
                total_power += float(str(c.get("额定功率", "0")).replace("kW", "").replace("W", "").strip())
            except (ValueError, AttributeError):
                pass
        base["total_circuit_power"] = total_power
        base["lighting_circuit_count"] = sum(
            1 for r in confirmed if str(r.get("回路用途", "")) == "照明"
        )
        return base