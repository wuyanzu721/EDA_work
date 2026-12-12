import sys
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from agent.tbgen import comb_unknown_stimulus

class UnknownInputsTests(unittest.TestCase):
    def test_no_inputs_has_no_unknown_vectors(self):
        self.assertFalse(comb_unknown_stimulus(NS(inputs=lambda:[],ports={})).vectors)
    def test_known_sign_unknown_low_bits_are_included(self):
        i=NS(inputs=lambda:['a','b'],ports={'a':('input',32),'b':('input',32)})
        s=comb_unknown_stimulus(i)
        self.assertIn('000000008000000x',s.hex_lines())
        self.assertIn('000000008000000z',s.hex_lines())
        self.assertTrue(s.strict_required)
    def test_non_nibble_widths_are_valid_bounded_patterns(self):
        i=NS(inputs=lambda:['a','b'],ports={'a':('input',3),'b':('input',5)})
        s=comb_unknown_stimulus(i)
        self.assertLessEqual(len(s.vectors),24)
        self.assertTrue(all(len(v)==2 for v in s.hex_lines()))
        self.assertEqual(len(s.vectors),len(set(s.vectors)))

if __name__=='__main__':unittest.main()
