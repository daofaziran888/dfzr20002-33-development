"""会展布展协作引擎：跨模块面积/功率配额校验、DAG拓扑推进、变更传播回退、
交场门禁、冲突检测和执行历史重建。

所有领域规则集中在这里，每个模块 service 通过本引擎完成跨模块校验和联动。
"""
from __future__ import annotations

import copy
import re
from collections import deque
from typing import Any

from app.store import store


# ---------- 面积配额 ----------

def check_venue_capacity(vendor_id: int) -> dict[str, Any]:
    """校验场馆内所有展位面积之和是否超过场馆可用面积。"""
    venue = store.find("venue", vendor_id)
    if venue is None:
        return {"ok": False, "reason": f"场馆 {vendor_id} 不存在", "quota": {}}

    try:
        venue_area = float(str(venue.get("可用面积", "0")).replace("平米", "").replace("㎡", "").strip())
    except (ValueError, AttributeError):
        return {"ok": False, "reason": "场馆可用面积字段无法解析", "quota": {}}

    all_booths = store.rows("booth")
    booth_areas: list[dict[str, Any]] = []
    total_booth_area = 0.0
    for booth in all_booths:
        booth_venue = str(booth.get("所属区域", ""))
        if booth_venue == str(venue.get("场馆名称", "")):
            try:
                area_text = str(booth.get("面积尺寸", "0")).replace("平米", "").replace("㎡", "").strip()
                area = float(area_text)
            except (ValueError, AttributeError):
                area = 0.0
            total_booth_area += area
            booth_areas.append({
                "booth_no": booth.get("展位编号", ""),
                "area": area,
                "status": booth.get("status", ""),
            })

    ok = total_booth_area <= venue_area
    return {
        "ok": ok,
        "reason": "" if ok else f"展位总面积 {total_booth_area}㎡ 超过场馆可用面积 {venue_area}㎡",
        "quota": {
            "venue_area": venue_area,
            "total_booth_area": total_booth_area,
            "remaining": venue_area - total_booth_area,
            "booths": booth_areas,
        },
    }


# ---------- 功率配额 ----------

def check_electrical_quota(booth_no: str) -> dict[str, Any]:
    """校验展位用电回路额定功率之和是否超过展位分配的设计负荷。"""
    booth = store.find_booth(booth_no)
    if booth is None:
        return {"ok": False, "reason": f"展位 {booth_no} 不存在", "quota": {}}

    designs = store.rows("design")
    design_load = 0.0
    for design in designs:
        d_booth = str(design.get("备注说明", ""))
        if d_booth == booth_no:
            try:
                design_load = float(str(design.get("用电负荷", "0")).replace("kW", "").strip())
            except (ValueError, AttributeError):
                design_load = 0.0
            break

    circuits = store.booth_electrical(booth_no)
    total_power = 0.0
    circuit_details: list[dict[str, Any]] = []
    for circuit in circuits:
        try:
            power = float(str(circuit.get("额定功率", "0")).replace("kW", "").replace("W", "").strip())
        except (ValueError, AttributeError):
            power = 0.0
        total_power += power
        circuit_details.append({
            "circuit_id": circuit.get("回路编号", ""),
            "power": power,
            "status": circuit.get("status", ""),
        })

    ok = True
    reason = ""
    if not circuits:
        # 没有登记回路不等于负荷为零：不能因为查不到回路就直接放行。
        ok = False
        reason = f"展位 {booth_no} 尚未登记用电回路，不能按负荷为零直接放行"
    elif design_load > 0 and total_power > design_load:
        ok = False
        reason = f"用电回路总功率 {total_power}kW 超过展位 {booth_no} 的设计负荷 {design_load}kW"

    return {
        "ok": ok,
        "reason": reason,
        "quota": {
            "booth_no": booth_no,
            "design_load": design_load,
            "total_circuit_power": total_power,
            "registered_circuit_count": len(circuits),
            "over_draw": total_power - design_load if total_power > design_load else 0,
            "circuits": circuit_details,
        },
    }


# ---------- DAG 拓扑推进 ----------

def detect_cycle(nodes: list[dict[str, Any]]) -> list[str] | None:
    """检测前置节点依赖图中是否存在环，有环返回环上节点名称列表。"""
    name_to_id: dict[str, int] = {}
    for node in nodes:
        name = str(node.get("节点名称", ""))
        if name:
            name_to_id[name] = int(node.get("id", 0))

    graph: dict[str, list[str]] = {}
    for node in nodes:
        name = str(node.get("节点名称", ""))
        if not name:
            continue
        pred_text = str(node.get("前置节点", "")).strip()
        preds = [p.strip() for p in pred_text.split(",") if p.strip()]
        graph[name] = preds

    WHITE, GRAY, BLACK = 0, 1, 2
    color: dict[str, int] = {name: WHITE for name in graph}
    parent: dict[str, str | None] = {name: None for name in graph}

    def dfs(u: str) -> bool:
        color[u] = GRAY
        for v in graph.get(u, []):
            if v not in color:
                color[v] = WHITE
                parent[v] = u
                if dfs(v):
                    return True
            elif color.get(v) == GRAY:
                return True
        color[u] = BLACK
        return False

    for node_name in graph:
        if color.get(node_name) == WHITE:
            if dfs(node_name):
                # Find cycle by traversing back
                return [node_name]
    return None


def build_dag_order(nodes: list[dict[str, Any]]) -> list[str]:
    """返回拓扑排序后的节点名称列表。"""
    name_to_node: dict[str, dict[str, Any]] = {}
    for node in nodes:
        name = str(node.get("节点名称", ""))
        if name:
            name_to_node[name] = node

    pred_counts: dict[str, int] = {}
    successors: dict[str, list[str]] = {}
    for node in nodes:
        name = str(node.get("节点名称", ""))
        if not name:
            continue
        pred_text = str(node.get("前置节点", "")).strip()
        preds = [p.strip() for p in pred_text.split(",") if p.strip()]
        pred_counts[name] = len(preds)
        for pred in preds:
            successors.setdefault(pred, []).append(name)

    queue: deque[str] = deque()
    for name in name_to_node:
        if pred_counts.get(name, 0) == 0:
            queue.append(name)

    result: list[str] = []
    while queue:
        current = queue.popleft()
        result.append(current)
        for succ in successors.get(current, []):
            pred_counts[succ] -= 1
            if pred_counts[succ] == 0:
                queue.append(succ)

    return result


