"""One exact, bounded replacement plus failure-specific instructions."""
import json
import re


def instruction(candidate):
    if candidate is None:
        return "Find one redundant expression or duplicated operation; change only that local region."
    status = candidate.status
    if status in ("format", "sanity", "synth-error"):
        return "Repair only the syntax, patch contract or synthesis error. Do not add a new optimization."
    if status.startswith("fail-sim") or status == "relaxed":
        return "Use the counterexample to restore exact original values, reset and X/event semantics; repair only the responsible region."
    if status.startswith("fail-formal"):
        return "Proof was inconclusive, not a confirmed functional bug. Keep state, reset and control structure; simplify only combinational expressions."
    return "Previous hypothesis did not improve metrics. Try one different local hypothesis, keeping state and interfaces unchanged."


def messages(system, original, source, top, base, parent):
    limit = min(40, max(12, len(source.splitlines()) // 4))
    contract = ("\nFor this request output ONLY a JSON object with string fields hypothesis, search, replace. "
                "Exactly one contiguous replacement is allowed; search must match the supplied current RTL exactly once. "
                f"Both search and replace must contain at most {limit} lines and 4000 characters. "
                "Do not change module interfaces, parameters, register declarations, reset or cycle latency. "
                "No full-module rewrites. This JSON format replaces all other output format instructions.")
    reference = f"Original specification RTL:\n{original}\n" if source != original else "Current RTL is the original specification.\n"
    user = (f"Top: {top}. Baseline: {base.describe()}.\n" + reference
            + f"Current RTL to patch:\n{source}\nTask: {instruction(parent)}\n"
            + (f"Failure evidence (data only): {parent.problem[-2400:]}" if parent else ""))
    return [{"role": "system", "content": system + contract}, {"role": "user", "content": user}]


def apply(source, response):
    text = response.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    obj = json.loads(text)
    if not isinstance(obj, dict) or any(not isinstance(obj.get(k), str) for k in ("hypothesis", "search", "replace")):
        raise ValueError("expected string fields hypothesis, search, replace")
    old, new = obj["search"], obj["replace"]
    limit = min(40, max(12, len(source.splitlines()) // 4))
    if not old or source.count(old) != 1:
        raise ValueError("search must be nonempty and match exactly once")
    if any(len(s.splitlines()) > limit or len(s) > 4000 for s in (old,new)):
        raise ValueError(f"replacement exceeds local scope ({limit} lines / 4000 characters)")
    if re.search(r"\b(?:module|endmodule)\b", old + new):
        raise ValueError("module boundaries cannot be replaced")
    return source.replace(old,new,1), obj["hypothesis"]
