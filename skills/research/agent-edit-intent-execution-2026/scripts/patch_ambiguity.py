#!/usr/bin/env python3
"""Does Hermes' patch path silently apply an edit at the WRONG occurrence?

This is the local instance of the 'multiple occurrence' failure mode identified in
CODESTRUCT (arXiv:2604.05407) and the 'format misuse' failure mode of
arXiv:2607.21674 ("an agent correctly diagnosed a one-line fix but overwrote the
entire 271-line file").

Hermes' patch tool uses fuzzy matching with 9 strategies.  The decisive questions are:
  Q1 when old_string occurs N>1 times, does Hermes apply to ALL, to the FIRST, or refuse?
  Q2 when it refuses/ambiguates, is the message specific enough for the agent to act on?
  Q3 is the "already applied" check strong enough to avoid a false 'success'?

Each question is answered by calling the REAL production function
(tools.builtin.files.fuzzy.fuzzy_find_and_replace / operations.patch) on this machine.
"""
import json
import os
import sys

HERMES = os.path.expanduser("~/.hermes/hermes-agent")
sys.path.insert(0, HERMES)

from tools.builtin.files.fuzzy import fuzzy_find_and_replace, is_already_applied  # noqa: E402

out = {"cases": [], "summary": {}}

# A realistic source file with TWO occurrences of the same 4-line block.
SOURCE = '''import os

def load_config(path):
    config = {}
    with open(path) as f:
        for line in f:
            if "=" in line:
                key, value = line.split("=", 1)
                config[key.strip()] = value.strip()
    return config

def save_config(path, config):
    with open(path, "w") as f:
        for key, value in config.items():
            f.write(f"{key}={value}\\n")
    return config

def other():
    return 1
'''

OLD = '''    with open(path) as f:
        for line in f:
            if "=" in line:
                key, value = line.split("=", 1)
                config[key.strip()] = value.strip()'''

print("=== Q1: ambiguous old_string (1 occurrence here) ===")
res = fuzzy_find_and_replace(SOURCE, OLD, OLD.replace('config[key.strip()] = value.strip()',
                                                      'config[key.strip()] = value.strip().lower()'),
                              False, keep_line_endings=True)
new, count, strategy, err = res
print(f"  match_count={count} strategy={strategy!r} err={err!r}")
out["cases"].append({"q": "Q1_single", "match_count": count, "strategy": strategy, "error": err})

# Now a genuinely AMBIGUOUS anchor: 'return config' appears twice.
AMB = "return config"
count_amb = SOURCE.count(AMB)
res2 = fuzzy_find_and_replace(SOURCE, AMB, "return dict(config)", False, keep_line_endings=True)
new2, count2, strategy2, err2 = res2
print(f"\n=== Q2: ambiguous anchor {AMB!r} occurs {count_amb}x ===")
print(f"  match_count={count2} strategy={strategy2!r} err={err2!r}")
print(f"  replacements applied: {new2.count('return dict(config)')}")
out["cases"].append({
    "q": "Q2_ambiguous", "occurrences_in_source": count_amb,
    "match_count": count2, "strategy": strategy2, "error": err2,
    "replacements_applied": new2.count("return dict(config)"),
})

# ---- the decisive one: does a WRONG-occurrence application happen silently? ----
print("\n=== Q3: silent wrong-occurrence application? ===")
# anchor that matches inside load_config and save_config alike
SHARED = 'for line in f:' if 'for line in f:' in SOURCE else 'f.write('
# use the truly shared fragment
SHARED = "f.write("
occ = SOURCE.count(SHARED)
r3 = fuzzy_find_and_replace(SOURCE, SHARED, "f.writelines(", False, keep_line_endings=True)
n3, c3, s3, e3 = r3
silent = (c3 == 1 and occ > 1)
print(f"  anchor {SHARED!r} occurs {occ}x; fuzzy matched {c3} occurrence(s); error={e3!r}")
print(f"  -> {'SILENT wrong-occurrence application' if silent else 'no silent wrong-occurrence pick'}")
out["cases"].append({
    "q": "Q3_wrong_occurrence", "occurrences": occ, "match_count": c3,
    "strategy": s3, "error": e3, "silent_wrong_occurrence": bool(silent),
})

# ---- Q4: replace_all semantics ----
r4 = fuzzy_find_and_replace(SOURCE, "config", "cfg", False, keep_line_endings=True)
n4, c4, s4, e4 = r4
n4a = fuzzy_find_and_replace(SOURCE, "config", "cfg", True, keep_line_endings=True)
n4b, c4b, s4b, e4b = n4a
print(f"\n=== Q4: replace_all=False matched {c4} (err={e4!r}); replace_all=True matched {c4b} ===")
out["cases"].append({"q": "Q4_replace_all", "no_replace_all_count": c4,
                     "replace_all_count": c4b, "error_no": e4, "error_all": e4b})

# ---- Q5: the "already applied" success-shape ----
CONTENT = "line one\nline two\n"
print(f"\n=== Q5: is_already_applied ===")
print(f"  old==new                 -> {is_already_applied(CONTENT, 'line one', 'line one')}")
print(f"  new present, old absent  -> {is_already_applied('line two\n', 'line one', 'line two\\n')}")
print(f"  new too short (<8)       -> {is_already_applied('abcd', 'line one', 'abcd')}")
print(f"  both present             -> {is_already_applied(CONTENT, 'line one', 'line two')}")
out["cases"].append({
    "q": "Q5_already_applied",
    "identical": is_already_applied(CONTENT, "line one", "line one"),
    "new_present_old_absent": is_already_applied("line two\n", "line one", "line two\n"),
    "new_too_short": is_already_applied("abcd", "line one", "abcd"),
    "both_present": is_already_applied(CONTENT, "line one", "line two"),
})

out["summary"] = {
    "ambiguous_anchor_occurrences": count_amb,
    "ambiguous_match_count": count2,
    "ambiguous_error": err2,
    "silent_wrong_occurrence": bool(silent),
}
print("\nSUMMARY:", json.dumps(out["summary"], ensure_ascii=False))

p = os.path.join(os.path.expanduser("~/.hermes/cache/scratch"), "patch_ambiguity_results.json")
with open(p, "w", encoding="utf-8") as f:
    json.dump(out, f, ensure_ascii=False, indent=2)
print("written:", p)