def validate_dag_advance(node_id: int) -> dict[str, Any]:
    """检查进度节点是否可以推进（所有前置节点必须已完成）。"""
    node = store.find("construction", node_id)
    if node is None:
        return {"ok": False, "reason": f"进度节点 {node_id} 不存在"}

    all_nodes = store.rows("construction")
    dag_order = build_dag_order(all_nodes)

    node_name = str(node.get("节点名称", ""))
    pred_text = str(node.get("前置节点", "")).strip()
    preds = [p.strip() for p in pred_text.split(",") if p.strip()]

    # 检测环
    cycle = detect_cycle(all_nodes)
    if cycle:
        return {"ok": False, "reason": f"前置依赖存在环：{cycle}", "cycle": cycle}

    # 检查每个前置节点是否已确认
    unfinished_preds: list[str] = []
    for pred_name in preds:
        pred_node = None
        for n in all_nodes:
            if str(n.get("节点名称", "")) == pred_name:
                pred_node = n
                break
        if pred_node and pred_node.get("status") != "已确认":
            unfinished_preds.append(pred_name)

    if unfinished_preds:
        return {
            "ok": False,
            "reason": f"前置节点未完成：{'、'.join(unfinished_preds)}，不能跳过前置节点",
            "unfinished_predecessors": unfinished_preds,
        }

    return {
        "ok": True,
        "reason": "前置条件已满足",
        "node": node_name,
        "predecessors": preds,
        "dag_order": dag_order,
    }


def topological_advance(node_id: int) -> dict[str, Any]:
    """推进进度节点（含 DAG 前置校验）。"""
    validation = validate_dag_advance(node_id)
    if not validation["ok"]:
        return validation

    node = store.find("construction", node_id)
    before_state = copy.deepcopy(node)
    node["status"] = "已确认"
    node["pending"] = False
    node["完成日期"] = validation.get("timestamp", "")

    store.event_log.record(
        module="construction",
        entry_id=node_id,
        action="拓扑推进",
        before=before_state,
        after=copy.deepcopy(node),
        extra={"node_name": node.get("节点名称", ""), "dag_order": validation.get("dag_order", [])},
    )
    return {"ok": True, "reason": f"节点 {node.get('节点名称', '')} 已推进", "node": node, "validation": validation}


# ---------- 安全巡检门禁 ----------

def check_safety_gate(booth_no: str) -> dict[str, Any]:
    """检查展位安全巡检是否全部通过（所有巡检记录状态为已确认）。"""
    inspections = store.booth_safety(booth_no)
    failed: list[dict[str, Any]] = []
    for insp in inspections:
        if insp.get("status") != "已确认":
            failed.append({
                "id": insp.get("id"),
                "point": insp.get("检查点位", ""),
                "level": insp.get("隐患等级", ""),
                "status": insp.get("status", ""),
            })

    return {
        "ok": len(failed) == 0,
        "reason": "" if len(failed) == 0 else f"展位 {booth_no} 有 {len(failed)} 条巡检未通过",
        "total_inspections": len(inspections),
        "failed_inspections": failed,
    }


# ---------- 验收签收门禁 ----------

def validate_checklist_signoff(checklist_id: int) -> dict[str, Any]:
    """验收签收前检查：安全巡检未通过时对应验收项不可签收。"""
    item = store.find("checklist", checklist_id)
    if item is None:
        return {"ok": False, "reason": f"验收项 {checklist_id} 不存在"}

    booth_no = str(item.get("负责班组", ""))
    safety_result = check_safety_gate(booth_no)
    if not safety_result["ok"]:
        return {
            "ok": False,
            "reason": f"展位 {booth_no} 安全巡检未通过，验收项「{item.get('验收条目', '')}」不可签收",
            "safety_check": safety_result,
        }

    return {"ok": True, "reason": "巡检已通过，可以签收", "item": item, "safety_check": safety_result}


# ---------- 交场门禁 ----------

def validate_handover(handover_id: int) -> dict[str, Any]:
    """交场确认必须消费验收清单的完整结论，未签收的验收项导致交场被拒。"""
    handover = store.find("handover", handover_id)
    if handover is None:
        return {"ok": False, "reason": f"交场单 {handover_id} 不存在"}

    booth_no = str(handover.get("遗留事项", ""))
    checklist_items = store.booth_checklist(booth_no)
    unsigned: list[dict[str, Any]] = []
    for item in checklist_items:
        if item.get("status") != "已确认":
            unsigned.append({
                "id": item.get("id"),
                "item": item.get("验收条目", ""),
                "status": item.get("status", ""),
            })

    if unsigned:
        return {
            "ok": False,
            "reason": f"展位 {booth_no} 有 {len(unsigned)} 条验收项未签收，交场被拒绝",
            "unsigned_items": unsigned,
            "checklist_total": len(checklist_items),
        }

    return {
        "ok": True,
        "reason": "验收清单全部签收，可以交场",
        "handover": handover,
        "checklist_total": len(checklist_items),
    }


def do_handover(handover_id: int) -> dict[str, Any]:
    """执行交场确认（含验收门禁校验）。"""
    validation = validate_handover(handover_id)
    if not validation["ok"]:
        return validation

    handover = store.find("handover", handover_id)
    before_state = copy.deepcopy(handover)
    handover["status"] = "已确认"
    handover["pending"] = False

    booth_no = str(handover.get("遗留事项", ""))
    store.event_log.record(
        module="handover",
        entry_id=handover_id,
        action="完成交场",
        before=before_state,
        after=copy.deepcopy(handover),
        extra={"booth_no": booth_no, "checklist_validated": True,
                "checklist_total": validation.get("checklist_total", 0)},
    )
    return {"ok": True, "reason": "交场完成", "handover": handover, "validation": validation}


# ---------- 变更传播与回退 ----------

def propagate_change_order(change_id: int) -> dict[str, Any]:
    """签发变更指令后，受影响展位的进度节点回到'待确认'并需要重新验收。"""
    change = store.find("change_order", change_id)
    if change is None:
        return {"ok": False, "reason": f"变更单 {change_id} 不存在"}

    booth_no_list = str(change.get("影响展位", "")).split(",")
    booth_no_list = [b.strip() for b in booth_no_list if b.strip()]
    affected_nodes: list[dict[str, Any]] = []
    affected_checklists: list[dict[str, Any]] = []

    for booth_no in booth_no_list:
        # 回退进度节点
        construction_nodes = store.rows("construction")
        for node in construction_nodes:
            node_booth = str(node.get("备注说明", ""))
            if booth_no in node_booth and node.get("status") == "已确认":
                node["status"] = "待确认"
                node["pending"] = True
                node["abnormal"] = True
                affected_nodes.append({"id": node.get("id"), "name": node.get("节点名称", "")})

        # 标记验收项需重新验收
        checklist_items = store.rows("checklist")
        for item in checklist_items:
            if str(item.get("负责班组", "")) == booth_no and item.get("status") == "已确认":
                item["status"] = "待确认"
                item["pending"] = True
                item["abnormal"] = True
                affected_checklists.append({"id": item.get("id"), "item": item.get("验收条目", "")})

    before_state = copy.deepcopy(change)
    change["status"] = "已确认"
    change["pending"] = False

    store.event_log.record(
        module="change_order",
        entry_id=change_id,
        action="签发变更-传播回退",
        before=before_state,
        after=copy.deepcopy(change),
        extra={
            "affected_booths": booth_no_list,
            "reverted_nodes": len(affected_nodes),
            "reverted_checklists": len(affected_checklists),
        },
    )
    store.rebuild_indices()

    return {
        "ok": True,
        "reason": f"变更已签发，{len(affected_nodes)} 个进度节点和 {len(affected_checklists)} 条验收项已回退",
        "affected_booths": booth_no_list,
        "affected_nodes": affected_nodes,
        "affected_checklists": affected_checklists,
    }


