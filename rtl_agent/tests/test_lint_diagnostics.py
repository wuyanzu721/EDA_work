import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch
from agent.synth import lint

class LintDiagnosticTests(unittest.TestCase):
    def test_logic_loop_retains_cell_and_wire_evidence(self):
        output='Warning: found logic loop in module dut:\n    cell $sub$input.v:17$4 ($sub)\n    wire \\remainder5 [0]\nWarning: found logic loop in module dut:\n    wire \\remainder4 [0]\n'
        with patch('agent.synth.run_cmd',return_value=(1,output,"ERROR: Found 40 problems in 'check -assert'.",0)):
            ok,message,warnings=lint(NS(yosys='yosys'),['input.v'],'dut')
        self.assertFalse(ok)
        self.assertIn('remainder5',message)
        self.assertIn('input.v:17',message)
        self.assertIn('Found 40 problems',message)
        self.assertNotIn('remainder4',message)
        self.assertEqual(len(warnings),2)

    def test_syntax_error_still_reported(self):
        with patch('agent.synth.run_cmd',return_value=(1,'','ERROR: syntax error at input.v:3',0)):
            ok,message,_=lint(NS(yosys='yosys'),['input.v'],'dut')
        self.assertFalse(ok)
        self.assertEqual(message,'ERROR: syntax error at input.v:3')
