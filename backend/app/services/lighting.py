"""灯光编排领域服务：灯位坐标校验、色温范围与光束角度合规检查、展位关联。

灯光编排缺少可用回路时，通过「登记灯光交底」把设备处理入口接到交底模块；
试灯许可统一在试灯许可模块按灯光点位与回路安排签发。
"""
from __future__ import annotations
from typing import Any
from app.services.base import BaseModuleService
from app.services import exhibition
from app.store import store


class LightingService(BaseModuleService):
    MODULE = "lighting"
    ENTITY = "灯光方案"
    OPERATION_TERM = "确认灯光"
    LIST_FIELDS = ["灯位坐标", "色温设定", "光束角度", "控制通道", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["灯位坐标", "色温设定", "光束角度"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {
        "确认灯光": "已确认",
        "登记灯光交底": "已确认",
        "提交确认": "待确认",
        "撤回记录": "已撤回",
    }
    NEGATIVE_ACTIONS = []
    RELATED_MODULES = ["electrical", "booth", "lighting_briefing", "test_light_permit"]

    def validate_entry(self, values: dict[str, Any]) -> list[str]:
        errors: list[str] = []
        temp = str(values.get("色温设定", "")).strip()
        if temp and not temp.endswith("K"):
            try:
                k = int(temp)
                if k < 2700 or k > 6500:
                    errors.append(f"色温 {k}K 不在 2700-6500K 范围")
            except ValueError:
                errors.append(f"色温 {temp} 格式不正确")
        angle = str(values.get("光束角度", "")).strip()
        if angle:
            try:
                a = int(angle.replace("°", ""))
                if a <= 0 or a > 120:
                    errors.append(f"光束角度 {a}° 不在 1-120° 范围")
            except ValueError:
                errors.append(f"光束角度 {angle} 格式不正确")
        # 跨模块校验：灯光方案备注说明应对应有效展位
        remark = str(values.get("备注说明", "")).strip()
        if remark:
            booth_no = remark.split("主照明")[0].split("重点照明")[0].strip()
            if booth_no and booth_no.startswith("BOOT-"):
                booth = store.find_booth(booth_no)
                if booth is None:
                    errors.append(f"展位 {booth_no} 不存在，请先登记展位")
        return errors

    def validate_action(self, entry_id: int, action: str) -> tuple[bool, str]:
        if action == "确认灯光":
            entry = store.find(self.MODULE, entry_id)
            if entry is None:
                return False, "灯光方案不存在"
            # 检查关联展位的用电是否已核验
            remark = str(entry.get("备注说明", ""))
            booth_no = remark.split("主照明")[0].split("重点照明")[0].strip()
            if booth_no and booth_no.startswith("BOOT-"):
                circuits = store.booth_electrical(booth_no)
                if not circuits:
                    return False, (
                        f"展位 {booth_no} 尚未登记用电回路，不能按负荷为零直接放行；"
                        "请先登记无可用回路的灯光交底或补登记回路"
                    )
                confirmed_circuits = [c for c in circuits if c.get("status") == "已确认"]
                if not confirmed_circuits:
                    return False, f"展位 {booth_no} 用电回路尚未核验，灯光方案不可确认"
        if action == "登记灯光交底":
            entry = store.find(self.MODULE, entry_id)
            if entry is None:
                return False, "灯光方案不存在"
            booth_no = str(entry.get("备注说明", "")).split("主照明")[0].split("重点照明")[0].strip()
            if not booth_no.startswith("BOOT-"):
                return False, "灯光方案未关联展位，无法登记交底"
        return True, ""

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        if action == "登记灯光交底":
            entry = store.find(self.MODULE, entry_id)
            if entry is None:
                return None, "灯光方案不存在"
            booth_no = str(entry.get("备注说明", "")).split("主照明")[0].split("重点照明")[0].strip()
            if not booth_no.startswith("BOOT-"):
                return None, "灯光方案未关联展位，无法登记交底"
            # 直接把设备处理入口落到交底表：有可用回路的按固定/临时回路交底，
            # 暂无接线位置的登记为无可用回路交底，给出明确结论。
            available = exhibition.resolve_test_light_arrangement(
                booth_no, [str(entry.get("灯位坐标", "")), ], exhibition.SINGLE_TEST_TYPE)
            if available["ok"]:
                return None, (
                    f"展位 {booth_no} 已有可用接线位置（"
                    f"{available['assignments'][0]['source']} {available['assignments'][0]['source_id']}），"
                    "请直接在试灯许可中按灯光点位与回路安排申请"
                )
            briefing_type = "无可用回路"
            linked_no = ""
            for temp in exhibition._usable_temporary_circuits(booth_no):
                briefing_type = "临时回路"
                linked_no = str(temp.get("回路单编号", ""))
                break
            briefing, errors = service_for_briefing().create_entry({
                "交底编号": f"LBRF-L{entry_id:04d}",
                "展位编号": booth_no,
                "灯位点位": str(entry.get("灯位坐标", "")),
                "设备名称": str(entry.get("备注说明", "")),
                "交底类型": briefing_type,
                "可接入灯数": 1 if briefing_type == "临时回路" else 0,
                "关联回路单": linked_no,
                "负责人": str(entry.get("负责人", "")),
                "备注说明": "暂无接线位置，先登记交底，待固定照明回路补齐后再申请试灯许可",
            })
            if errors:
                return None, "；".join(errors)
            return briefing, (
                f"已登记{briefing_type}交底 {briefing.get('交底编号', '')}："
                + ("暂无接线位置，不能签发普通试灯许可" if briefing_type == "无可用回路"
                   else "可先用临时回路单申请单灯实测")
            )
        return super().run_action(entry_id, action)

    def domain_snapshot(self) -> dict[str, Any]:
        base = super().domain_snapshot()
        rows = store.rows(self.MODULE)
        booth_linked = sum(
            1 for r in rows if "BOOT-" in str(r.get("备注说明", ""))
        )
        base["booth_linked_count"] = booth_linked
        no_circuit = 0
        for row in rows:
            booth_no = str(row.get("备注说明", "")).split("主照明")[0].split("重点照明")[0].strip()
            if booth_no.startswith("BOOT-"):
                capability = exhibition.resolve_test_light_arrangement(
                    booth_no, [str(row.get("灯位坐标", ""))], exhibition.SINGLE_TEST_TYPE)
                if not capability["ok"]:
                    no_circuit += 1
        base["no_wiring_position_count"] = no_circuit
        return base


def service_for_briefing():
    from app.services import service_for
    return service_for("lighting_briefing")