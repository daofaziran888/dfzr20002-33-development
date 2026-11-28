"""跨模块会展引擎路由：执行历史、进度推进、配额视图等集成接口。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app.services import exhibition

exhibition_router = APIRouter(prefix="/api/exhibition", tags=["跨模块引擎"])


@exhibition_router.get("/{booth_no}/history")
def booth_history(booth_no: str) -> dict:
    """展位执行历史：反查指定展位从规划到交场的全部事件。"""
    result = exhibition.booth_execution_history(booth_no)
    if result.get("booth") is None:
        raise HTTPException(status_code=404, detail=f"展位 {booth_no} 不存在")
    return result


@exhibition_router.post("/{booth_no}/advance")
def advance_construction(booth_no: str) -> dict:
    """推进布展进度节点（需要提供 node_id 参数）。"""
    booth = exhibition.store.find_booth(booth_no)
    if booth is None:
        raise HTTPException(status_code=404, detail=f"展位 {booth_no} 不存在")
    return {"booth": booth, "message": "请调用 POST /api/exhibition/advance/{node_id} 指定进度节点"}


@exhibition_router.post("/advance/{node_id}")
def advance_node(node_id: int) -> dict:
    """推进指定进度节点，含 DAG 拓扑前置校验和环检测。"""
    result = exhibition.topological_advance(node_id)
    if not result["ok"]:
        raise HTTPException(status_code=400, detail=result["reason"])
    return result


@exhibition_router.get("/quota")
def quota_overview() -> dict:
    """面积与功率配额综合结论：场馆容量、用电超载、排期冲突、DAG环检测。"""
    return exhibition.quota_summary()


@exhibition_router.get("/quota/venue/{venue_id}")
def venue_quota(venue_id: int) -> dict:
    """单个场馆的面积配额结论。"""
    result = exhibition.check_venue_capacity(venue_id)
    if not result.get("quota"):
        raise HTTPException(status_code=404, detail=result.get("reason", "场馆不存在"))
    return result


@exhibition_router.get("/quota/booth/{booth_no}")
def booth_power_quota(booth_no: str) -> dict:
    """单个展位的功率配额结论。"""
    result = exhibition.check_electrical_quota(booth_no)
    if not result.get("quota"):
        raise HTTPException(status_code=404, detail=result.get("reason", "展位不存在"))
    return result


@exhibition_router.post("/checklist/{checklist_id}/signoff")
def checklist_signoff(checklist_id: int) -> dict:
    """验收签收：巡检通过才能签收验收项。"""
    validation = exhibition.validate_checklist_signoff(checklist_id)
    if not validation["ok"]:
        raise HTTPException(status_code=400, detail=validation["reason"])

    item = exhibition.store.find("checklist", checklist_id)
    item["status"] = "已确认"
    item["pending"] = False
    return {"ok": True, "reason": "签收完成", "item": item, "validation": validation}


@exhibition_router.post("/handover/{handover_id}/confirm")
def confirm_handover(handover_id: int) -> dict:
    """交场确认：验收清单全部签收才能交场。"""
    result = exhibition.do_handover(handover_id)
    if not result["ok"]:
        raise HTTPException(status_code=400, detail=result["reason"])
    return result


@exhibition_router.post("/change/{change_id}/issue")
def issue_change_order(change_id: int) -> dict:
    """签发变更指令：触发进度回退与重新验收传播。"""
    result = exhibition.propagate_change_order(change_id)
    if not result["ok"]:
        raise HTTPException(status_code=400, detail=result["reason"])
    return result


@exhibition_router.get("/conflicts")
def schedule_conflicts() -> dict:
    """运输排期冲突检测。"""
    conflicts = exhibition.detect_schedule_conflicts()
    return {"conflicts": conflicts, "count": len(conflicts)}


@exhibition_router.get("/dag/validate")
def dag_validate() -> dict:
    """DAG拓扑环检测与拓扑排序。"""
    nodes = exhibition.store.rows("construction")
    cycle = exhibition.detect_cycle(nodes)
    order = exhibition.build_dag_order(nodes) if cycle is None else []
    return {
        "cycle": cycle,
        "has_cycle": cycle is not None,
        "topological_order": order,
        "node_count": len(nodes),
    }


@exhibition_router.get("/safety/{booth_no}")
def safety_status(booth_no: str) -> dict:
    """展位安全巡检状态。"""
    return exhibition.check_safety_gate(booth_no)


# ---------- 跨模块关联查询路由 ----------

@exhibition_router.get("/booth/{booth_no}/venue")
def booth_venue(booth_no: str) -> dict:
    """展位→场馆关联查询。"""
    result = exhibition.booth_venue_info(booth_no)
    if not result["ok"]:
        raise HTTPException(status_code=404, detail=result["reason"])
    return result


@exhibition_router.get("/exhibitor/{exhibitor_id}/booth")
def exhibitor_booth(exhibitor_id: int) -> dict:
    """参展商→展位关联查询。"""
    result = exhibition.exhibitor_booth_info(exhibitor_id)
    if not result["ok"]:
        raise HTTPException(status_code=404, detail=result["reason"])
    return result


@exhibition_router.get("/design/{design_id}/booth")
def design_booth(design_id: int) -> dict:
    """设计→展位关联查询。"""
    result = exhibition.design_booth_info(design_id)
    if not result["ok"]:
        raise HTTPException(status_code=404, detail=result["reason"])
    return result


@exhibition_router.get("/material/{material_id}/design")
def material_design(material_id: int) -> dict:
    """物料→设计关联查询。"""
    result = exhibition.material_design_info(material_id)
    if not result["ok"]:
        raise HTTPException(status_code=404, detail=result["reason"])
    return result


@exhibition_router.get("/incident/{incident_id}/venue")
def incident_venue(incident_id: int) -> dict:
    """事件→场馆关联查询。"""
    result = exhibition.incident_venue_info(incident_id)
    if not result["ok"]:
        raise HTTPException(status_code=404, detail=result["reason"])
    return result


@exhibition_router.get("/handover/{handover_id}/schedule")
def handover_schedule(handover_id: int) -> dict:
    """交场→排期关联查询。"""
    result = exhibition.handover_schedule_info(handover_id)
    if not result["ok"]:
        raise HTTPException(status_code=404, detail=result["reason"])
    return result


@exhibition_router.get("/booth/{booth_no}/cross-snapshot")
def cross_snapshot(booth_no: str) -> dict:
    """展位跨模块全局快照。"""
    result = exhibition.cross_module_snapshot(booth_no)
    if not result["ok"]:
        raise HTTPException(status_code=404, detail=result["reason"])
    return result

# ---------- 试灯许可：灯光点位 ↔ 回路安排 ----------

@exhibition_router.get("/lighting/{booth_no}/test-light-capability")
def test_light_capability(booth_no: str, light_point: str = "", test_type: str = "单灯实测") -> dict:
    """核对现场此刻可办理哪些试灯；暂无接线位置时返回明确结论。"""
    points = [light_point] if light_point else []
    if not points:
        # 未指定灯位时，用该展位灯光方案的灯位逐条核对。
        points = [
            str(row.get("灯位坐标", ""))
            for row in exhibition.store.rows("lighting")
            if booth_no in str(row.get("备注说明", "")) and row.get("灯位坐标")
        ]
    result = exhibition.evaluate_test_light_request(booth_no, points, test_type)
    result["booth_no"] = booth_no
    result["light_points"] = points
    return result


@exhibition_router.get("/lighting/{booth_no}/test-light-availability")
def test_light_availability(booth_no: str) -> dict:
    """同一次试灯面对两种可办理的工作：单灯实测与联调验收是否可办。"""
    if exhibition.store.find_booth(booth_no) is None:
        raise HTTPException(status_code=404, detail=f"展位 {booth_no} 不存在")

    points = [
        str(row.get("灯位坐标", ""))
        for row in exhibition.store.rows("lighting")
        if booth_no in str(row.get("备注说明", "")) and row.get("灯位坐标")
    ]
    single = exhibition.evaluate_test_light_request(
        booth_no, points[:1] or points, exhibition.SINGLE_TEST_TYPE)
    joint = exhibition.evaluate_test_light_request(
        booth_no, points, exhibition.JOINT_TEST_TYPE)
    return {
        "booth_no": booth_no,
        "light_points": points,
        "single_test": single,
        "joint_test": joint,
        "available_work": [
            work for work, item in (
                (exhibition.SINGLE_TEST_TYPE, single),
                (exhibition.JOINT_TEST_TYPE, joint),
            ) if item.get("ok")
        ],
    }


@exhibition_router.post("/test-light-permit/{permit_id}/issue")
def issue_test_light(permit_id: int, result: str = "") -> dict:
    """签发试灯许可。"""
    outcome = exhibition.issue_test_light_permit(permit_id, result)
    if not outcome["ok"]:
        raise HTTPException(status_code=400, detail=outcome["reason"])
    return outcome


@exhibition_router.post("/test-light-permit/{permit_id}/single-test")
def complete_single(permit_id: int, result: str) -> dict:
    """登记单灯实测结果（色温等）。"""
    outcome = exhibition.complete_single_test(permit_id, result)
    if not outcome["ok"]:
        raise HTTPException(status_code=400, detail=outcome["reason"])
    return outcome


@exhibition_router.post("/test-light-permit/{permit_id}/adopt/{single_permit_id}")
def adopt_single(permit_id: int, single_permit_id: int) -> dict:
    """联调许可采用之前的单灯实测；临时回路单失效时拒绝。"""
    outcome = exhibition.adopt_single_test_for_joint(permit_id, single_permit_id)
    if not outcome["ok"]:
        raise HTTPException(status_code=400, detail=outcome["reason"])
    return outcome


@exhibition_router.get("/test-light-permit/{permit_id}/trace")
def permit_trace(permit_id: int) -> dict:
    """联调单视角：关联的临时试灯记录和已失效的回路许可。"""
    trace = exhibition.joint_permit_trace(permit_id)
    if not trace["ok"]:
        raise HTTPException(status_code=404, detail=trace["reason"])
    return trace


@exhibition_router.get("/temporary-test-light/{booth_no}/trace")
def temporary_trace(booth_no: str) -> dict:
    """用电配置视角：按展位反查临时试灯记录与已失效的回路许可。"""
    trace = exhibition.temporary_test_light_trace(booth_no)
    if not trace["ok"]:
        raise HTTPException(status_code=404, detail=trace["reason"])
    return trace
