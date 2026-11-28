"""灯光交底领域服务：无可用回路时的设备处理入口，把灯位点位登记成可办理结论。

灯光方案缺少可用回路时，先在这里登记交底：
- 「无可用回路」交底明确给出暂无接线位置的处理结论，不生成试灯许可；
- 「临时回路」交底绑定现场临时回路单，只支持单灯实测；
- 「固定回路」交底在固定照明回路补齐后声明可接灯位。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services import exhibition
from app.store import store


class LightingBriefingService(BaseModuleService):
    MODULE = "lighting_briefing"
    ENTITY = "灯光交底"
    OPERATION_TERM = "确认交底"
    LIST_FIELDS = [
        "交底编号", "展位编号", "灯位点位", "设备名称", "交底类型",
        "可接入灯数", "关联回路单", "登记编号", "负责人", "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = ["交底编号", "展位编号", "灯位点位", "设备名称", "交底类型"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认交底": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = []
    RELATED_MODULES = ["lighting", "electrical"]

    BRIEFING_TYPES = ("固定回路", "临时回路", "无可用回路")

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        """没有可用回路的交底允许先登记，但必须给出明确处理结论。"""
        values = dict(values)
        if not str(values.get("交底类型", "")).strip():
            values["交底类型"] = "无可用回路"
        if not str(values.get("可接入灯数", "")).strip():
            values["可接入灯数"] = 0
        if not str(values.get("交底编号", "")).strip():
            rows = store.rows("lighting_briefing")
            next_no = max((int(r.get("id", 0)) for r in rows), default=0) + 1
            values["交底编号"] = f"LBRF-{next_no:04d}"
        return super().create_entry(values)

    def validate_entry(self, values: dict[str, Any]) -> list[str]:
        errors: list[str] = []
        booth_no = str(values.get("展位编号", "")).strip()
        if booth_no and store.find_booth(booth_no) is None:
            errors.append(f"展位 {booth_no} 不存在，请先登记展位")

        briefing_type = str(values.get("交底类型", "")).strip()
        if briefing_type and briefing_type not in self.BRIEFING_TYPES:
            errors.append(f"交底类型 {briefing_type} 不在允许范围（固定回路/临时回路/无可用回路）")

        try:
            allowance = int(str(values.get("可接入灯数", "0")).strip() or "0")
        except ValueError:
            errors.append("可接入灯数格式不正确")
            allowance = 0
        if allowance < 0:
            errors.append("可接入灯数不能为负数")

        points = exhibition.parse_light_points(str(values.get("灯位点位", "")))
        if not points:
            errors.append("灯位点位不能为空")

        if briefing_type == "无可用回路":
            if allowance > 0:
                errors.append("无可用回路交底不能声明可接灯位，请改登记临时回路或固定回路")
        elif briefing_type == "临时回路":
            linked_no = str(values.get("关联回路单", "")).strip()
            if not linked_no:
                errors.append("临时回路交底必须关联现场临时回路单")
            else:
                circuit = next(
                    (c for c in store.booth_temporary_circuits(booth_no)
                     if str(c.get("回路单编号", "")) == linked_no),
                    None,
                )
                if circuit is None:
                    errors.append(
                        f"展位 {booth_no} 下没有临时回路单 {linked_no}，"
                        "隔壁展位的同号回路单不能代用"
                    )
                elif str(circuit.get("replaced_by", "")):
                    errors.append(
                        f"临时回路单 {linked_no} 已由固定回路 {circuit.get('replaced_by')} 替代，"
                        "请改登记固定回路交底"
                    )
                elif str(circuit.get("安全核验", "")) != "已通过":
                    errors.append(f"临时回路单 {linked_no} 尚未安全核验通过")
                else:
                    allowance = min(allowance or 1, exhibition._capacity(circuit))
                    if allowance > 1:
                        errors.append("临时回路单只可接一盏灯，可接入灯数不能超过 1")
        elif briefing_type == "固定回路":
            if not exhibition._fixed_lighting_circuits(booth_no):
                errors.append(
                    f"展位 {booth_no} 暂无已核验的固定照明回路，不能登记固定回路交底；"
                    "可先登记无可用回路交底"
                )
        return errors

    def validate_action(self, entry_id: int, action: str) -> tuple[bool, str]:
        if action == "确认交底":
            entry = store.find(self.MODULE, entry_id)
            if entry is None:
                return False, "灯光交底不存在"
            if str(entry.get("交底类型", "")) == "临时回路":
                linked_no = str(entry.get("关联回路单", ""))
                circuit = next(
                    (c for c in store.booth_temporary_circuits(str(entry.get("展位编号", "")))
                     if str(c.get("回路单编号", "")) == linked_no),
                    None,
                )
                if circuit is None or circuit.get("replaced_by"):
                    return False, f"临时回路单 {linked_no} 已失效，灯光交底不可确认"
        return True, ""

    def domain_snapshot(self) -> dict[str, Any]:
        base = super().domain_snapshot()
        rows = store.rows(self.MODULE)
        by_type: dict[str, int] = {}
        for row in rows:
            key = str(row.get("交底类型", "未分类"))
            by_type[key] = by_type.get(key, 0) + 1
        base["by_briefing_type"] = by_type
        base["no_circuit_count"] = by_type.get("无可用回路", 0)
        return base
