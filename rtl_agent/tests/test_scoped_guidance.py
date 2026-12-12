import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from agent.scoped_guidance import opportunities,prepare
from agent.optimizer import Candidate


class ScopedGuidanceTests(unittest.TestCase):
    src='module x;\nassign z=a+b+ci;\n\nassign q=c+d+cj;\n\nassign p=x?y:z;\nendmodule'
    def data(self,cand,others,src=None):
        return prepare(src or self.src,NS(area=10,seq_area=0,cells={},alt=None,ltp_path=[]),NS(is_sequential=False),{},cand,others)

    def test_distinct_parallel_slots_independent_of_completion(self):
        a,b=Candidate('c01','init'),Candidate('c02','init')
        first=self.data(a,[a,b]);second=self.data(b,[a,b])
        self.assertNotEqual(first['selected']['focus_key'],second['selected']['focus_key'])
        a.status='format';a.guidance=first
        self.assertEqual(second['selected'],self.data(b,[a,b])['selected'])

    def test_duplicate_expression_is_offered_once(self):
        cards,_=opportunities('module x;\nassign x=a+b;\n\nassign y=b+a;\nendmodule')
        self.assertEqual(len(cards),1)
        self.assertNotEqual(cards[0]['kind'],'repeated_expression')

    def test_cross_block_assignment_excluded(self):
        src='module x;\nassign z = a +\n\n b;\nendmodule'
        cards,excluded=opportunities(src)
        self.assertFalse(cards);self.assertEqual(excluded,1)

    def test_parent_repair_retains_location_and_refine_skips_completed(self):
        a=Candidate('c01','init');a.guidance=self.data(a,[a]);a.status='fail-sim'
        b=Candidate('c02','repair',parent='c01')
        self.assertEqual(self.data(b,[a,b])['selected']['focus_key'],a.guidance['selected']['focus_key'])
        c=Candidate('c03','refine')
        self.assertNotEqual(self.data(c,[a,c])['selected']['focus_key'],a.guidance['selected']['focus_key'])

    def test_exhaustion_does_not_recycle_first_slot(self):
        a,b=Candidate('c01','init'),Candidate('c02','init')
        src='module x;\nassign z=a+b;\nendmodule'
        self.assertEqual(self.data(b,[a,b],src)['selected']['kind'],'scope_exhausted')

    def test_constant_slices_are_wires_not_arithmetic(self):
        src="module x; parameter N=16; localparam integer W=8;\nassign x=a[N-1:0];\n\nassign y=b[W*2-1:8];\n\nassign z=c[7:0];\nendmodule"
        self.assertFalse(opportunities(src)[0])

    def test_dynamic_index_and_real_arithmetic_are_kept(self):
        src='module x; parameter N=16;\nassign x=a[index+1];\n\nassign y=a[N-1:0]+b[N-1:0];\nendmodule'
        cards,_=opportunities(src)
        self.assertEqual(len(cards),2)
