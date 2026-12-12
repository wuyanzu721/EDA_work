import unittest
from pipeline_boundary_cases import Case,fixtures,render

class PipelineBoundaryContractTests(unittest.TestCase):
    def test_safe_contract_and_bit_accounting(self):
        c=Case('normal',16,3).contract()
        self.assertTrue(c['eligible_for_initial_rule']);self.assertEqual(c['expected_saved_bits'],45)
    def test_unproven_conditions_are_not_eligible(self):
        for c in (Case('extra',extra_consumer=True),Case('independent',capture='independent'),
                  Case('signed',signed=True),Case('reset',reset_a=1),Case('unreset',reset='none'),Case('one',width=1)):
            self.assertFalse(c.contract()['eligible_for_initial_rule'],c.name)
    def test_fixture_pairs_keep_interface(self):
        for c in fixtures():
            self.assertEqual(render(c,False).splitlines()[0],render(c,True).splitlines()[0])
    def test_full_sum_width_and_unconditional_pipeline(self):
        s=render(Case('basic',16,3),True)
        self.assertIn('reg [16:0] p0;',s)
        self.assertIn("p0 <= {1'b0,a} + {1'b0,b};",s)
        self.assertNotIn('if (en_a)',s)
    def test_nonzero_reset_is_mapped_not_implicitly_zeroed(self):
        s=render(Case('reset',reset_a=1,reset_b=2),True)
        self.assertIn("p0 <= 5'd3;",s)

if __name__=='__main__':unittest.main()