# ---------- 展品运输排期冲突检测 ----------

def detect_schedule_conflicts() -> list[dict[str, Any]]:
    """检测展品运输预计到达晚于布展起始时的排期冲突。"""
    transports = store.rows("transport")
    schedules = store.rows("schedule")
    conflicts: list[dict[str, Any]] = []

    for transport in transports:
        if transport.get("status") != "已确认":
            continue
        arrival = str(transport.get("预计到达", ""))
        for schedule in schedules:
            if schedule.get("status") != "已确认":
                continue
            setup_start = str(schedule.get("布展起始", ""))
            if arrival and setup_start and arrival > setup_start:
                conflicts.append({
                    "transport_id": transport.get("id"),
                    "exhibit": transport.get("展品名称", ""),
                    "arrival": arrival,
                    "schedule_id": schedule.get("id"),
                    "event": schedule.get("活动名称", ""),
                    "setup_start": setup_start,
                    "conflict": f"展品 {transport.get('展品名称', '')} 预计到达 {arrival} 晚于布展起始 {setup_start}",
                })

    return conflicts


# ---------- 执行历史重建 ----------

def booth_execution_history(booth_no: str) -> dict[str, Any]:
    """从事件日志中重建展位的完整执行历史。"""
    booth = store.find_booth(booth_no)
    events = store.event_log.for_booth(booth_no)

    # 也可能包含 booth 自身的事件
    for event in store.event_log.for_module("booth"):
        after = event.get("after") or {}
        if after.get("展位编号") == booth_no:
            if event not in events:
                events.append(event)

    events.sort(key=lambda e: e["timestamp"])

    # 汇总当前状态
    design = None
    for d in store.rows("design"):
        if str(d.get("备注说明", "")) == booth_no:
            design = d
            break

    return {
        "booth_no": booth_no,
        "booth": booth,
        "design": design,
        "events": events,
        "event_count": len(events),
        "current_safety": check_safety_gate(booth_no),
        "current_electrical": check_electrical_quota(booth_no),
        "schedule_conflicts": [c for c in detect_schedule_conflicts()
                                if booth_no in str(c)],
    }


# ---------- 幂等请求识别 ----------

def ensure_idempotent(module: str, entry_id: int, action: str) -> dict[str, Any]:
    """检查请求是否已经处理过（基于事件日志），返回已处理结果或 None。"""
    for event in reversed(store.event_log.for_module(module, entry_id)):
        if event["action"] == action:
            after = event.get("after")
            if after:
                return {"idempotent": True, "cached_result": after, "event_id": event["id"]}
    return {"idempotent": False}


# ---------- 配额综合视图 ----------

# ---------- 跨模块关联查询 ----------

def booth_venue_info(booth_no: str) -> dict[str, Any]:
    """查找展位所属的场馆信息（展位→场馆）。"""
    booth = store.find_booth(booth_no)
    if booth is None:
        return {"ok": False, "reason": f"展位 {booth_no} 不存在"}
    venue_name = str(booth.get("所属区域", ""))
    for venue in store.rows("venue"):
        if str(venue.get("场馆名称", "")) == venue_name:
            return {"ok": True, "booth": booth, "venue": venue, "venue_name": venue_name}
    return {"ok": False, "reason": f"展位 {booth_no} 的场馆 {venue_name} 不存在", "booth": booth}


def exhibitor_booth_info(exhibitor_id: int) -> dict[str, Any]:
    """查找参展商关联的展位信息（参展商→展位）。"""
    exhibitor = store.find("exhibitor", exhibitor_id)
    if exhibitor is None:
        return {"ok": False, "reason": f"参展商 {exhibitor_id} 不存在"}
    remark = str(exhibitor.get("备注说明", ""))
    booth = store.find_booth(remark) if remark else None
    return {
        "ok": True,
        "exhibitor": exhibitor,
        "booth": booth,
        "booth_no": remark,
        "linked": booth is not None,
    }


def design_booth_info(design_id: int) -> dict[str, Any]:
    """查找设计方案对应的展位信息（设计→展位）。"""
    design = store.find("design", design_id)
    if design is None:
        return {"ok": False, "reason": f"设计方案 {design_id} 不存在"}
    remark = str(design.get("备注说明", ""))
    booth = store.find_booth(remark) if remark else None
    return {
        "ok": True,
        "design": design,
        "booth": booth,
        "booth_no": remark,
        "linked": booth is not None,
    }


def material_design_info(material_id: int) -> dict[str, Any]:
    """查找物料对应的设计方案信息（物料→设计）。"""
    material = store.find("material", material_id)
    if material is None:
        return {"ok": False, "reason": f"物料 {material_id} 不存在"}
    remark = str(material.get("备注说明", ""))
    designs = store.rows("design")
    matched_design = None
    for design in designs:
        if str(design.get("备注说明", "")) == remark:
            matched_design = design
            break
    booth = store.find_booth(remark) if remark else None
    return {
        "ok": True,
        "material": material,
        "design": matched_design,
        "booth": booth,
        "booth_no": remark,
        "linked": matched_design is not None,
    }


def incident_venue_info(incident_id: int) -> dict[str, Any]:
    """查找突发事件对应的场馆信息（事件→场馆）。"""
    incident = store.find("incident", incident_id)
    if incident is None:
        return {"ok": False, "reason": f"事件记录 {incident_id} 不存在"}
    location = str(incident.get("发生位置", ""))
    matched_venue = None
    for venue in store.rows("venue"):
        if str(venue.get("场馆名称", "")) in location or location in str(venue.get("场馆名称", "")):
            matched_venue = venue
            break
    booth_no = location.split("顶部")[0] if "顶部" in location else location
    booth = store.find_booth(booth_no) if booth_no else None
    if booth and not matched_venue:
        venue_name = str(booth.get("所属区域", ""))
        for venue in store.rows("venue"):
            if str(venue.get("场馆名称", "")) == venue_name:
                matched_venue = venue
                break
    return {
        "ok": True,
        "incident": incident,
        "venue": matched_venue,
        "booth": booth,
        "linked": matched_venue is not None or booth is not None,
    }


