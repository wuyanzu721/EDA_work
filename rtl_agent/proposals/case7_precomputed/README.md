Experimental case7 candidate: precompute the full STG_WIDTH+1 bit sum before the operand delay chains, retaining their original delay, reset and update schedule. Original stage enable logic, output registers and valid pipeline remain.

Default parameters: 360 → 270 FF bits; primary area 2525.670 → 2057.510; delay 659.13 → 646.42 ps. Alternative synthesis flow also improves. See validation.json for exact baseline/candidate hashes, formal assumptions, measurements and parameter checks.

This is a validated candidate for the recorded baseline, not a general rewrite pass. Finite directed X/Z tests supplement the existing formal model. The original input RTL is preserved. No API calls were required.
