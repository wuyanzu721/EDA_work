"""Synthesis-based evaluation with Yosys.

Final course evaluation (teacher, 2026-12): Yosys measures the complete area (registers included)
and the longest-path delay -> `full_eval` / `evaluate(metric="full")`, the default metric.

The demo scoring script (kept as metric "demo" and for the literal course numbers in reports):

Course script (opti_demo/run_demo.sh):
    read_verilog -sv F; read_liberty -lib LIB; hierarchy -top TOP; proc; opt; techmap; opt;
    abc -liberty LIB; stat -liberty LIB; ltp
    area  = last  "Chip area for module '...': X"
    delay = last  "(length=N)"   (ltp = longest topological path, FF cells included)

Note: the course script does not flatten. For hierarchical inputs it then reports the area of
whatever module is printed last, which is meaningless.  We therefore score every design flattened
(identical numbers for the single-module designs we emit) and additionally record the literal
course numbers for the report.
"""

import json
import os
import re
import tempfile
import shutil
import hashlib
from collections import Counter
from pathlib import Path

from .util import run_cmd, tail

AREA_RE = re.compile(r"Chip area for module '([^']*)': ([0-9.]+)")
TOP_AREA_RE = re.compile(r"Chip area for top module '([^']*)': ([0-9.]+)")
LTP_RE = re.compile(r"\(length=([0-9]+)\)")
CELL_RE = re.compile(r"^\s+(\S+)\s+([0-9]+)\s*$", re.M)
NEW_CELLS_HDR = re.compile(r"^\s+\d+\s+(?:[0-9.]+\s+)?cells\s*$", re.M)
NEW_CELL_RE = re.compile(r"^\s+([0-9]+)\s+(?:(?:[0-9.]+|-)\s+)?(\S+)\s*$", re.M)


def _q(path):
    # yosys command-line quoting for paths with spaces
    path = path.replace("\\", "/")
    return '"' + path + '"' if " " in path else path


def read_cmds(files):
    return "; ".join(f"read_verilog -sv {_q(f)}" for f in files)


class SynthResult:
    """One synthesis evaluation.

    `area` and `delay` are the optimization metric; `depth` is the timing guard:
      metric "full" (default, the course's final evaluation): area = all cells incl. flip-flops
        (dfflibmap), delay = longest combinational path in ps (ABC `stime` on the liberty mapping,
        register-to-register / port paths), depth = cells on the longest such path (what Yosys `sta`
        reports under `read_liberty -unit_delay`).
      metric "demo" (opti_demo run_demo.sh): area = combinational cells only, delay = depth = `ltp`.
    """

    def __init__(self):
        self.ok = False
        self.metric = "demo"
        self.area = None          # float (um^2)
        self.delay = None         # float: ps (full) or ltp (demo)
        self.depth = None         # int: cells on the longest path (full) or ltp (demo)
        self.seq_area = None      # flip-flop/latch area (full metric)
        self.hier_area = None     # "Chip area for top module" (whole hierarchy), non-flattened runs only
        self.ltp = None           # int, Yosys `ltp` (FF cells included)
        self.cells = {}           # cell type -> count (from the last stat block)
        self.n_ff = 0
        self.unknown_area_cells = []
        self.ltp_path = []        # named signals along the critical path (feedback for the LLM)
        self.path_gates = []
        self.alt = None           # second evaluation flow (metric "full": `synth -flatten` front end)
        self.unmapped = []        # cell types without liberty area after mapping (metric "full")
        self.log = ""
        self.error = ""
        self.seconds = 0.0
        self.area_from_cells = None
        self.artifacts = None

    def to_dict(self):
        return {"ok": self.ok, "metric": self.metric, "area": self.area, "delay": self.delay,
                "depth": self.depth, "seq_area": self.seq_area, "hier_area": self.hier_area, "ltp": self.ltp,
                "cells": self.cells, "n_ff": self.n_ff, "ltp_path": self.ltp_path, "path_gates": self.path_gates,
                "unknown_area_cells": self.unknown_area_cells, "unmapped": self.unmapped,
                "error": self.error[-800:] if self.error else "", "seconds": round(self.seconds, 2),
                "alt": self.alt.to_dict() if self.alt is not None else None,
                "area_from_cells": self.area_from_cells, "artifacts": self.artifacts}

    def timing_ok(self, base):
        """Delay and depth no worse than `base` (the course's "满足延时要求")."""
        return (self.delay is not None and self.depth is not None and self.delay <= base.delay + 1e-6
                and self.depth <= base.depth)

    def describe(self):
        if self.metric == "full":
            return f"area {self.area:.1f}, delay {self.delay:.1f} ps, depth {self.depth}"
        return f"area {self.area:.1f}, ltp {self.ltp}"

    def goal(self):
        """Constraint text for prompts: what a candidate must beat."""
        if self.metric == "full":
            return (f"total area < {self.area:.1f} um^2 (flip-flops included) with longest-path delay "
                    f"<= {self.delay:.1f} ps and <= {self.depth} cells on that path")
        return f"area < {self.area:.1f} and ltp <= {self.ltp}"