def handover_schedule_info(handover_id: int) -> dict[str, Any]:
    """查找交场确认对应的排期信息（交场→排期）。"""
    handover = store.find("handover", handover_id)
    if handover is None:
        return {"ok": False, "reason": f"交场单 {handover_id} 不存在"}
    schedules = store.rows("schedule")
    active_schedule = None
    for schedule in schedules:
        if schedule.get("status") == "已确认":
            active_schedule = schedule
            break
    booth_no = str(handover.get("遗留事项", ""))
    booth = store.find_booth(booth_no) if booth_no else None
    return {
        "ok": True,
        "handover": handover,
        "schedule": active_schedule,
        "booth": booth,
        "linked": active_schedule is not None,
    }


def cross_module_snapshot(booth_no: str) -> dict[str, Any]:
    """跨模块全局快照：查询展位的全链路关联数据。"""
    booth = store.find_booth(booth_no)
    if booth is None:
        return {"ok": False, "reason": f"展位 {booth_no} 不存在"}

    venue_name = str(booth.get("所属区域", ""))
    venue = None
    for v in store.rows("venue"):
        if str(v.get("场馆名称", "")) == venue_name:
            venue = v
            break

    exhibitors = [e for e in store.rows("exhibitor")
                  if str(e.get("备注说明", "")) == booth_no]
    designs = [d for d in store.rows("design")
               if str(d.get("备注说明", "")) == booth_no]
    materials = [m for m in store.rows("material")
                 if str(m.get("备注说明", "")) == booth_no]
    electricals = store.booth_electrical(booth_no)
    safeties = store.booth_safety(booth_no)
    lightings = [l for l in store.rows("lighting")
                 if booth_no in str(l.get("备注说明", ""))]
    audio_visuals = [av for av in store.rows("audio_visual")
                     if booth_no in str(av.get("备注说明", ""))]
    furnitures = [f for f in store.rows("furniture")
                  if booth_no in str(f.get("备注说明", ""))]
    constructions = [c for c in store.rows("construction")
                     if booth_no in str(c.get("备注说明", ""))]
    checklists = store.booth_checklist(booth_no)
    change_orders = [co for co in store.rows("change_order")
                     if booth_no in str(co.get("影响展位", ""))]
    handovers = store.booth_handover(booth_no)
    incidents = [inc for inc in store.rows("incident")
                 if booth_no in str(inc.get("发生位置", ""))]

    return {
        "ok": True,
        "booth_no": booth_no,
        "booth": booth,
        "venue": venue,
        "exhibitors": exhibitors,
        "designs": designs,
        "materials": materials,
        "electricals": electricals,
        "safeties": safeties,
        "lightings": lightings,
        "audio_visuals": audio_visuals,
        "furnitures": furnitures,
        "constructions": constructions,
        "checklists": checklists,
        "change_orders": change_orders,
        "handovers": handovers,
        "incidents": incidents,
        "module_count": sum(1 for v in [
            booth, venue, exhibitors, designs, materials, electricals,
            safeties, lightings, audio_visuals, furnitures, constructions,
            checklists, change_orders, handovers, incidents
        ] if v),
    }


# ---------- 配额综合视图 ----------

def quota_summary() -> dict[str, Any]:
    """全场面积配额与功率配额的综合结论。"""
    venues = store.rows("venue")
    booths = store.rows("booth")
    quota_results: list[dict[str, Any]] = []

    for venue in venues:
        if venue.get("status") != "已确认":
            continue
        v_result = check_venue_capacity(int(venue.get("id", 0)))
        quota_results.append({
            "venue": venue.get("场馆名称", ""),
            "venue_id": venue.get("id"),
            **v_result,
        })

    booth_power_results: list[dict[str, Any]] = []
    for booth in booths:
        if booth.get("status") != "已确认":
            continue
        booth_no = str(booth.get("展位编号", ""))
        if booth_no:
            p_result = check_electrical_quota(booth_no)
            if p_result.get("quota"):
                booth_power_results.append(p_result)

    schedule_conflicts = detect_schedule_conflicts()
    dag_cycle = detect_cycle(store.rows("construction"))

    return {
        "area_quotas": quota_results,
        "power_quotas": booth_power_results,
        "schedule_conflicts": schedule_conflicts,
        "schedule_conflict_count": len(schedule_conflicts),
        "dag_cycle": dag_cycle,
        "dag_ok": dag_cycle is None,
        "overall_ok": all(q.get("ok", True) for q in quota_results)
                       and all(p.get("ok", True) for p in booth_power_results)
                       and len(schedule_conflicts) == 0
                       and dag_cycle is None,
    }


# ---------- 试灯许可：灯光点位 ↔ 回路安排 ----------

JOINT_TEST_TYPE = "联调验收"
SINGLE_TEST_TYPE = "单灯实测"
PERMIT_SOURCE_FIXED = "固定回路"
PERMIT_SOURCE_TEMPORARY = "临时回路"
NO_WIRING_POSITION = "暂无接线位置"
NO_CIRCUIT_REASON = "尚未登记回路，不能按负荷为零直接放行"
NO_DISTRIBUTION_POINT = "回路缺少配电点位，不能领普通试灯许可"
CROSS_BOOTH_CIRCUIT = "隔壁展位的同号回路不能代用"


def parse_light_points(text: str) -> list[str]:
    """把一个许可单上的灯位串拆成点位列表。

    灯位坐标自身带逗号（如 A区(3,5,8)），所以只在分号/换行处分隔，
    避免把一盏灯的坐标拆成多个点位。
    """
    parts = re.split(r"[;；\n]", str(text or ""))
    return [p.strip() for p in parts if p.strip()]


def _capacity(entry: dict[str, Any], default: int = 1) -> int:
    try:
        return int(str(entry.get("允许接入灯数", default)).strip() or str(default))
    except (ValueError, TypeError):
        return default


def light_point_circuit_candidates(booth_no: str, point: str) -> list[dict[str, Any]]:
    """某个灯位点位可用作接线依据的回路安排（含临时回路单）。"""
    candidates: list[dict[str, Any]] = []
    briefings = [
        b for b in store.rows("lighting_briefing")
        if str(b.get("展位编号", "")) == booth_no
        and str(b.get("灯位点位", "")) == point
        and b.get("status") == "已确认"
    ]
    for briefing in briefings:
        linked_no = str(briefing.get("关联回路单", "")).strip()
        if linked_no:
            for row in store.booth_temporary_circuits(booth_no):
                if str(row.get("回路单编号", "")) == linked_no:
                    candidates.append(row)
    return candidates


def _normalize_source(source: str) -> str:
    text = str(source or "").strip()
    if text in ("临时回路单", "临时"):
        return PERMIT_SOURCE_TEMPORARY
    if text in ("固定", "固定布線", "固定布线", "照明回路"):
        return PERMIT_SOURCE_FIXED
    return text

