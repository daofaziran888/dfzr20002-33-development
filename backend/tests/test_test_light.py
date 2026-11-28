"""试灯许可业务链路测试。

覆盖：
1. 未登记回路不能按负荷为零放行
2. 无配电点位不能领普通试灯许可
3. 隔壁展位同号回路不能代用
4. 无可用回路灯光交底的明确结论
5. 临时回路单只可办单灯实测
6. 现场此刻可办理哪些试灯（单灯/联调）
7. 补登记固定回路后从原单继续
8. 临时试灯记录与已失效回路许可反查
9. 单灯实测能否给联调采用
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.services import exhibition, service_for
from app.store import store
from app.seed import SEED_ROWS


def reset_store():
    """就地把内存仓库恢复成种子状态，保证各用例之间互不影响。"""
    snapshot = {k: [dict(r) for r in v] for k, v in SEED_ROWS.items()}
    store._tables = snapshot
    store._id_counters = {
        name: (max(int(r.get("id", 0)) for r in rows) if rows else 0)
        for name, rows in snapshot.items()
    }
    store.event_log.entries.clear()
    store.rebuild_indices()
    return store


def setUpModule():
    reset_store()


def tearDownModule():
    reset_store()


class TestNoCircuitQuota(unittest.TestCase):
    """尚未登记回路不能按负荷为零直接放行。"""

    def test_booth_without_circuits_blocks(self):
        result = exhibition.check_electrical_quota("BOOT-B01")
        self.assertFalse(result["ok"])
        self.assertIn("尚未登记", result["reason"])
        self.assertEqual(result["quota"]["total_circuit_power"], 0)
        self.assertEqual(result["quota"]["registered_circuit_count"], 0)

    def test_booth_with_circuits_still_checks_load(self):
        result = exhibition.check_electrical_quota("BOOT-A01")
        self.assertTrue(result["ok"])


class TestPermitEntryGuards(unittest.TestCase):
    """试灯许可登记的硬约束。"""

    def test_no_distribution_point_rejected(self):
        svc = service_for("test_light_permit")
        _, errors = svc.create_entry({
            "许可编号": "TLP-GUARD-1", "展位编号": "BOOT-A01",
            "灯位点位": "A区(3,5,8)", "试灯类型": "单灯实测",
            "回路来源": "固定回路", "回路来源编号": "ELEC-A01-1",
            "配电点位": "", "允许接入灯数": 1,
        })
        self.assertTrue(any("配电点位" in e for e in errors), errors)

    def test_cross_booth_circuit_rejected(self):
        svc = service_for("test_light_permit")
        _, errors = svc.create_entry({
            "许可编号": "TLP-GUARD-2", "展位编号": "BOOT-A02",
            "灯位点位": "A区(1,1,4)", "试灯类型": "单灯实测",
            "回路来源": "固定回路", "回路来源编号": "ELEC-A01-1",
            "配电点位": "A01-照明配电箱P1", "允许接入灯数": 1,
        })
        self.assertTrue(any("不能代用" in e for e in errors), errors)

    def test_temporary_circuit_cannot_do_joint_test(self):
        svc = service_for("test_light_permit")
        _, errors = svc.create_entry({
            "许可编号": "TLP-GUARD-3", "展位编号": "BOOT-A01",
            "灯位点位": "A区(3,5,8);A区(6,5,8)", "试灯类型": "联调验收",
            "回路来源": "临时回路", "回路来源编号": "TMP-A01-1",
            "配电点位": "A01-临时配电点T1", "允许接入灯数": 1,
        })
        self.assertTrue(errors, "临时回路单不能办联调验收")


class TestNoCircuitBriefing(unittest.TestCase):
    """无可用回路时的设备处理入口。"""

    def test_briefing_for_no_circuit_gives_result(self):
        svc = service_for("lighting_briefing")
        entry, errors = svc.create_entry({
            "展位编号": "BOOT-B01", "灯位点位": "B区(9,9,4)", "设备名称": "临时展灯",
            "交底类型": "无可用回路", "可接入灯数": 0,
        })
        self.assertFalse(errors, errors)
        self.assertEqual(entry["交底类型"], "无可用回路")
        self.assertEqual(entry["可接入灯数"], 0)
        self.assertFalse(
            exhibition.resolve_test_light_arrangement("BOOT-B01", ["B区(9,9,4)"], "单灯实测")["ok"]
        )

    def test_lighting_scheme_without_circuit_has_entry(self):
        light = service_for("lighting")
        entry, errors = light.create_entry({
            "灯位坐标": "B区(8,8,4)", "色温设定": "3000K", "光束角度": "25",
            "备注说明": "BOOT-B01主照明", "负责人": "吴影音",
        })
        self.assertFalse(errors, errors)
        confirmed, message = light.run_action(entry["id"], "登记灯光交底")
        self.assertIsNotNone(confirmed, message)
        self.assertEqual(confirmed["交底类型"], "无可用回路")
        self.assertIn("暂无接线位置", message)


class TestSiteTestLightCapability(unittest.TestCase):
    """现场此刻可办理哪些试灯。"""

    def setUp(self):
        reset_store()

    def test_single_test_available_but_joint_not(self):
        single = exhibition.evaluate_test_light_request(
            "BOOT-A01", ["A区(3,5,8)"], "单灯实测")
        joint = exhibition.evaluate_test_light_request(
            "BOOT-A01", ["A区(3,5,8)", "A区(6,5,8)"], "联调验收")
        self.assertTrue(single["ok"])
        self.assertFalse(joint["ok"])
        self.assertIn("固定照明回路", joint["reason"])

    def test_temporary_circuit_supports_one_lamp(self):
        single = exhibition.evaluate_test_light_request(
            "BOOT-A01", ["A区(3,5,8)"], "单灯实测", preferred_source_id="TMP-A01-1")
        self.assertTrue(single["ok"])
        self.assertEqual(single["assignments"][0]["source"], "临时回路")


class TestFullTestLightFlow(unittest.TestCase):
    """拿临时回路单申请单灯实测 → 补登记固定回路 → 从原单继续。"""

    def setUp(self):
        reset_store()
        self.svc = service_for("test_light_permit")
        self.elec = service_for("electrical")

    def _new_single_permit(self, permit_no, point, temp_no, dp):
        return self.svc.create_entry({
            "许可编号": permit_no, "展位编号": "BOOT-A01", "灯位点位": point,
            "试灯类型": "单灯实测", "回路来源": "临时回路", "回路来源编号": temp_no,
            "配电点位": dp, "允许接入灯数": 1,
        })

    def test_temp_permit_single_test_then_supersede(self):
        permit, errors = self._new_single_permit(
            "TLP-FLOW-1", "A区(3,5,8)", "TMP-A01-1", "A01-临时配电点T1")
        self.assertFalse(errors, errors)
        issued, message = self.svc.run_action(permit["id"], "签发试灯许可")
        self.assertIsNotNone(issued, message)
        tested, message = self.svc.run_action(permit["id"], "记录单灯实测")
        self.assertIsNotNone(tested, message)
        self.assertEqual(tested["采用状态"], "待联调采用")

        # 联调单仍待布线，不能签发。
        _, message = self.svc.run_action(1, "签发试灯许可")
        self.assertIn("待布线", message)

        # 补登记一条带配电点位的小功率固定照明回路并核验。
        fixed, errors = self.elec.create_entry({
            "回路编号": "ELEC-A01-FLOW", "额定功率": "5", "所属展位": "BOOT-A01",
            "回路用途": "照明", "配电点位": "A01-照明配电箱P1", "允许接入灯数": 1,
        })
        self.assertFalse(errors, errors)
        verified, message = self.elec.run_action(fixed["id"], "核验用电")
        self.assertIsNotNone(verified, message)

        # 临时回路单与依赖它的许可都失效，但记录仍可反查。
        self.assertEqual(store.find("temporary_circuit", 1)["replaced_by"], "ELEC-A01-FLOW")
        permit_now = store.find("test_light_permit", permit["id"])
        self.assertEqual(permit_now["采用状态"], "已失效")
        trace = exhibition.temporary_test_light_trace("BOOT-A01")
        self.assertTrue(trace["invalid_circuit_permits"])

        # 从原联调单继续：改成两条固定照明回路后可签发。
        joint = store.find("test_light_permit", 1)
        joint.update({
            "回路来源": "固定回路",
            "回路来源编号": "ELEC-A01-1;ELEC-A01-FLOW",
            "配电点位": "",
            "允许接入灯数": 2,
        })
        issued_joint, message = self.svc.run_action(1, "签发试灯许可")
        self.assertIsNotNone(issued_joint, message)

        # 已失效的临时实测不能再给联调采用。
        adopted = exhibition.adopt_single_test_for_joint(1, permit["id"])
        self.assertFalse(adopted["ok"])
        self.assertIn("已失效", adopted["reason"])

        trace = exhibition.joint_permit_trace(1)
        self.assertEqual(trace["permit"]["许可编号"], "TLP-A01-JOINT")
        self.assertTrue(trace["temporary_test_light_records"])
        self.assertTrue(trace["invalid_circuit_permits"])

    def test_temp_permit_single_lamp_only(self):
        permit, errors = self._new_single_permit(
            "TLP-FLOW-2", "A区(3,5,8);A区(5,5,8)", "TMP-A01-1", "A01-临时配电点T1")
        self.assertTrue(errors, "临时回路单只可接一盏灯")


if __name__ == "__main__":
    unittest.main(verbosity=2)
