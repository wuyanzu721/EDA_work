"""Search budgets, source boundaries and four-state rotate regression."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent import transfer_search as search
from agent.optimizer import build_graph, Budget
from tools.transfer_bench import designs


def metric(a=100, d=100, a2=100, d2=100):
    return NS(ok=True, area=a, delay=d, alt=NS(ok=True, area=a2, delay=d2))


def variant(name, m, status="verified"):
    return NS(id=name, synth=m, status=status, text=name)


class TransferTests(unittest.TestCase):
    def test_separation(self):
        dev = dict(designs("dev"))
        held = dict(designs("held"))
        self.assertEqual((len(dev), len(held)), (20, 20))
        self.assertFalse(set(dev) & set(held))
        self.assertEqual({k.rsplit("_", 1)[0] for k in dev},
                         {k.rsplit("_", 1)[0] for k in held})

    def test_offline_only(self):
        st = NS(cfg=NS(transfer_search="frontier"), budget=Budget(call_limit=0, accept="proved",
                allow_relaxed=False), budget_left=lambda: True)
        route = build_graph().routes["evaluate_arithmetic"]
        self.assertEqual(route(st), "transfer_search")
        for field, value in (("accept", "bounded"), ("allow_relaxed", True),
                             ("metric", "demo"), ("call_limit", 1)):
            with patch.object(st.budget, field, value):
                self.assertEqual(route(st), "generate")
        st.cfg.transfer_search = "base"
        self.assertEqual(route(st), "generate")

    def test_frontier(self):
        missing = metric(10, 10)
        missing.alt = None
        pool = [variant("failed", metric(5, 5), "fail-sim"), variant("missing", missing),
                variant("tied", metric()), variant("dominated", metric(95, 95, 95, 95)),
                variant("balanced", metric(85, 85, 85, 85)), variant("duplicate", metric(85, 85, 85, 85)),
                variant("area", metric(70, 125, 70, 125), "not-better"),
                variant("speed", metric(120, 60, 120, 60), "no-gain")]
        for mode, wanted in (("single", ["balanced"]), ("frontier", ["balanced", "area", "speed"])):
            self.assertEqual([c.id for c in search.parents(metric(), pool, mode)], wanted)
        self.assertFalse(search.parents(missing, pool, "frontier"))

    def test_cap_and_round_robin(self):
        with tempfile.TemporaryDirectory() as out:
            st = NS(src="original", cfg=NS(transfer_search="frontier"), pending=[], candidates=[],
                    base=metric(), top="dut", outdir=out)
            def create(origin, parent, strategy):
                c = variant(str(len(st.candidates)), metric(80, 90) if not st.candidates else metric(90, 80))
                c.parent = parent
                st.candidates.append(c)
                return c
            def many(src):
                return ((str(i), src + "_" + str(i)) for i in range(40))
            st.new_cand = create
            with patch.object(search, "edits", many):
                search.run(st, lambda s: s.pending.clear())
            self.assertEqual(len(st.candidates), search.FIRST_LIMIT + search.CHILD_LIMIT)
            self.assertEqual([c.parent for c in st.candidates if c.parent], ["0", "1"]*4)

    def test_reject_invalid_shapes(self):
        src = dict(designs("dev"))["rotate_6"]
        for bad in (src.replace("6 -", "5 -"), src.replace("input [5:", "input signed [5:"),
                    src.replace("output [5:", "output [6:"), src.replace("data <<", "count <<"),
                    src.replace("assign y", "// assign y"), src + "module extra; endmodule"):
            self.assertFalse(list(search.edits(bad)))

    def test_default_scope(self):
        for name, src in designs("dev"):
            proposals = list(search.edits(src, rotate_only=True))
            self.assertEqual(bool(proposals), name.startswith("rotate_"))
            self.assertTrue(all(label.startswith("rotate") for label, _ in proposals))

    @unittest.skipUnless(shutil.which("iverilog") and shutil.which("vvp"), "needs Icarus")
    def test_rotate_all_four_state_inputs(self):
        # Includes high impedance at count zero, unknown counts and count > width.
        for width, bits, expected in ((3, 3, 2), (4, 2, 1)):
            src = (f"module gold(input [{width-1}:0] d, input [{bits-1}:0] n, output [{width-1}:0] y);"
                   f"assign y = (d >> n) | (d << ({width} - n)); endmodule\n")
            proposals = list(search.edits(src))
            self.assertEqual(len(proposals), expected)
            for _, rtl in proposals:
                tb = f"""
module tb;
reg [{width-1}:0] d;
reg [{bits-1}:0] n;
wire [{width-1}:0] a, b;
integer i, j;
reg [5:0] vector;
reg [3:0] alphabet;
gold g(d,n,a);
trial t(d,n,b);
initial begin
  alphabet = 4'bzx10;
  for(i=0; i<4096; i=i+1) begin
    for(j=0; j<6; j=j+1) vector[j] = alphabet[(i >> (2*j)) & 3];
    {{d,n}} = vector;
    #1;
    if(a !== b) $fatal(1,"mismatch d=%b n=%b a=%b b=%b",d,n,a,b);
  end
end
endmodule
"""
                with tempfile.TemporaryDirectory() as d:
                    Path(d, "test.v").write_text(src + rtl.replace("gold", "trial") + tb)
                    subprocess.run(["iverilog", "-g2012", "-o", "sim", "test.v"], cwd=d, check=True)
                    subprocess.run(["vvp", "sim"], cwd=d, check=True)