def _fixed_lighting_circuits(booth_no: str, source_ids: list[str] | None = None) -> list[dict[str, Any]]:
    result = []
    for row in store.rows("electrical"):
        if str(row.get("所属展位", "")) != booth_no:
            continue
        if row.get("status") != "已确认":
            continue
        if str(row.get("回路用途", "")) != "照明":
            continue
        if not str(row.get("配电点位", "")).strip():
            continue
        if source_ids and str(row.get("回路编号", "")) not in source_ids:
            continue
        result.append(row)
    return result


def _usable_temporary_circuits(booth_no: str, source_ids: list[str] | None = None) -> list[dict[str, Any]]:
    result = []
    for row in store.booth_temporary_circuits(booth_no):
        if row.get("status") != "已确认":
            continue
        if str(row.get("安全核验", "")) != "已通过":
            continue
        if row.get("replaced_by"):
            continue
        if not str(row.get("配电点位", "")).strip():
            continue
        if source_ids and str(row.get("回路单编号", "")) not in source_ids:
            continue
        result.append(row)
    return result


def _assignment(point: str, row: dict[str, Any], source: str, source_id: str) -> dict[str, Any]:
    return {
        "light_point": point,
        "source": source,
        "source_id": source_id,
        "source_entry_id": row.get("id"),
        "distribution_point": str(row.get("配电点位", "")),
        "slots": _capacity(row),
    }


def resolve_test_light_arrangement(
    booth_no: str,
    light_points: list[str],
    test_type: str,
    *,
    source_ids: list[str] | None = None,
) -> dict[str, Any]:
    """按灯光点位与回路安排核对此刻可办理的试灯；无法接线时给出明确结论。

    规则：
    - 单灯实测只要有一个接线位置（固定照明回路或安全核验完毕的临时回路单）；
    - 联调验收要两盏灯同时接入，且必须落在两条固定照明回路上；
      临时回路单一次只接一盏灯，不能用于联调验收；
    - 尚未登记回路不能按负荷为零放行；
    - 无配电点位不能领普通试灯许可；
    - 隔壁展位的同号回路不在本展位索引里，不能代用。
    """
    if store.find_booth(booth_no) is None:
        return {"ok": False, "capable": False, "reason": f"展位 {booth_no} 不存在"}

    points = list(light_points or [])
    required = 2 if test_type == JOINT_TEST_TYPE else 1
    if len(points) < required:
        return {
            "ok": False, "capable": False,
            "reason": f"{test_type}需要至少 {required} 个灯位，当前只有 {len(points)} 个",
            "required_points": required, "available_points": len(points),
            "assignments": [],
        }

    if not store.booth_electrical(booth_no):
        return {
            "ok": False, "capable": False,
            "reason": f"展位 {booth_no} {NO_CIRCUIT_REASON}",
            "required_points": required, "available_points": 0, "assignments": [],
        }

    fixed = _fixed_lighting_circuits(booth_no, source_ids)
    temporary = _usable_temporary_circuits(booth_no, source_ids)

    assignments: list[dict[str, Any]] = []
    remaining = list(points)

    # 固定照明回路按每条回路的「允许接入灯数」依次占灯位；
    # 同一回路的容量足以接两盏灯时，联调也可以落在一条回路上。
    for row in fixed:
        if not remaining:
            break
        for _ in range(_capacity(row)):
            if not remaining:
                break
            assignments.append(_assignment(
                remaining.pop(0), row, PERMIT_SOURCE_FIXED, str(row.get("回路编号", ""))))

    if test_type == JOINT_TEST_TYPE:
        if not remaining:
            return {
                "ok": True, "capable": True,
                "reason": "现场固定照明回路可满足联调验收",
                "required_points": required, "available_points": len(assignments),
                "assignments": assignments,
                "assignments_by_point": {a["light_point"]: a for a in assignments},
            }
        # 联调不认可临时回路单：缺的那盏灯没有固定接线位置。
        detail = (
            f"联调验收需要两盏灯同时接入固定照明回路，当前展位 {booth_no} 的固定照明回路"
            f"只能安排 {len(assignments)} 盏灯"
        )
        if temporary:
            detail += "；临时回路单只可接一盏灯，不能替代第二条固定回路"
        detail += f"，{NO_WIRING_POSITION}"
        return {
            "ok": False, "capable": False,
            "reason": detail,
            "required_points": required,
            "available_points": len(assignments),
            "assignments": assignments,
        }

    # 单灯实测：固定照明回路优先，没有固定位置时才用安全核验完毕的临时回路单。
    if not assignments and temporary:
        row = temporary[0]
        assignments.append(_assignment(
            remaining.pop(0), row, PERMIT_SOURCE_TEMPORARY, str(row.get("回路单编号", ""))))

    if not assignments:
        if not fixed and not temporary:
            reason = f"展位 {booth_no} {NO_DISTRIBUTION_POINT}"
        else:
            reason = f"展位 {booth_no} {NO_WIRING_POSITION}，不能签发普通试灯许可"
        return {
            "ok": False, "capable": False, "reason": reason,
            "required_points": required, "available_points": 0, "assignments": [],
        }

    return {
        "ok": True, "capable": True,
        "reason": "现场接线位置可满足" + test_type,
        "required_points": required, "available_points": len(assignments),
        "assignments": assignments,
        "assignments_by_point": {a["light_point"]: a for a in assignments},
    }


def evaluate_test_light_request(
    booth_no: str,
    light_points: list[str],
    test_type: str,
    *,
    preferred_source: str = "",
    preferred_source_id: str = "",
) -> dict[str, Any]:
    """核对现场此刻可办理哪些试灯（单灯实测 / 联调验收都能给出结论）。"""
    result = resolve_test_light_arrangement(
        booth_no,
        light_points,
        test_type,
        source_ids=[preferred_source_id] if preferred_source_id else None,
    )
    result["requested_type"] = test_type
    return result


def normalize_permit_payload(values: dict[str, Any]) -> dict[str, Any]:
    """把许可登记字段整理成统一结构，兼容常见别名。"""
    source = _normalize_source(values.get("回路来源", values.get("回路安排", "")))
    source_id = str(
        values.get("回路来源编号")
        or values.get("回路编号")
        or values.get("临时回路单编号")
        or ""
    ).strip()
    test_type = str(values.get("试灯类型", "")).strip() or SINGLE_TEST_TYPE
    return {
        "展位编号": str(values.get("展位编号", values.get("所属展位", ""))).strip(),
        "灯位点位": str(values.get("灯位点位", "")).strip(),
        "试灯类型": test_type,
        "回路来源": source,
        "回路来源编号": source_id,
        "配电点位": str(values.get("配电点位", "")).strip(),
        "允许接入灯数": values.get("允许接入灯数", ""),
    }


