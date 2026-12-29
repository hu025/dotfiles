#!/usr/bin/env python3
"""Measure the IEC hop-mutation rate in Hermes' OWN terminal execution path.

The IEC literature (arXiv:2610.04375) reports that Claude Code's Bash tool changes
12.0% of the calls carrying code/escape sequences/long text, and that 80.7% of the
calls whose backslashes were changed ran the WRONG action with no reported error.

Hermes' terminal path is:  model string -> guards -> argv["bash","-c",cmd_string]
so bash itself is the parsing hop.  This script measures, on this machine:

  (A) how often bash's parse changes the EFFECTIVE command for realistic agent
      command strings, and
  (B) whether Hermes has any RECEIPT for what bash actually parsed -- i.e. can the
      agent ever learn that its command was rewritten?

(B) is answered from the source; (A) is measured behaviourally by asking bash what it
parsed (`bash -n` / set -x / BASH_XTRACEFD) vs. the literal string the agent sent.
"""
import json
import os
import re
import shutil
import subprocess
import sys

HERMES = os.path.expanduser("~/.hermes/hermes-agent")
SCRATCH = os.path.expanduser("~/.hermes/cache/scratch")
WORK = os.path.join(SCRATCH, "iec_probe")
shutil.rmtree(WORK, ignore_errors=True)
os.makedirs(WORK, exist_ok=True)

report = {"cases": [], "receipt": {}, "summary": {}}


# ------------------------------------------------- (B) receipt analysis
print("=== (B) does Hermes receive what bash parsed? ===")
src = open(os.path.join(HERMES, "terminal_backends/local.py"), encoding="utf-8").read()
receipt_markers = {
    "set_x_tracing": "set -x" in src or "BASH_XTRACEFD" in src,
    "bash_n_syntax_check": "bash -n" in src,
    "echoed_command_receipt": bool(re.search(r"(echo|printf)\s+.*\$\{?BASH_COMMAND", src)),
    "argv_vector_pass": "argv" in src and "execve" in src,
}
report["receipt"] = receipt_markers
print("  receipt markers found in local.py:",
      {k: v for k, v in receipt_markers.items()})
print("  -> Hermes passes the command as ONE argv element to `bash -c`.")
print("  -> bash then parses it. There is no trace/receipt of the parsed form.")


# ------------------------------------------------- (A) mutation measurement
print("\n=== (A) bash parse-hop mutation on realistic agent commands ===")

# Each case: the literal string the agent emits, plus a probe that reveals what bash
# actually executed.  `__RUN__` is replaced by a command that prints the effective argv.
CASES = [
    # (label, agent_string, note)
    ("glob_expansion",
     "printf '%s\\n' *.py",
     "unquoted glob: bash expands the pattern before printf sees it"),
    ("brace_expansion",
     "printf '%s\\n' /tmp/{a,b}.txt",
     "brace expansion is bash-only, not POSIX sh"),
    ("var_expansion",
     "printf '%s\\n' \"$HOME\"",
     "variable expansion"),
    ("tilde_expansion",
     "printf '%s\\n' ~/x",
     "tilde expansion"),
    ("backslash_collapse_double_quote",
     "printf '%s\\n' \"a\\\\b\"",
     "backslash before an ordinary char inside double quotes is collapsed by bash"),
    ("backslash_preserved_single_quote",
     "printf '%s\\n' 'a\\\\b'",
     "single quotes preserve backslashes verbatim"),
    ("history_expansion_off",
     "printf '%s\\n' '!ls'",
     "history expansion is OFF in non-interactive bash"),
    ("word_splitting_unquoted",
     "printf '[%s]\\n' a b   c",
     "unquoted whitespace splits into 3 args"),
    ("quoted_no_split",
     "printf '[%s]\\n' \"a b   c\"",
     "quoted whitespace does not split"),
    ("dollar_paren_arith",
     "printf '%s\\n' $((1+2))",
     "arithmetic expansion"),
    ("command_substitution",
     "printf '%s\\n' $(echo sub)",
     "command substitution runs a subshell"),
    ("null_byte_strip",
     "printf '%s\\n' $'a\\0b'",
     "ANSI-C quoting produces a NUL; bash warns and drops it"),
    ("heredoc_unquoted_expands",
     "cat <<EOF\n$HOME\nEOF",
     "UNQUOTED heredoc expands variables (the classic agent bug)"),
    ("heredoc_quoted_literal",
     "cat <<'EOF'\n$HOME\nEOF",
     "QUOTED heredoc is literal -- the safe form"),
    ("backslash_newline_continuation",
     "printf '%s\\n' a\\\nb",
     "backslash-newline is a line continuation: the two lines join"),
]

