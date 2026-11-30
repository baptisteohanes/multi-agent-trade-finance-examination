"""A31 follow-up: the workflow's approval policy accepts a DUAL_USE alert for goods classified `dual_use` OR `controlled` (sim-core-banking accepts both).

The policy lives in `Demo/src/workflow/runtime/approval_policies.py`; its own test directory belongs to another unit, so this focused test sits with the agent tests, next to the instruction
step (tf-screening step 7) and the `raise_aml_alert.alert_type` description that name the two classes. It needs only the standard library and the vendored `tfdemo_common`.
"""

import os
import sys
import unittest
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parents[2] / "workflow"
sys.path.insert(0, str(WORKFLOW))
from runtime import approval_policies as P     # noqa: E402

OUT = Path(__file__).resolve().parents[1] / "build" / "out"


class FakeStore:
    def __init__(self, goods=(), existing=False, run_ref="PRS-1"):
        self.goods, self.existing, self.run_ref, self.asked = set(goods), existing, run_ref, []

    def screening_run(self, run_id):
        return {"run_id": run_id, "presentation_ref": self.run_ref, "results": [], "tbml": {"flags": []}} if run_id == "RUN-1" else None

    def alert_exists(self, ref, run_id, alert_type):
        return self.existing

    def goods_with_class(self, ref, goods_class):
        self.asked.append(goods_class)
        return goods_class in self.goods


def decide(store, alert_type="DUAL_USE", run_id="RUN-1"):
    return P.decide_approval(store, "live", "tf-screening", "PRS-1", "raise_aml_alert", {"presentation_ref": "PRS-1", "run_id": run_id, "alert_type": alert_type, "rule_ids": [], "summary": "s"})


class DualUseAlertPolicyTests(unittest.TestCase):
    def test_the_two_classes_are_the_ones_core_banking_accepts(self):
        self.assertEqual(P.DUAL_USE_GOODS_CLASSES, ("dual_use", "controlled"))

    def test_a_dual_use_goods_class_supports_the_alert(self):
        d = decide(FakeStore({"dual_use"}))
        self.assertTrue(d.approve, d.reason)

    def test_a_controlled_goods_class_supports_the_alert(self):
        store = FakeStore({"controlled"})
        d = decide(store)
        self.assertTrue(d.approve, d.reason)
        self.assertEqual(store.asked, ["dual_use", "controlled"])        # dual_use is asked first, then controlled

    def test_other_classes_or_none_do_not_support_it(self):
        for goods in (set(), {"sharia_prohibited"}, {"ordinary"}):
            d = decide(FakeStore(goods))
            self.assertFalse(d.approve, goods)
            self.assertEqual(d.reason, "no rule result supports this alert type")

    def test_the_other_refusals_still_come_first(self):
        self.assertFalse(decide(FakeStore({"controlled"}, existing=True)).approve)              # a second alert of the same type for the run
        self.assertFalse(decide(FakeStore({"controlled"}, run_ref="PRS-2")).approve)             # a run of another presentation
        self.assertFalse(decide(FakeStore({"controlled"}), run_id="RUN-X").approve)              # an unknown run

    def test_goods_classes_do_not_support_another_alert_type(self):
        self.assertFalse(decide(FakeStore({"controlled", "dual_use"}), alert_type="OTHER").approve)
        self.assertFalse(decide(FakeStore({"controlled", "dual_use"}), alert_type="TBML").approve)

    def test_the_agent_instruction_and_tool_text_name_the_same_two_classes(self):
        text = " ".join((OUT / "compiled" / "tf-screening.instructions.md").read_text(encoding="utf-8").split())
        self.assertIn("returns the class `dual_use` or `controlled` for any goods line", text)
        import json
        tool = next(t for s in json.loads((OUT / "tool-catalogue.json").read_text(encoding="utf-8"))["servers"] for t in s["tools"] if t["name"] == "raise_aml_alert")
        self.assertIn("dual_use or controlled", tool["input_schema"]["properties"]["alert_type"]["description"])


if __name__ == "__main__":
    unittest.main()