def validate_test_light_permit(entry_id: int) -> dict[str, Any]:
    """签发前核验许可：回路归属、配电点位、灯位数量、临时回路单限制。

    回路来源编号允许用分号列出多条回路（联调验收要两条固定照明回路）。
    """
    permit = store.find("test_light_permit", entry_id)
    if permit is None:
        return {"ok": False, "capable": False, "reason": f"试灯许可 {entry_id} 不存在"}

    booth_no = str(permit.get("展位编号", ""))
    points = parse_light_points(str(permit.get("灯位点位", "")))
    test_type = str(permit.get("试灯类型", SINGLE_TEST_TYPE))
    source = _normalize_source(permit.get("回路来源", ""))
    source_ids = [
        x for x in re.split(r"[;；,，、]", str(permit.get("回路来源编号", "") or "")) if x.strip()
    ]
    distribution_point = str(permit.get("配电点位", "")).strip()
    allowance = _capacity(permit, default=0)

    if store.find_booth(booth_no) is None:
        return {"ok": False, "capable": False, "reason": f"展位 {booth_no} 不存在", "permit": permit}
    if source in ("", "待布线"):
        return {"ok": False, "capable": False,
                "reason": "回路安排仍为待布线，暂不能签发试灯许可", "permit": permit}
    if source not in (PERMIT_SOURCE_FIXED, PERMIT_SOURCE_TEMPORARY):
        return {"ok": False, "capable": False, "reason": f"未知回路来源 {source}", "permit": permit}
    if not source_ids:
        return {"ok": False, "capable": False,
                "reason": "回路安排缺少回路编号，不能签发试灯许可", "permit": permit}

    # 精确按展位逐条找回路，隔壁展位的同号回路不能代用。
    circuits: list[dict[str, Any]] = []
    for source_id in source_ids:
        if source == PERMIT_SOURCE_FIXED:
            circuit = next(
                (r for r in store.booth_electrical(booth_no)
                 if str(r.get("回路编号", "")) == source_id),
                None,
            )
        else:
            circuit = next(
                (r for r in store.booth_temporary_circuits(booth_no)
                 if str(r.get("回路单编号", "")) == source_id),
                None,
            )
        if circuit is None:
            same_no_elsewhere = [
                r for r in store.rows("electrical")
                if str(r.get("回路编号", "")) == source_id
                and str(r.get("所属展位", "")) != booth_no
            ]
            if same_no_elsewhere:
                return {"ok": False, "capable": False,
                        "reason": f"回路 {source_id} 不属于展位 {booth_no}；{CROSS_BOOTH_CIRCUIT}",
                        "permit": permit}
            label = "临时回路单" if source == PERMIT_SOURCE_TEMPORARY else "回路"
            return {"ok": False, "capable": False,
                    "reason": f"展位 {booth_no} 下没有{label} {source_id}，无法签发试灯许可",
                    "permit": permit}
        circuits.append(circuit)

    circuit_points = [str(c.get("配电点位", "")).strip() for c in circuits]
    if not distribution_point:
        # 联调挂两条不同配电点位的回路时会留空，按回路自身点位补全即可；
        # 回路本身没有配电点位时仍按「无配电点位不能领许可」拒绝。
        points_found = [cp for cp in circuit_points if cp]
        if not points_found:
            return {"ok": False, "capable": False,
                    "reason": f"展位 {booth_no} {NO_DISTRIBUTION_POINT}", "permit": permit}
        distribution_point = points_found[0]
    elif not any(cp == distribution_point for cp in circuit_points):
        return {"ok": False, "capable": False,
                "reason": (f"回路 {source_ids[0]} 的配电点位与许可填写不一致"
                           if len(circuit_points) == 1 else
                           "许可填写的配电点位与所列回路均不匹配"), "permit": permit}

    for circuit, source_id in zip(circuits, source_ids):
        if source == PERMIT_SOURCE_FIXED:
            if str(circuit.get("status")) != "已确认":
                return {"ok": False, "capable": False,
                        "reason": f"回路 {source_id} 尚未核验，不能签发试灯许可", "permit": permit}
            if str(circuit.get("回路用途", "")) != "照明":
                return {"ok": False, "capable": False,
                        "reason": f"回路 {source_id} 不是照明回路，不能安排试灯", "permit": permit}
        else:
            if str(circuit.get("安全核验", "")) != "已通过" or str(circuit.get("status")) != "已确认":
                return {"ok": False, "capable": False,
                        "reason": f"临时回路单 {source_id} 尚未安全核验通过，不能签发试灯许可",
                        "permit": permit}
            if circuit.get("replaced_by"):
                return {"ok": False, "capable": False,
                        "reason": f"临时回路单 {source_id} 已失效，不能签发试灯许可", "permit": permit}

    required = 2 if test_type == JOINT_TEST_TYPE else 1
    if len(points) < required:
        return {"ok": False, "capable": False,
                "reason": f"{test_type}需要至少 {required} 个灯位，当前 {len(points)} 个", "permit": permit}

    if source == PERMIT_SOURCE_TEMPORARY:
        if test_type == JOINT_TEST_TYPE:
            return {"ok": False, "capable": False,
                    "reason": f"临时回路单只可接一盏灯，不能签发{JOINT_TEST_TYPE}许可", "permit": permit}
        if len(source_ids) > 1 or len(circuits) > 1:
            return {"ok": False, "capable": False,
                    "reason": "临时回路单只可接一盏灯，不能合并多条回路", "permit": permit}
        if allowance > 1:
            return {"ok": False, "capable": False,
                    "reason": f"临时回路单 {source_ids[0]} 只可接一盏灯，允许接入灯数不能超过 1",
                    "permit": permit}

    if test_type == JOINT_TEST_TYPE and source == PERMIT_SOURCE_FIXED:
        if len(source_ids) < 2:
            return {"ok": False, "capable": False,
                    "reason": f"{JOINT_TEST_TYPE}需要两条固定照明回路，当前只填了 {len(source_ids)} 条",
                    "permit": permit}

    capacity = sum(_capacity(c) for c in circuits)
    if allowance <= 0:
        return {"ok": False, "capable": False, "reason": "允许接入灯数必须大于 0", "permit": permit}
    if allowance > capacity:
        return {"ok": False, "capable": False,
                "reason": f"回路合计最多接入 {capacity} 盏灯，许可填写 {allowance} 盏", "permit": permit}
    if allowance < len(points):
        return {"ok": False, "capable": False,
                "reason": f"许可允许接入 {allowance} 盏灯，少于灯位 {len(points)} 个", "permit": permit}

    # 灯位与回路安排要和现场一致：联调必须两条固定照明回路，单灯必须有接线位置。
    arrangement = resolve_test_light_arrangement(
        booth_no, points, test_type, source_ids=source_ids)
    if not arrangement["ok"]:
        return {"ok": False, "capable": False,
                "reason": arrangement["reason"], "permit": permit,
                "arrangement": arrangement}

    return {"ok": True, "capable": True, "reason": "试灯许可可以签发",
            "permit": permit, "circuits": circuits, "arrangement": arrangement}


