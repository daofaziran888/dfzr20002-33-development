"""临时回路单领域服务：现场临时接线依据，一次只可接一盏灯。

临时回路单是固定布线缺项时的过渡手段：
- 必须有配电点位，安全核验通过后才可核验；
- 只可作为单灯实测的接线依据，不能用于联调验收、也不能并接第二盏灯；
- 固定回路补登记并核验后，临时回路单自动作废。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services import exhibition
from app.store import store


class TemporaryCircuitService(BaseModuleService):
    MODULE = "temporary_circuit"
    ENTITY = "临时回路单"
    OPERATION_TERM = "核验临时回路"
    LIST_FIELDS = [
        "回路单编号", "所属展位", "配电点位", "额定功率", "允许接入灯数",
        "安全核验", "关联固定回路", "登记编号", "负责人", "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = ["回路单编号", "所属展位", "配电点位", "额定功率"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"核验临时回路": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = []
    RELATED_MODULES = ["electrical", "lighting"]

    def validate_entry(self, values: dict[str, Any]) -> list[str]:
        errors: list[str] = []
        booth_no = str(values.get("所属展位", "")).strip()
        if booth_no and store.find_booth(booth_no) is None:
            errors.append(f"所属展位 {booth_no} 不存在，请先登记展位")
        if not str(values.get("配电点位", "")).strip():
            errors.append("临时回路单必须填写配电点位，否则不能领试灯许可")
        try:
            power = float(str(values.get("额定功率", "0")).replace("kW", "").replace("W", "").strip())
            if power <= 0:
                errors.append("额定功率必须大于0")
        except (ValueError, AttributeError):
            errors.append("额定功率格式不正确")
        try:
            allowance = int(str(values.get("允许接入灯数", "1")).strip() or "1")
        except ValueError:
            errors.append("允许接入灯数格式不正确")
            allowance = 1
        if allowance != 1:
            errors.append("临时回路单一次只可接一盏灯，允许接入灯数必须为 1")
        return errors

    def validate_action(self, entry_id: int, action: str) -> tuple[bool, str]:
        if action == "核验临时回路":
            validation = exhibition.validate_temporary_circuit_signoff(entry_id)
            if not validation["ok"]:
                return False, validation["reason"]
        return True, ""

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        if action == "核验临时回路":
            entry = store.find(self.MODULE, entry_id)
            if entry is None:
                return None, "临时回路单不存在"
            validation = exhibition.validate_temporary_circuit_signoff(entry_id)
            if not validation["ok"]:
                return None, validation["reason"]
            # 现场以安全巡检结论核验时，把结论写回临时回路单。
            if validation.get("stamp"):
                entry["安全核验"] = validation["stamp"]
            return super().run_action(entry_id, action)
        return super().run_action(entry_id, action)

    def domain_snapshot(self) -> dict[str, Any]:
        base = super().domain_snapshot()
        rows = store.rows(self.MODULE)
        usable = [
            r for r in rows
            if r.get("status") == "已确认"
            and str(r.get("安全核验", "")) == "已通过"
            and not r.get("replaced_by")
        ]
        base["usable_count"] = len(usable)
        base["superseded_count"] = sum(1 for r in rows if r.get("replaced_by"))
        return base