def _parse_stat(log, result, use_top_line=False):
    areas = AREA_RE.findall(log)
    tops = TOP_AREA_RE.findall(log)
    if use_top_line and tops:
        result.area = float(tops[-1][1])
    elif areas:
        result.area = float(areas[-1][1])
    if tops:
        result.hier_area = float(tops[-1][1])
    lt = LTP_RE.findall(log)
    if lt:
        result.ltp = int(lt[-1])
    # cell histogram of the last stat block: "Number of cells" + "NAME  COUNT" rows (Yosys <= ~0.55)
    # or a "COUNT [AREA] cells" header + "COUNT [AREA|-] NAME" rows (Yosys 0.6x/0.70)
    old = log.rfind("Number of cells")
    new = max((m.start() for m in NEW_CELLS_HDR.finditer(log)), default=-1)
    idx = max(old, new)
    if idx >= 0:
        block = log[idx: idx + 6000]
        end = block.find("Chip area")
        if end > 0:
            block = block[:end]
        rows = CELL_RE.findall(block) if idx == old else \
            [(name, cnt) for cnt, name in NEW_CELL_RE.findall(block)]
        cells = {}
        for name, cnt in rows:
            if name == "$scopeinfo":       # Yosys >= 0.4x flatten markers, not logic
                continue
            if name.startswith("$") or re.match(r"^[A-Z][A-Z0-9]*_X\d+$", name):
                cells[name] = cells.get(name, 0) + int(cnt)
        result.cells = cells
        result.n_ff = sum(c for n, c in cells.items() if "DFF" in n or "DLATCH" in n or "SR_" in n)
    result.unknown_area_cells = sorted(set(re.findall(r"Area for cell type (\S+) is unknown", log))
                                       - {"$scopeinfo"})
    result.ltp_path = parse_ltp_path(log)