def validate_temporary_circuit_signoff(entry_id: int) -> dict[str, Any]:
    """临时回路单核验：必须绑定本展位、有配电点位并通过安全核验（巡检或现场签认）。"""
    circuit = store.find("temporary_circuit", entry_id)
    if circuit is None:
        return {"ok": False, "reason": f"临时回路单 {entry_id} 不存在"}

    booth_no = str(circuit.get("所属展位", ""))
    if store.find_booth(booth_no) is None:
        return {"ok": False, "reason": f"展位 {booth_no} 不存在"}
    if not str(circuit.get("配电点位", "")).strip():
        return {"ok": False, "reason": "临时回路单缺少配电点位，不能作为接线依据"}
    if circuit.get("replaced_by"):
        return {"ok": False, "reason": f"临时回路单已由固定回路 {circuit.get('replaced_by')} 替代"}

    declared = str(circuit.get("安全核验", "")).strip()
    if declared == "已通过":
        return {"ok": True, "reason": "临时回路单可核验", "circuit": circuit}
    if declared == "未通过":
        return {"ok": False, "reason": "临时回路单安全核验未通过，不能作为接线依据"}

    # 现场未单独签认时，以展位安全巡检结论为准。
    safety = check_safety_gate(booth_no)
    if not safety["ok"]:
        return {
            "ok": False,
            "reason": f"展位 {booth_no} 安全巡检未通过，临时回路单不能核验",
            "safety_check": safety,
        }
    return {
        "ok": True,
        "reason": "展位安全巡检已通过，临时回路单可核验",
        "circuit": circuit,
        "safety_check": safety,
        "stamp": "已通过",
    }


def issue_test_light_permit(entry_id: int, result: str = "") -> dict[str, Any]:
    """签发试灯许可：核验通过后写入结论并记录事件。"""
    validation = validate_test_light_permit(entry_id)
    if not validation["ok"]:
        return validation

    permit = store.find("test_light_permit", entry_id)
    before_state = copy.deepcopy(permit)
    permit["status"] = "已确认"
    permit["pending"] = False
    permit["abnormal"] = False
    if result:
        permit["实测结果"] = result
        permit["采用状态"] = "待联调采用"

    store.event_log.record(
        module="test_light_permit",
        entry_id=entry_id,
        action="签发试灯许可",
        before=before_state,
        after=copy.deepcopy(permit),
        extra={
            "booth_no": str(permit.get("展位编号", "")),
            "test_type": str(permit.get("试灯类型", "")),
            "light_points": parse_light_points(str(permit.get("灯位点位", ""))),
            "circuit_source": str(permit.get("回路来源", "")),
            "circuit_source_id": str(permit.get("回路来源编号", "") or ""),
        },
    )
    store.rebuild_indices()
    return {"ok": True, "reason": "试灯许可已签发", "permit": permit, "validation": validation}


def complete_single_test(
    entry_id: int,
    result: str,
    *,
    distribution_point: str | None = None,
) -> dict[str, Any]:
    """登记单灯实测结果；只允许单灯实测许可且只有一个灯位。"""
    validation = validate_test_light_permit(entry_id)
    if not validation["ok"]:
        return validation
    permit = validation["permit"]
    if str(permit.get("试灯类型", "")) != SINGLE_TEST_TYPE:
        return {"ok": False, "reason": "只有单灯实测许可可以登记单灯实测结果"}
    points = parse_light_points(str(permit.get("灯位点位", "")))
    if len(points) != 1:
        return {"ok": False, "reason": "单灯实测许可必须且只能包含一个灯位"}
    if not str(result or "").strip():
        return {"ok": False, "reason": "单灯实测结果不能为空"}
    expected_dp = str(permit.get("配电点位", ""))
    if distribution_point and distribution_point != expected_dp:
        return {"ok": False, "reason": "实测配电点位与许可不一致"}

    before_state = copy.deepcopy(permit)
    permit["status"] = "已确认"
    permit["pending"] = False
    permit["实测结果"] = str(result).strip()
    permit["采用状态"] = "待联调采用"
    store.event_log.record(
        module="test_light_permit",
        entry_id=entry_id,
        action="单灯实测",
        before=before_state,
        after=copy.deepcopy(permit),
        extra={
            "booth_no": str(permit.get("展位编号", "")),
            "light_point": points[0],
            "circuit_source": str(permit.get("回路来源", "")),
            "circuit_source_id": str(permit.get("回路来源编号", "") or ""),
            "distribution_point": expected_dp,
        },
    )
    store.rebuild_indices()
    return {"ok": True, "reason": "单灯实测已完成", "permit": permit, "validation": validation}


def adopt_single_test_for_joint(joint_permit_id: int, single_permit_id: int) -> dict[str, Any]:
    """联调许可引用既有单灯实测；临时回路单失效时该实测不能采用。"""
    joint = store.find("test_light_permit", joint_permit_id)
    single = store.find("test_light_permit", single_permit_id)
    if joint is None:
        return {"ok": False, "reason": f"联调许可 {joint_permit_id} 不存在"}
    if single is None:
        return {"ok": False, "reason": f"单灯实测许可 {single_permit_id} 不存在"}
    if str(joint.get("试灯类型", "")) != JOINT_TEST_TYPE:
        return {"ok": False, "reason": "目标许可不是联调验收类型"}
    if str(single.get("试灯类型", "")) != SINGLE_TEST_TYPE:
        return {"ok": False, "reason": "来源许可不是单灯实测类型"}
    if not str(single.get("实测结果", "")).strip():
        return {"ok": False, "reason": "单灯实测尚未登记结果，不能给联调采用"}
    if str(single.get("采用状态", "")) in ("已采用", "已失效"):
        reason = f"单灯实测当前为{single.get('采用状态', '')}，不能重复采用"
        if _normalize_source(single.get("回路来源", "")) == PERMIT_SOURCE_TEMPORARY:
            reason += "；临时回路单已失效的实测不能给联调采用"
        return {"ok": False, "reason": reason}
    if str(joint.get("展位编号", "")) != str(single.get("展位编号", "")):
        return {"ok": False, "reason": "联调许可与单灯实测不属于同一展位"}
    joint_points = parse_light_points(str(joint.get("灯位点位", "")))
    single_points = parse_light_points(str(single.get("灯位点位", "")))
    if not single_points or single_points[0] not in joint_points:
        return {"ok": False, "reason": "单灯实测灯位不在联调许可的灯位范围内"}

    source = _normalize_source(single.get("回路来源", ""))
    source_id = str(single.get("回路来源编号", "") or "")
    if source == PERMIT_SOURCE_TEMPORARY:
        circuit = next(
            (r for r in store.booth_temporary_circuits(str(single.get("展位编号", "")))
             if str(r.get("回路单编号", "")) == source_id),
            None,
        )
        if circuit is None or circuit.get("replaced_by"):
            return {
                "ok": False,
                "reason": f"临时回路单 {source_id} 已失效，之前的单灯实测不能给联调采用",
            }

    capability = resolve_test_light_arrangement(
        str(joint.get("展位编号", "")), joint_points, JOINT_TEST_TYPE)
    if not capability["ok"]:
        return {
            "ok": False,
            "reason": "联调许可仍有灯位未布线，暂不能采用单灯实测",
            "capability": capability,
        }

    before_state = copy.deepcopy(joint)
    joint["采用状态"] = "已采用"
    joint["关联临时试灯"] = str(single.get("许可编号", single_permit_id))
    joint["实测结果"] = f"采用单灯实测：{single.get('实测结果', '')}"
    store.event_log.record(
        module="test_light_permit",
        entry_id=joint_permit_id,
        action="采用单灯实测",
        before=before_state,
        after=copy.deepcopy(joint),
        extra={
            "booth_no": str(joint.get("展位编号", "")),
            "single_permit_id": single_permit_id,
            "single_permit_no": str(single.get("许可编号", "")),
            "circuit_source_id": source_id,
        },
    )
    store.rebuild_indices()
    return {"ok": True, "reason": "联调许可已采用该单灯实测", "permit": joint, "source": single}


