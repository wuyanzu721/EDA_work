"""Fail closed on missing timing, incomplete mapping and inconsistent area."""
import sys
from pathlib import Path
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent.synth import SynthResult, _mapped_metrics


class MeasurementTests(unittest.TestCase):
    def measure(self, types, area, log="Delay = 12.50 ps"):
        lib = {"INV_X1": {"area": .5, "seq": False, "pins": {}},
               "DFF_X1": {"area": 5, "seq": True, "pins": {}}}
        module = {"cells": {str(i): {"type": t, "connections": {}} for i, t in enumerate(types)}}
        r = SynthResult()
        r.area = area
        _mapped_metrics(r, module, lib, log)
        return r

    def test_netlist_inventory_recovers_registers_without_stat_cell_table(self):
        r = self.measure(["DFF_X1", "INV_X1"], 5.5)
        self.assertTrue(r.ok, r.error)
        self.assertEqual(r.seq_area, 5)
        self.assertEqual(r.n_ff, 1)
        self.assertEqual(r.area_from_cells, r.area)

    def test_missing_timing_cannot_pass_as_zero(self):
        r = self.measure(["INV_X1"], .5, "ABC changed its log format")
        self.assertFalse(r.ok)
        self.assertIsNone(r.delay)

    def test_register_only_and_wire_only_can_have_zero_comb_delay(self):
        for cells, area in ((["DFF_X1"], 5), ([], 0)):
            r = self.measure(cells, area, "")
            self.assertTrue(r.ok, r.error)
            self.assertEqual(r.delay, 0)

    def test_unmapped_cells_are_not_free(self):
        r = self.measure(["UNKNOWN"], 0)
        self.assertFalse(r.ok)
        self.assertEqual(r.unmapped, ["UNKNOWN"])

    def test_stat_missing_or_inconsistent_is_rejected(self):
        for area in (None, 100):
            self.assertFalse(self.measure(["INV_X1"], area).ok)


if __name__ == "__main__":
    unittest.main()