def parse_ltp_path(log, limit=14):
    """Named signals along the longest topological path, e.g. ['A[15]', 'tmp_a[31]', 'odd[3]']."""
    idx = log.rfind("Longest topological path")
    if idx < 0:
        return []
    names = []
    for ln in log[idx:].splitlines()[1:]:
        m = re.match(r"\s*(\d+|ff):\s+(\S+)(\s*\[\d+\])?", ln)
        if not m:
            if names and not ln.strip():
                break
            continue
        sig = m.group(2)
        if not sig.startswith("\\"):
            continue                      # abc-internal net
        name = sig[1:] + (m.group(3).replace(" ", "") if m.group(3) else "")
        base = re.sub(r"\[\d+\]$", "", name)
        if names and re.sub(r"\[\d+\]$", "", names[-1]) == base:
            names[-1] = name
            continue
        names.append(name)
    if len(names) > limit:
        names = names[: limit // 2] + ["..."] + names[-limit // 2:]
    return names


def synth_eval(cfg, files, top, flatten=True, timeout=600, extra_log=False):
    """Score a design with the course flow (optionally flattened). Returns SynthResult."""
    res = SynthResult()
    lib = _q(cfg.lib_file)
    script = (f"{read_cmds(files)}; read_liberty -lib {lib}; hierarchy -top {top}; "
              + ("flatten; " if flatten else "")
              + f"proc; opt; techmap; opt; abc -liberty {lib}; stat -liberty {lib}; ltp")
    rc, out, err, sec = run_cmd([cfg.yosys, "-p", script], timeout=timeout)
    res.seconds = sec
    res.log = out if extra_log else ""
    if rc != 0:
        res.error = tail(_yosys_error(out + err), 1500)
        return res
    _parse_stat(out, res)
    res.ok = res.area is not None and res.ltp is not None
    res.delay = res.depth = res.ltp
    if not res.ok:
        res.error = "could not parse area/ltp from yosys log"
    return res


def course_eval(cfg, files, top, timeout=600):
    """Literal course numbers (no flatten, last 'Chip area for module' line)."""
    return synth_eval(cfg, files, top, flatten=False, timeout=timeout)


# ---------------------------------------------------------------------------------------------
# Full evaluation: register area + longest-path delay (the course's final acceptance criteria)
# ---------------------------------------------------------------------------------------------
DELAY_RE = re.compile(r"Delay\s*=\s*([0-9.]+)\s*ps")
PATH_ENDS_RE = re.compile(r"Start-point = \S+ \((.*?)\)\.\s+End-point = \S+ \((.*?)\)\.")
# Yosys >= ~0.3x liberty script; the installed version's own default is probed at run time
FALLBACK_ABC_LIB = ["strash", "&get -n", "&fraig -x", "&put", "scorr", "dc2", "dretime", "strash",
                    "&get -n", "&dch -f", "&nf", "&put"]
_ABC_LIB_SCRIPT = {}
_LIBERTY = {}


def default_abc_lib_script(cfg):
    """The ABC commands `abc -liberty` runs by default with the installed Yosys (probed once).

    The full evaluation re-runs exactly these commands plus `topo; stime -p`, so the mapping (and
    area) is identical to a plain `abc -liberty` while ABC also reports the critical path delay."""
    key = (cfg.yosys, cfg.lib_file)
    if key not in _ABC_LIB_SCRIPT:
        cmds = []
        with tempfile.TemporaryDirectory(prefix="rtlagent_abcprobe_") as td:
            v = os.path.join(td, "probe.v")
            with open(v, "w", encoding="utf-8") as fh:
                fh.write("module probe(input a, input b, input c, output y); assign y = (a & b) ^ c; endmodule\n")
            lib = _q(cfg.lib_file)
            rc, out, err, _ = run_cmd([cfg.yosys, "-p", f"read_verilog {_q(v)}; read_liberty -lib {lib}; "
                                       f"hierarchy -top probe; proc; techmap; abc -liberty {lib}"], timeout=180)
            if rc == 0:
                for c in re.findall(r"^ABC: \+ (.*?)\s*$", out, flags=re.M):
                    if not re.match(r"(read_blif|read_lib|read_scl|read_constr|write_blif|source)\b", c):
                        cmds.append(c)
        _ABC_LIB_SCRIPT[key] = cmds or list(FALLBACK_ABC_LIB)
    return _ABC_LIB_SCRIPT[key]


def liberty_cells(lib_file):
    """{cell: {"area": float, "seq": bool, "pins": {pin: direction}}} from a liberty file (cached)."""
    if lib_file in _LIBERTY:
        return _LIBERTY[lib_file]
    cells = {}
    try:
        with open(lib_file, encoding="utf-8", errors="replace") as fh:
            text = re.sub(r"/\*.*?\*/", "", fh.read(), flags=re.S)
    except OSError:
        text = ""
    for m in re.finditer(r"\bcell\s*\(\s*\"?([A-Za-z0-9_$]+)\"?\s*\)\s*\{", text):
        depth, i = 1, m.end()
        while i < len(text) and depth:
            depth += {"{": 1, "}": -1}.get(text[i], 0)
            i += 1
        body = text[m.end():i]
        area = re.search(r"\barea\s*:\s*([0-9.]+)", body)
        pins = {p: d for p, d in re.findall(
            r"\bpin\s*\(\s*\"?([A-Za-z0-9_]+)\"?\s*\)\s*\{[^{}]*?\bdirection\s*:\s*\"?(\w+)", body)}
        cells[m.group(1)] = {"area": float(area.group(1)) if area else None, "pins": pins,
                             "seq": bool(re.search(r"\b(ff|latch|ff_bank|latch_bank|statetable)\s*\(", body))}
    _LIBERTY[lib_file] = cells
    return cells


_INTERNAL_SEQ = re.compile(r"^\$_(DFF|DFFE|SDFF|SDFFE|SDFFCE|DFFSR|DFFSRE|ALDFF|ALDFFE|DLATCH|DLATCHSR|SR)_")


def comb_depth(module, lib):
    """Cells on the longest combinational path between ports / sequential cells of a mapped netlist.

    Equals the `sta` result under the unit delay model (every combinational arc = 1)."""
    seq, ins_of, outs_of, driver = set(), {}, {}, {}
    for name, cell in module.get("cells", {}).items():
        t = cell.get("type", "")
        if t == "$scopeinfo":
            continue
        info = lib.get(t)
        dirs = cell.get("port_directions") or (info["pins"] if info else {})
        ins, outs = [], []
        for port, bits in cell.get("connections", {}).items():
            (outs if dirs.get(port) == "output" else ins).extend(b for b in bits if isinstance(b, int))
        if (info and info["seq"]) or _INTERNAL_SEQ.match(t) or t in FF_TYPES:
            seq.add(name)
        ins_of[name], outs_of[name] = ins, outs
        if name not in seq:
            for b in outs:
                driver[b] = name
    memo, state = {}, {}

    def cell_depth(root):
        stack = [root]
        while stack:
            c = stack[-1]
            if c in memo:
                stack.pop()
                continue
            if state.get(c) is None:
                state[c] = 1
                stack.extend(d for d in (driver.get(b) for b in ins_of[c]) if d and d not in memo
                             and state.get(d) != 1)
                continue
            memo[c] = 1 + max((memo.get(driver[b], 0) for b in ins_of[c] if b in driver), default=0)
            stack.pop()
        return memo[root]

    ends = [b for p in module.get("ports", {}).values() if p.get("direction") in ("output", "inout")
            for b in p.get("bits", []) if isinstance(b, int)]
    ends += [b for c in seq for b in ins_of[c]]
    return max((cell_depth(driver[b]) for b in ends if b in driver), default=0)


def path_gates(log, target):
    """Read fanout and cumulative delay from the selected ABC stime path."""
    if not target:
        return []
    groups = re.split(r"(?m)^ABC: WireLoad =", log)
    for group in groups[1:]:
        delay = DELAY_RE.search(group)
        if not delay or abs(float(delay[1]) - target) > 1e-6:
            continue
        pattern = (r"(?m)^ABC: Path\s+\d+ --\s+\d+ :\s*\d+\s+(\d+)\s+(\S+)"
                   r"\s+A\s*=\s*\S+\s+Df\s*=\s*([0-9.]+)")
        return [[gate, int(fanout), float(ps)] for fanout, gate, ps in re.findall(pattern, group)
                if gate != "pi"]
    return []


def _mapped_metrics(res, module, libcells, log):
    """Use the mapped netlist as the cell inventory, independently audit stat totals."""
    res.cells = dict(Counter(c["type"] for c in module.get("cells", {}).values()
                             if c["type"] != "$scopeinfo"))
    res.unmapped = sorted(c for c in res.cells
                          if c not in libcells or libcells[c]["area"] is None)
    res.unknown_area_cells = list(res.unmapped)
    known = {c: n for c, n in res.cells.items() if c not in res.unmapped}
    res.area_from_cells = round(sum(n * libcells[c]["area"] for c, n in known.items()), 6)
    res.seq_area = round(sum(n * libcells[c]["area"] for c, n in known.items()
                             if libcells[c]["seq"]), 6)
    res.n_ff = sum(n for c, n in known.items() if libcells[c]["seq"])
    res.depth = comb_depth(module, libcells)
    delays = [float(x) for x in DELAY_RE.findall(log)]
    # Zero is justified only when the mapped design has no combinational cells.
    has_comb = any(not libcells[c]["seq"] for c in known)
    res.delay = max(delays) if delays else (None if has_comb or res.unmapped else 0.0)
    res.path_gates = path_gates(log, res.delay)
    ends = PATH_ENDS_RE.findall(log)
    if ends and delays:
        start, end = ends[delays.index(res.delay)] if len(ends) == len(delays) else ends[-1]
        res.ltp_path = [s.replace(" ", "") for s in (start, end)]
    problems = []
    if res.unmapped:
        problems.append("incomplete area: unmapped cells " + ", ".join(res.unmapped))
    if res.area is None:
        problems.append("missing stat area")
    elif abs(res.area - res.area_from_cells) > max(.001, abs(res.area) * 1e-6):
        problems.append(f"area cross-check failed: stat={res.area}, cells={res.area_from_cells}")
    if res.delay is None:
        problems.append("missing ABC timing report for a design containing combinational logic")
    res.ok = not problems
    res.error = "; ".join(problems)


def full_eval(cfg, files, top, timeout=600, extra_log=False, flow="demo"):
    """The course's final evaluation: area incl. registers, longest combinational path delay.

    flow "demo":  read; hierarchy; flatten; proc; opt; memory; opt; techmap; opt  (run_demo.sh + memories)
    flow "synth": read; hierarchy; flatten; synth -flatten
    then:         dfflibmap -liberty LIB; abc -liberty LIB (default script + stime -p); stat -liberty LIB
    """
    res = SynthResult()
    res.metric = "full"
    lib = _q(cfg.lib_file)
    with tempfile.TemporaryDirectory(prefix="rtlagent_full_") as td:
        abc_file = os.path.join(td, "timed.abc")
        with open(abc_file, "w", encoding="utf-8") as fh:
            fh.write("\n".join(default_abc_lib_script(cfg) + ["topo", "stime -p"]) + "\n")
        jf = os.path.join(td, "mapped.json")
        prep = (f"synth -top {top} -flatten" if flow == "synth"
                else "proc; opt; memory; opt; techmap; opt")
        script = (f"{read_cmds(files)}; read_liberty -lib {lib}; hierarchy -top {top}; flatten; {prep}; "
                  f"dfflibmap -liberty {lib}; abc -liberty {lib} -script {_q(abc_file)}; "
                  f"stat -liberty {lib}; ltp; write_json {_q(jf)}")
        rc, out, err, sec = run_cmd([cfg.yosys, "-p", script], timeout=timeout)
        res.seconds = sec
        res.log = out if extra_log else ""
        artifact_root = getattr(cfg, "synth_artifacts", None)
        if artifact_root:
            os.makedirs(artifact_root, exist_ok=True)
            dest = tempfile.mkdtemp(prefix=f"{top}_{flow}_", dir=artifact_root)
            res.artifacts = os.path.abspath(dest)
            from .util import write_text, write_json
            write_text(os.path.join(dest, "yosys.log"), out + "\n" + err)
            write_text(os.path.join(dest, "original-script.ys"), script)
            replay = script.replace(_q(abc_file), _q(os.path.join(dest, "timed.abc"))).replace(
                _q(jf), _q(os.path.join(dest, "mapped.json")))
            for i, source in enumerate(files):
                copied = os.path.join(dest, f"input{i}.v")
                shutil.copyfile(source, copied)
                replay = replay.replace(_q(source), _q(copied))
            write_text(os.path.join(dest, "script.ys"), replay)
            shutil.copyfile(abc_file, os.path.join(dest, "timed.abc"))
            if os.path.isfile(jf):
                shutil.copyfile(jf, os.path.join(dest, "mapped.json"))
            write_json(os.path.join(dest, "manifest.json"), {
                "top": top, "flow": flow, "returncode": rc, "seconds": sec,
                "inputs": {os.path.abspath(f): hashlib.sha256(Path(f).read_bytes()).hexdigest() for f in files},
                "liberty_sha256": hashlib.sha256(Path(cfg.lib_file).read_bytes()).hexdigest()})
        if rc != 0 or not os.path.isfile(jf):
            res.error = tail(_yosys_error(out + err), 1500)
            return res
        with open(jf, encoding="utf-8") as fh:
            module = json.load(fh).get("modules", {}).get(top, {})
    _parse_stat(out, res)
    libcells = liberty_cells(cfg.lib_file)
    _mapped_metrics(res, module, libcells, out)
    return res


METRICS = ("full", "demo")


def evaluate(cfg, files, top, metric="full", timeout=600):
    """Optimization metric of a design (see SynthResult).

    "full" scores the design with two front ends: run_demo.sh's `proc; opt; techmap; opt` (primary:
    the course said the final evaluation extends that script with register area and timing) and
    `synth -flatten` (`res.alt`).  A gain must hold under the primary flow; candidates whose gain
    also holds under the second flow rank first (see rank_key)."""
    if metric == "demo":
        return synth_eval(cfg, files, top, timeout=timeout)
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(2) as ex:
        f1 = ex.submit(full_eval, cfg, files, top, timeout, False, "demo")
        f2 = ex.submit(full_eval, cfg, files, top, timeout, False, "synth")
        res, alt = f1.result(), f2.result()
    res.alt = alt
    res.seconds = max(res.seconds, alt.seconds)
    if res.ok and not alt.ok:
        res.ok, res.error = False, "synth-flow evaluation failed: " + alt.error
    return res


def flows(res):
    return [res] + ([res.alt] if getattr(res, "alt", None) is not None else [])


def area_gain(res, base):
    """Area strictly lower under the primary (run_demo front end) evaluation."""
    return res.area < base.area - 1e-9


def timing_kept(res, base):
    """Longest-path delay no worse under the primary evaluation."""
    return res.delay is not None and res.delay <= base.delay + 1e-6


def gain_ok(res, base):
    """A positive, constraint-respecting gain under the primary evaluation (the course's run_demo
    script extended with dfflibmap + timing): delay kept, and either the area drops, or the area is
    kept and the delay drops by >= 0.5%."""
    if not (res is not None and res.ok and base is not None and base.ok and timing_kept(res, base)):
        return False
    return area_gain(res, base) or (res.area <= base.area + 1e-9 and res.delay < base.delay * 0.995)


def robust_gain(res, base):
    """gain_ok under every evaluation flow, with the cell depth of the longest path kept too
    (preferred when ranking: the gain then holds whichever front end the acceptance script uses)."""
    pairs = list(zip(flows(res), flows(base)))
    return (gain_ok(res, base) and all(r.ok and gain_ok(r, b) for r, b in pairs[1:])
            and all(r.depth <= b.depth for r, b in pairs))


def metric_score(res, base):
    """Course weighting 0.5*A/A0 + 0.3*D/D0 under the primary evaluation (lower is better)."""
    if res is None or not res.ok:
        return float("inf")
    return 0.5 * res.area / max(base.area, 1e-9) + 0.3 * res.delay / max(base.delay, 1e-9)


def rank_key(res, base):
    """Area gains before delay-only gains, gains that hold under both front ends first, then score."""
    return (0 if area_gain(res, base) else 1, 0 if robust_gain(res, base) else 1, metric_score(res, base))


def _yosys_error(text):
    lines = text.splitlines()
    keep = [ln for ln in lines if re.search(r"ERROR|Error|error:|syntax error|Warning: .*(latch|driver|undriven|multiple)", ln)]
    if keep:
        return "\n".join(keep[-12:])
    return "\n".join(lines[-15:])


def lint(cfg, files, top, timeout=120):
    """Parse + elaborate with yosys; returns (ok, message, warnings)."""
    script = f"{read_cmds(files)}; hierarchy -check -top {top}; proc; check -assert"
    rc, out, err, _ = run_cmd([cfg.yosys, "-p", script], timeout=timeout)
    warns = [ln.strip() for ln in out.splitlines() if ln.strip().startswith("Warning")]
    if rc != 0:
        # check -assert failing on warnings like multiple drivers -> report them
        message = _yosys_error(out + err)
        # A bare "Found N problems" hides the wires needed to repair a loop.
        loop = re.search(r"Warning: found logic loop.*?(?=\nWarning:|\nERROR:|\Z)",
                         out + err, flags=re.S | re.I)
        if loop:
            message = loop.group(0).strip()[:1400] + "\n" + message
        return False, message, warns
    return True, "", warns


def design_json(cfg, files, top, flatten=True, timeout=180):
    """Elaborated design as yosys JSON (after proc + opt_dff), for structural analysis."""
    with tempfile.TemporaryDirectory(prefix="rtlagent_json_") as td:
        jf = os.path.join(td, "d.json")
        script = (f"{read_cmds(files)}; hierarchy -top {top}; "
                  + ("flatten; " if flatten else "")
                  + ("proc; opt_clean; opt_dff; opt_clean; " if cfg.modern_yosys() else "proc; opt; ")
                  + f"write_json {_q(jf)}")
        rc, out, err, _ = run_cmd([cfg.yosys, "-q", "-p", script], timeout=timeout)
        if rc != 0 or not os.path.isfile(jf):
            return None, _yosys_error(out + err)
        with open(jf, encoding="utf-8") as fh:
            data = json.load(fh)
    mod = data.get("modules", {}).get(top)
    if mod is not None and "parameter_default_values" not in mod:
        # Yosys < 0.10 (e.g. Ubuntu 22.04's 0.9) does not export parameter defaults.
        values = source_param_defaults(cfg, files, top)
        if values:
            mod["parameter_default_values"] = values
    return data, ""


def _top_param_names(files, top):
    """Names of every `parameter` (header and body) declared by module `top`; [] if none/unknown."""
    from .arithmetic import mask_comments
    names = []
    for f in files:
        try:
            with open(f, encoding="utf-8", errors="replace") as fh:
                body = mask_comments(fh.read())
        except OSError:
            continue
        m = re.search(r"\bmodule\s+" + re.escape(top) + r"\b", body)
        e = re.search(r"\bendmodule\b", body[m.end():]) if m else None
        if not e:
            continue
        text = body[m.end():m.end() + e.start()]
        for d in re.finditer(r"\bparameter\b(.*?)(?=[;)]|\bparameter\b|\binput\b|\boutput\b|\binout\b)",
                             text, flags=re.S):
            decl = re.sub(r"^\s*(?:(?:integer|signed|unsigned|real)\s+|\[[^\]]*\]\s*)*", "", d.group(1))
            names += re.findall(r"(?:^|,)\s*([A-Za-z_][A-Za-z0-9_$]*)\s*=(?!=)", decl)
    return list(dict.fromkeys(names))


def source_param_defaults(cfg, files, top):
    """{name: binary string} of the top's default parameter values, elaborated by iverilog.

    Matches the format of Yosys' `parameter_default_values` (MSB first, 32 bits for integers).
    Returns {} when there are no parameters or they cannot be evaluated (callers fail closed)."""
    names = _top_param_names(files, top)
    if not names:
        return {}
    with tempfile.TemporaryDirectory(prefix="rtlagent_par_") as td:
        tb = os.path.join(td, "par_tb.v")
        lines = [f'    $display("RTLAGENT_PAR {n} %b", u.{n});' for n in names]
        with open(tb, "w", encoding="utf-8") as fh:
            fh.write("module rtlagent_par_tb;\n  " + top + " u ();\n  initial begin\n"
                     + "\n".join(lines) + "\n    $finish;\n  end\nendmodule\n")
        sim = os.path.join(td, "par.vvp")
        rc, out, err, _ = run_cmd([cfg.iverilog, "-g2012", "-o", sim, "-s", "rtlagent_par_tb", tb]
                                  + list(files), timeout=60)
        if rc != 0:
            return {}
        rc, out, err, _ = run_cmd([cfg.vvp, "-n", sim], timeout=60)
    values = dict(re.findall(r"^RTLAGENT_PAR (\S+) ([01]+)\s*$", out or "", flags=re.M))
    return values if set(values) == set(names) else {}


FF_TYPES = ("$dff", "$dffe", "$adff", "$adffe", "$sdff", "$sdffe", "$sdffce", "$dffsr", "$dffsre",
            "$aldff", "$aldffe", "$ff", "$dlatch", "$adlatch", "$dlatchsr", "$sr")


class DesignInfo:
    """Port list + sequential structure, used for testbench generation and prompting."""

    def __init__(self):
        self.top = ""
        self.ports = {}           # name -> (direction, width, signed)
        self.parameters = {}      # elaborated defaults; interface must be preserved
        self.port_order = []
        self.clocks = {}          # port -> 'pos' | 'neg'
        self.async_resets = {}    # port -> active level 0/1
        self.sync_resets = {}     # port -> active level 0/1 (best effort)
        self.n_ff_bits = 0
        self.registers = []       # [(signal name, flip-flop bits)], largest first
        self.has_latch = False
        self.has_memory = False
        self.is_sequential = False
        self.submodules = []
        self.has_x = False
        self.n_lines = 0
        self.notes = []

    def inputs(self):
        return [p for p in self.port_order if self.ports[p][0] == "input"]

    def outputs(self):
        return [p for p in self.port_order if self.ports[p][0] in ("output", "inout")]

    def data_inputs(self):
        ctl = set(self.clocks) | set(self.async_resets) | set(self.sync_resets)
        return [p for p in self.inputs() if p not in ctl]

    def summary(self):
        kind = "sequential" if self.is_sequential else "combinational"
        s = [f"top={self.top}, {kind}, {len(self.ports)} ports, ~{self.n_ff_bits} FF bits"]
        if self.clocks:
            s.append("clocks: " + ", ".join(f"{k}({v}edge)" for k, v in self.clocks.items()))
        if self.async_resets:
            s.append("async resets: " + ", ".join(f"{k}(active-{'high' if v else 'low'})"
                                                 for k, v in self.async_resets.items()))
        if self.sync_resets:
            s.append("sync resets: " + ", ".join(f"{k}(active-{'high' if v else 'low'})"
                                                for k, v in self.sync_resets.items()))
        if self.has_memory:
            s.append("has memory array")
        if self.has_latch:
            s.append("has latch")
        if self.submodules:
            s.append("submodules: " + ", ".join(self.submodules))
        if self.has_x:
            s.append("assigns X (don't-care) values")
        return "; ".join(s)

    def to_dict(self):
        return {"top": self.top, "ports": {k: list(v) for k, v in self.ports.items()},
                "port_order": self.port_order, "clocks": self.clocks,
                "async_resets": self.async_resets, "sync_resets": self.sync_resets,
                "n_ff_bits": self.n_ff_bits, "registers": self.registers, "has_latch": self.has_latch,
                "has_memory": self.has_memory, "is_sequential": self.is_sequential,
                "submodules": self.submodules, "has_x": self.has_x, "notes": self.notes}


_RST_NAME = re.compile(r"(^|_)(rst|reset|clr|clear)(_?n|_b|b)?($|_)|^n?rst|^reset|^rst", re.I)
_CLK_NAME = re.compile(r"(^|_)(clk|clock|ck)($|_|\d)", re.I)


def reset_polarity(p, source_text):
    """Active level (0/1) of a reset input: earliest use in an if-condition wins, name as fallback."""
    from .verilog_utils import strip_comments
    q = re.escape(p)
    one = r"(?:1'b1|1'h1|1'd1|'b1|1)"
    zero = r"(?:1'b0|1'h0|1'd0|'b0|0)"
    high = [rf"if\s*\(\s*{q}\s*\)", rf"if\s*\(\s*{q}\s*===?\s*{one}\s*\)", rf"if\s*\(\s*{q}\s*!==?\s*{zero}\s*\)",
            rf"posedge\s+{q}\b"]
    low = [rf"if\s*\(\s*[!~]\s*{q}\s*\)", rf"if\s*\(\s*{q}\s*===?\s*{zero}\s*\)", rf"if\s*\(\s*{q}\s*!==?\s*{one}\s*\)",
           rf"negedge\s+{q}\b"]
    text = strip_comments(source_text or "")
    best = None
    for level, pats in ((1, high), (0, low)):
        for pat in pats:
            m = re.search(pat, text)
            if m and (best is None or m.start() < best[0]):
                best = (m.start(), level)
    if best is not None:
        return best[1]
    return 0 if re.search(r"(_n|_b|n)$|^n", p, re.I) else 1


def analyze(cfg, files, top, source_text=""):
    """Collect DesignInfo using yosys JSON. Returns (info, error)."""
    from .verilog_utils import find_modules, has_x_assign, count_lines
    info = DesignInfo()
    info.top = top
    data, err = design_json(cfg, files, top, flatten=True)
    if data is None:
        return None, err
    mod = data.get("modules", {}).get(top)
    if mod is None:
        return None, f"top module {top} not found after elaboration"
    info.parameters = mod.get("parameter_default_values", {})
    bit2port = {}
    for name, p in mod.get("ports", {}).items():
        width = len(p["bits"])
        signed = bool(p.get("signed", 0))
        info.ports[name] = (p["direction"], width, signed)
        for i, b in enumerate(p["bits"]):
            if isinstance(b, int):
                bit2port[b] = (name, i)
    # keep source order: yosys JSON preserves declaration order of ports
    info.port_order = list(mod.get("ports", {}).keys())

    def port_of(bits):
        if len(bits) != 1 or not isinstance(bits[0], int):
            return None
        return bit2port.get(bits[0], (None,))[0]

    # signal name of every bit: internal register names first, port names as fallback
    bitname = {}
    nets = sorted(((n, net) for n, net in mod.get("netnames", {}).items() if not net.get("hide_name")),
                  key=lambda x: (x[0] in info.ports, len(x[0])))
    for n, net in nets:
        for b in net.get("bits", []):
            if isinstance(b, int):
                bitname.setdefault(b, n)
    regs = {}

    for cname, cell in mod.get("cells", {}).items():
        ctype = cell.get("type", "")
        params = cell.get("parameters", {})
        conns = cell.get("connections", {})

        def pbool(key, default=1):
            v = params.get(key)
            if v is None:
                return default
            try:
                return int(str(v), 2) & 1
            except ValueError:
                return default
        if ctype in FF_TYPES:
            width = len(conns.get("Q", [])) or 1
            if ctype in ("$dlatch", "$adlatch", "$dlatchsr", "$sr"):
                info.has_latch = True
            info.n_ff_bits += width
            for b in conns.get("Q", []):
                if isinstance(b, int):
                    n = bitname.get(b, "?")
                    regs[n] = regs.get(n, 0) + 1
            if "CLK" in conns:
                pn = port_of(conns["CLK"])
                if pn:
                    info.clocks[pn] = "pos" if pbool("CLK_POLARITY") else "neg"
            if "ARST" in conns:
                pn = port_of(conns["ARST"])
                if pn:
                    info.async_resets[pn] = pbool("ARST_POLARITY")
            if "SRST" in conns:
                pn = port_of(conns["SRST"])
                if pn:
                    info.sync_resets[pn] = pbool("SRST_POLARITY")
            for key in ("SET", "CLR"):
                if key in conns:
                    for b in conns[key]:
                        pn = bit2port.get(b, (None,))[0] if isinstance(b, int) else None
                        if pn:
                            info.async_resets.setdefault(pn, pbool(key + "_POLARITY"))
        elif ctype.startswith("$mem"):
            info.has_memory = True
            info.n_ff_bits += int(str(params.get("WIDTH", "0")), 2) * int(str(params.get("SIZE", "0")), 2) \
                if isinstance(params.get("WIDTH"), str) else 0
            for key in ("RD_CLK", "WR_CLK"):
                for b in conns.get(key, []):
                    pn = bit2port.get(b, (None,))[0] if isinstance(b, int) else None
                    if pn:
                        info.clocks.setdefault(pn, "pos")
    info.is_sequential = bool(info.clocks) or info.n_ff_bits > 0 or info.has_latch
    info.registers = sorted(regs.items(), key=lambda x: (-x[1], x[0]))

    # name-based fallback for resets that opt_dff did not turn into SRST (e.g. reset muxed with enable)
    if info.is_sequential:
        for p in info.inputs():
            if p in info.clocks or p in info.async_resets or p in info.sync_resets:
                continue
            if info.ports[p][1] == 1 and _RST_NAME.search(p):
                info.sync_resets[p] = reset_polarity(p, source_text)
        if not info.clocks:
            for p in info.inputs():
                if info.ports[p][1] == 1 and _CLK_NAME.search(p):
                    info.clocks[p] = "pos"
                    info.notes.append(f"clock {p} guessed from name")
    if source_text:
        mods = find_modules(source_text)
        info.submodules = [m for m in mods if m != top]
        info.has_x = has_x_assign(source_text)
        info.n_lines = count_lines(source_text)
    return info, ""


# --- the same rules on result.json dictionaries (export / selection / report tools) ------------
def json_gain_ok(d):
    """gain_ok() for a result.json dict (legacy demo-metric snapshots: area down, ltp not up)."""
    b, o = d["baseline"], d["optimized"]
    if d.get("metric", "demo") != "full":
        return o["area"] < b["area"] and o["ltp"] <= b["ltp"]
    if not o["delay"] <= b["delay"] + 1e-6:
        return False
    return o["area"] < b["area"] - 1e-9 or (o["area"] <= b["area"] + 1e-9 and o["delay"] < b["delay"] * 0.995)


def json_score(d):
    """metric_score() for a result.json dict (lower is better)."""
    b, o = d["baseline"], d["optimized"]
    if d.get("metric", "demo") != "full":
        return .5 * o["area"] / max(b["area"], 1e-9) + .3 * o["ltp"] / max(b["ltp"], 1)
    return .5 * o["area"] / max(b["area"], 1e-9) + .3 * o["delay"] / max(b["delay"], 1e-9)
