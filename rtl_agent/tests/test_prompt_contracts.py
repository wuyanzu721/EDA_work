import sys
from pathlib import Path
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from agent import prompts,comb_edit
from types import SimpleNamespace as NS

class PromptContractTests(unittest.TestCase):
    def test_current_policies_do_not_assume_binary_only_or_no_sharing(self):
        for metric in ('full','demo'):
            text=prompts.system(metric)
            self.assertNotIn('inputs are always driven with 0/1',text)
            self.assertNotIn('does NO resource sharing',text)
            self.assertNotIn('never explicit sensitivity',text)
            self.assertIn('X/Z may occur on inputs',text)
            self.assertIn('mapped evidence',text)
    def test_comb_scope_agrees_with_general_prompt(self):
        text=comb_edit.messages(prompts.system('full'),'module x; endmodule','module x; endmodule',
                                'x',NS(describe=lambda:'baseline'),None)[0]['content']
        self.assertIn('Preserve its event header exactly',text)
        self.assertNotIn('Never add registers',text)

if __name__=='__main__':unittest.main()
