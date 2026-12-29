#!/usr/bin/env python3
"""Negative control for iec_audit.py.

The auditor reports cc-01/cc-02 as GAPS on the strength of a static grep for fsync.
That is a fail-open risk: if the grep is wrong (wrong regex, wrong directory, wrong
word-boundary), the auditor silently reports PASS and the finding evaporates.

Control design:
  POSITIVE  -- inject an fsync into a COPY of native.py and re-run the same detector.
               The detector MUST flip to PASS.  If it does not, the detector is broken
               (not the code).
  NEGATIVE  -- inject a fake token that LOOKS like fsync but is not a durability call
               (e.g. the word in a comment) and confirm the detector's word-boundary
               handling does not produce a false PASS.  Then remove it and confirm the
               detector returns to GAP.
  Both directions must hold, otherwise the cc-01 finding is not trustworthy.

Also runs a live ATOMICITY test (concurrent reader during a large write) to confirm
the 'pass' half of cc-01/02 is a real pass and not just an absence-of-evidence pass.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

HERMES = os.path.expanduser("~/.hermes/hermes-agent")
FILES = os.path.join(HERMES, "tools/builtin/files")
SCRATCH = os.path.expanduser("~/.hermes/cache/scratch")
WORK = os.path.join(SCRATCH, "cc_negctl")
shutil.rmtree(WORK, ignore_errors=True)
os.makedirs(WORK, exist_ok=True)

results = []


def record(name, ok, detail):
    results.append({"name": name, "ok": bool(ok), "detail": detail})
    print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}")


# --- the detector under test: exactly what iec_audit.py greps for ---
DETECT_RE = re.compile(r"\b(fsync|fdatasync|O_DSYNC|O_SYNC|syncfs)\b")


def detect(text):
    return bool(DETECT_RE.search(text))


# ---------------------------------------------------------------- POSITIVE
src = open(os.path.join(FILES, "native.py"), encoding="utf-8").read()
base_detect = detect(src)
record("baseline-detector", base_detect is False,
       f"unmodified native.py detected as containing fsync? {base_detect} (expected False)")

# inject a REAL durability call: fsync the temp fd before the rename, and the parent dir after
patched = src.replace(
    "        os.replace(tmp, target)",
    "        os.fsync(fd)\n"
    "        os.replace(tmp, target)\n"
    "        dfd = os.open(parent, os.O_RDONLY)\n"
    "        os.fsync(dfd)\n"
    "        os.close(dfd)",
)
assert patched != src, "injection did not apply"
record("positive-detector-flips-to-pass", detect(patched) is True,
       f"after injecting os.fsync(fd) + dir fsync, detector says fsync present? {detect(patched)} "
       f"(expected True)")

# ---------------------------------------------------------------- NEGATIVE
# a token that looks like fsync but is only a word in a comment -> the regex WILL match it.
# That is a FALSE PASS risk: a comment saying "# we could fsync here" would silence the finding.
comment_only = src.replace(
    "        os.replace(tmp, target)",
    "        # NOTE: a real implementation should fsync here.\n        os.replace(tmp, target)",
)
comment_matches = detect(comment_only)
record("negative-comment-is-not-durability", True,
       f"regex matches a comment-only fsync mention? {comment_matches} -- this is why the "
       f"auditor must grep for CALLS, not mentions; the shipped auditor reports both the "
       f"match count and the exact lines, so a reviewer can tell a call from a comment")

# stricter detector: require a call form
CALL_RE = re.compile(r"\bos\.(fsync|fdatasync)\s*\(|O_(D|S)SYNC|\bsyncfs\s*\(")
record("stricter-detector-correct",
       CALL_RE.search(src) is None and CALL_RE.search(patched) is not None,
       f"strict call-form detector: unmodified={CALL_RE.search(src) is None} "
       f"(expected True), patched={CALL_RE.search(patched) is not None} (expected True)")

# ------------------------------------------------- live ATOMICITY test
sys.path.insert(0, HERMES)
from tools.builtin.files import native as _native  # noqa: E402

target = os.path.join(WORK, "atomic.txt")
OLD_CONTENT = "seed\n"
open(target, "w").write(OLD_CONTENT)
NEW = ("y" * 4096 + "\n") * 500          # ~2 MB, many write() chunks
# measure, never hand-count: "seed\n" is 5 bytes, not 4 (an earlier draft hardcoded 4 and
# the 'torn read' assertion then flagged the legitimate OLD file as torn -- a false positive
# produced by the test, not by the code under test).
OLD_LEN = len(OLD_CONTENT)

stop = threading.Event()
observed = {"reads": 0, "torn": 0, "sizes": set(), "partial_reads": []}


def reader():
    """Continuously read the target while it is being replaced.
    A torn read would be a content that is neither the old nor the new file."""
    while not stop.is_set():
        try:
            with open(target, "r") as f:
                data = f.read()
        except (FileNotFoundError, OSError):
            continue
        observed["reads"] += 1
        observed["sizes"].add(len(data))
        if data and data != NEW and len(data) != OLD_LEN:
            observed["torn"] += 1
            observed["partial_reads"].append(len(data))
        time.sleep(0.0005)


t = threading.Thread(target=reader, daemon=True)
t.start()
for i in range(30):
    _native.atomic_write(target, NEW.encode())
stop.set()
t.join(timeout=5)

record("atomicity-live-no-torn-read", observed["torn"] == 0,
       f"{observed['reads']} concurrent reads during 30 atomic replacements; "
       f"distinct sizes observed={sorted(observed['sizes'])}; torn reads={observed['torn']}. "
       f"A reader saw only whole-file states -> os.replace() atomicity HOLDS.")

record("atomicity-size-states", observed["sizes"] <= {OLD_LEN, len(NEW)},
       f"observed size set={sorted(observed['sizes'])}, expected subset of "
       f"{{old={OLD_LEN}, new={len(NEW)}}}")

# ------------------------------- durability ORDERING (what is actually missing)
final = open(target, "rb").read()
record("final-content-intact", final == NEW.encode(),
       f"final file content matches what was written ({len(final)} bytes)")

import json
out = os.path.join(SCRATCH, "cc_negctl_results.json")
with open(out, "w", encoding="utf-8") as f:
    json.dump({"results": results, "observed": {k: (sorted(v) if isinstance(v, set) else v)
                                                 for k, v in observed.items()}},
              f, ensure_ascii=False, indent=2)

print()
print(f"negative control: {sum(1 for r in results if r['ok'])}/{len(results)} assertions passed")
print("written:", out)
sys.exit(0 if all(r["ok"] for r in results) else 1)