def supersede_temporary_circuits(booth_no: str, fixed_circuit_id: int) -> list[dict[str, Any]]:
    """固定回路补登记核验后，作废临时回路单及依赖它的许可。"""
    fixed = store.find("electrical", fixed_circuit_id)
    if fixed is None or str(fixed.get("所属展位", "")) != booth_no:
        return []
    fixed_no = str(fixed.get("回路编号", ""))

    invalidated: list[dict[str, Any]] = []
    for circuit in store.booth_temporary_circuits(booth_no):
        if circuit.get("replaced_by") or circuit.get("status") == "已撤回":
            continue
        before_state = copy.deepcopy(circuit)
        circuit["status"] = "已撤回"
        circuit["pending"] = False
        circuit["replaced_by"] = fixed_no
        circuit["关联固定回路"] = fixed_no
        invalidated.append({
            "kind": "temporary_circuit",
            "id": circuit.get("id"),
            "no": str(circuit.get("回路单编号", "")),
        })
        store.event_log.record(
            module="temporary_circuit",
            entry_id=int(circuit.get("id", 0)),
            action="固定回路补登记-临时回路作废",
            before=before_state,
            after=copy.deepcopy(circuit),
            extra={"booth_no": booth_no, "fixed_circuit_no": fixed_no},
        )

    for permit in store.booth_test_light_permits(booth_no):
        source = _normalize_source(permit.get("回路来源", ""))
        source_id = str(permit.get("回路来源编号", "") or "")
        if source != PERMIT_SOURCE_TEMPORARY or permit.get("status") == "已撤回":
            continue
        circuit = next(
            (r for r in store.booth_temporary_circuits(booth_no)
             if str(r.get("回路单编号", "")) == source_id),
            None,
        )
        if circuit is None or not circuit.get("replaced_by"):
            continue
        before_state = copy.deepcopy(permit)
        permit["status"] = "已撤回"
        permit["pending"] = False
        permit["abnormal"] = True
        permit["采用状态"] = "已失效"
        permit["失效原因"] = f"临时回路单 {source_id} 已由固定回路 {fixed_no} 替代"
        invalidated.append({
            "kind": "test_light_permit",
            "id": permit.get("id"),
            "no": str(permit.get("许可编号", "")),
        })
        store.event_log.record(
            module="test_light_permit",
            entry_id=int(permit.get("id", 0)),
            action="临时回路作废-许可失效",
            before=before_state,
            after=copy.deepcopy(permit),
            extra={
                "booth_no": booth_no,
                "temporary_circuit_no": source_id,
                "fixed_circuit_no": fixed_no,
            },
        )

    store.rebuild_indices()
    return invalidated


def temporary_test_light_trace(booth_no: str) -> dict[str, Any]:
    """用电配置视角：按展位反查临时试灯记录与已失效的回路许可。"""
    if store.find_booth(booth_no) is None:
        return {"ok": False, "reason": f"展位 {booth_no} 不存在"}

    temporary_circuits = [
        {
            "circuit_no": str(c.get("回路单编号", "")),
            "status": c.get("status", ""),
            "distribution_point": str(c.get("配电点位", "")),
            "replaced_by": str(c.get("replaced_by", "")),
            "capacity": _capacity(c),
        }
        for c in store.booth_temporary_circuits(booth_no)
    ]

    permits: list[dict[str, Any]] = []
    for permit in store.booth_test_light_permits(booth_no):
        if _normalize_source(permit.get("回路来源", "")) != PERMIT_SOURCE_TEMPORARY:
            continue
        permits.append({
            "permit_no": str(permit.get("许可编号", "")),
            "id": permit.get("id"),
            "test_type": str(permit.get("试灯类型", "")),
            "circuit_no": str(permit.get("回路来源编号", "") or ""),
            "status": permit.get("status", ""),
            "adoption_status": str(permit.get("采用状态", "")),
            "invalid_reason": str(permit.get("失效原因", "")),
        })

    invalid_permits = [
        p for p in permits
        if p["status"] == "已撤回" or p["adoption_status"] == "已失效"
    ]
    return {
        "ok": True,
        "booth_no": booth_no,
        "temporary_circuits": temporary_circuits,
        "temporary_test_light_records": permits,
        "invalid_circuit_permits": invalid_permits,
    }


def joint_permit_trace(joint_permit_id: int) -> dict[str, Any]:
    """联调单视角：查到关联的临时试灯记录和已失效的回路许可。"""
    joint = store.find("test_light_permit", joint_permit_id)
    if joint is None:
        return {"ok": False, "reason": f"联调许可 {joint_permit_id} 不存在"}
    if str(joint.get("试灯类型", "")) != JOINT_TEST_TYPE:
        return {"ok": False, "reason": "目标许可不是联调验收类型"}

    booth_no = str(joint.get("展位编号", ""))
    linked_no = str(joint.get("关联临时试灯", "")).strip()
    linked = None
    if linked_no:
        for permit in store.booth_test_light_permits(booth_no):
            if str(permit.get("许可编号", "")) == linked_no or str(permit.get("id")) == linked_no:
                linked = permit
                break
    trace = temporary_test_light_trace(booth_no)
    return {
        "ok": True,
        "permit": joint,
        "linked_temporary_test": linked,
        "temporary_test_light_records": trace.get("temporary_test_light_records", []),
        "invalid_circuit_permits": trace.get("invalid_circuit_permits", []),
    }