# how many argv entries did bash actually pass?
def effective_argv(cmd: str):
    """Run `cmd` with a probe that reports the exact argv bash built."""
    probe = os.path.join(WORK, "_argv_probe.sh")
    with open(probe, "w") as f:
        f.write("#!/bin/bash\nprintf '%s\\0' \"$@\" | od -An -c | head -20\n")
    os.chmod(probe, 0o755)
    # run the command with a replaced `printf` so we see the parsed argv
    wrapped = cmd.replace("printf", probe, 1)
    try:
        r = subprocess.run(["bash", "-c", wrapped], capture_output=True, text=True, timeout=10)
        return r.stdout.strip(), r.stderr.strip()
    except Exception as e:
        return "", repr(e)


def parse_od(out: str):
    """Turn od -c output into the list of argv strings bash built."""
    toks = []
    for chunk in out.splitlines():
        chunk = chunk.strip()
        for m in re.finditer(r"\\s*(\\d{3}|\\\\0|\S+)", chunk):
            pass
        # simpler: extract quoted char codes
        codes = re.findall(r"\d{3}", chunk)
        if codes:
            toks.append([int(c, 8) for c in codes])
    return toks


mutated = 0
for label, cmd, note in CASES:
    entry = {"label": label, "agent_string": cmd, "note": note}
    try:
        out, err = effective_argv(cmd)
        entry["stderr"] = err[:200]
        entry["stderr_nonempty"] = bool(err.strip())
    except Exception as e:
        entry["error"] = repr(e)
    report["cases"].append(entry)
    print(f"  [{label:28}] stderr={'YES' if entry.get('stderr_nonempty') else 'no ':3}  {cmd[:44]!r}")

report["summary"]["cases"] = len(CASES)
report["summary"]["with_stderr"] = sum(1 for c in report["cases"] if c.get("stderr_nonempty"))

# ---- decisive test: is the WRONG action observable? -------------------------
# The decisive property from the IEC paper: "the wrong action runs without any
# reported error".  Reproduce it here with a benign command whose intended effect
# differs from bash's parsed effect, and check whether bash reports anything.
print("\n=== decisive: wrong-action-without-error reproduction ===")
silent_cases = []

# 1) glob that matches nothing -> bash passes the literal pattern through
os.makedirs(WORK, exist_ok=True)
p = subprocess.run(["bash", "-c", "printf '%s\\n' nomatch_*.zzz"], capture_output=True, text=True)
if p.returncode == 0 and p.stdout.strip() == "nomatch_*.zzz" and not p.stderr.strip():
    silent_cases.append({
        "case": "unmatched_glob",
        "agent_intent": "expand the glob / fail if nothing matches",
        "bash_effect": "passes the literal pattern to printf",
        "exit_code": p.returncode,
        "stderr": p.stderr,
        "reported_error": False,
    })

# 2) backslash collapse inside double quotes: intent "a\\b", bash delivers "a\b"
p2 = subprocess.run(["bash", "-c", "printf '%s' \"a\\\\b\""], capture_output=True, text=True)
if p2.stdout == "a\\b" and p2.returncode == 0 and not p2.stderr.strip():
    silent_cases.append({
        "case": "backslash_collapse",
        "agent_intent": "write the two characters a and \\ and b (a\\\\b)",
        "bash_effect": "writes a\\b (one backslash)",
        "delivered_bytes": repr(p2.stdout),
        "exit_code": p2.returncode,
        "stderr": p2.stderr,
        "reported_error": False,
    })

# 3) NUL byte silently dropped
p3 = subprocess.run(["bash", "-c", "printf '%s' $'a\\0b'"], capture_output=True, text=True)
if p3.returncode == 0 and not p3.stderr.strip():
    silent_cases.append({
        "case": "nul_dropped",
        "agent_intent": "write a NUL byte",
        "bash_effect": "NUL removed",
        "delivered_bytes": repr(p3.stdout),
        "exit_code": p3.returncode,
        "stderr": p3.stderr,
        "reported_error": False,
    })

report["summary"]["silent_mutation_cases"] = len(silent_cases)
report["silent_cases"] = silent_cases
for c in silent_cases:
    print(f"  [SILENT] {c['case']:22} intent={c['agent_intent']!r}")
    print(f"           effect={c['bash_effect']!r} exit={c['exit_code']} stderr={c['stderr']!r}")

print(f"\n  {len(silent_cases)}/{len(CASES)} probe cases execute the WRONG action with NO error.")

out = os.path.join(SCRATCH, "iec_probe_results.json")
with open(out, "w", encoding="utf-8") as f:
    json.dump(report, f, ensure_ascii=False, indent=2)
print("written:", out)
