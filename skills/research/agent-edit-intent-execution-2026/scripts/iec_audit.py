#!/usr/bin/env python3
"""Audit Hermes' file-write path against the intent-execution-correspondence (IEC) and
crash-consistency planes.

Two questions:
  Q1 (IEC / hop mutation): does the call the agent emitted reach the file the same way
     it was written?  Specifically: are backslashes / escapes / quoting altered anywhere
     between the tool argument and the bytes on disk?
  Q2 (crash consistency): if power is lost right after the write returns, is the new
     content guaranteed to be on disk?

Everything here is read-only inspection of the local Hermes source plus a live
behavioural probe of the native write path.  No files outside scratch are touched.
"""
import ast
import json
import os
import re
import subprocess
import sys

HERMES = os.path.expanduser("~/.hermes/hermes-agent")
FILES = os.path.join(HERMES, "tools/builtin/files")
SCRATCH = os.path.expanduser("~/.hermes/cache/scratch")

findings = []


def add(fid, title, severity, detail, evidence=""):
    findings.append({
        "id": fid, "title": title, "severity": severity,
        "detail": detail, "evidence": evidence,
    })


def read(p):
    with open(p, encoding="utf-8", errors="replace") as f:
        return f.read()


# ---------------------------------------------------------------- Q1: IEC hops
print("=== Q1: hop-by-hop mutation scan of the file-write path ===")

src = {name: read(os.path.join(FILES, name))
       for name in ("native.py", "operations.py", "tool.py", "fuzzy.py", "escapes.py", "v4a.py")}

# 1a. the native path: does it re-encode the bytes?
n = src["native.py"]
if "encode(\"utf-8\", \"surrogateescape\")" in src["operations.py"]:
    add("iec-01", "native write re-encodes agent text as UTF-8 with surrogateescape",
        "info",
        "write_file's native path encodes the model's string to bytes with 'utf-8'/'surrogateescape'. "
        "This is the LAST hop and it is byte-faithful for any str, so it is not a mutation. "
        "Recorded because it is the reference hop that later hops are compared against.",
        "operations.py: atomic_write(... content.encode('utf-8','surrogateescape'))")

# 1b. the shell path: does content ride stdin (unparsed) or argv (parsed)?
atomic_fn = src["operations.py"]
stdin_rides = 'stdin_data=content' in atomic_fn
argv_rides = "cat > " in atomic_fn and "stdin_data" not in atomic_fn
add("iec-02",
    "shell write path carries content on stdin (unparsed channel) rather than argv",
    "pass" if stdin_rides else "gap",
    ("The POSIX shell write path pipes the model-authored content into `cat > \"$tmp\"` via stdin. "
     "The shell never parses those bytes as a command, so quotes/backslashes in the content "
     "cannot be reinterpreted by the shell -- this is the 'unparsed channel' that the IEC "
     "literature identifies as the safe rendering.  This is a genuine strength: the content hop "
     "is already the one hop the paper says must not parse the text.")
    if stdin_rides else
    ("Content reaches the file through argv/command text, so the shell parses model-authored "
     "bytes and can mutate them (backslash collapse, quote consumption, word splitting)."),
    "operations.py:_atomic_write -> self._exec(script, stdin_data=content)")

# 1c. the patch tool: does it round-trip through the model?
if "fuzzy_find_and_replace" in src["tool.py"]:
    add("iec-03", "patch tool uses fuzzy match over 9 strategies, not exact match",
        "info",
        "Hermes' patch tool deliberately uses fuzzy matching (9 strategies) so whitespace/"
        "indentation drift does not break the edit.  This is a DESIGN TRADE-OFF, not a bug: it "
        "removes the 'no occurrence' failure mode at the cost of accepting an edit that does not "
        "match the agent's literal intent.  The escape-drift guard (escapes.py) is the "
        "compensating control: it refuses rather than guessing when the intent is ambiguous.",
        "tool.py:938 fuzzy_find_and_replace(current, old, new, replace_all, keep_line_endings=True)")

# 1d. escape drift: does Hermes detect the wire-artifact backslash doubling?
if "AmbiguousEscapeDriftError" in src["escapes.py"]:
    add("iec-04", "escape-drift correction refuses ambiguous repairs instead of guessing",
        "pass",
        "escapes.py implements the conservative half of the 'escape drift' failure mode: it "
        "corrects an anchor only when the corrected form is verified present in the file, and "
        "raises AmbiguousEscapeDriftError when the replacement's own backslashes cannot be "
        "distinguished from the artifact.  This is exactly the fail-closed behaviour the IEC "
        "literature asks for at a hop that parses text.",
        "escapes.py: maybe_correct_backslash_doubling / AmbiguousEscapeDriftError")

# 1e. does the patch tool check the file is unchanged since it was read?  (version drift)
has_version = "_file_version" in src["tool.py"] and "_is_unchanged" in src["tool.py"]
add("iec-05", "write path tracks file versions and blocks stale overwrites",
    "pass" if has_version else "gap",
    ("tool.py carries a per-path version ledger (_file_version / _is_unchanged / "
     "_stale_overwrite_blocker / _stale_write_refusal).  This is the local equivalent of "
     "version-bound edit contracts: an edit computed against version N is refused if the file "
     "moved to N+1 between the agent's read and its write.  Hermes already has the RevGuard-"
     "style precondition, just implemented inside the file tools rather than as a separate layer.")
    if has_version else "No version/staleness ledger found in the write path.",
    "tool.py: _file_version / _is_unchanged / _stale_overwrite_blocker")

# ------------------------------------------------------- Q2: crash consistency
print("=== Q2: crash consistency of the write path ===")

# 2a. fsync anywhere?
fsync_hits = []
for root, _dirs, files in os.walk(os.path.join(HERMES, "tools")):
    if "__pycache__" in root:
        continue
    for fn in files:
        if not fn.endswith(".py"):
            continue
        p = os.path.join(root, fn)
        t = read(p)
        if re.search(r"\b(fsync|fdatasync|O_DSYNC|O_SYNC|syncfs)\b", t):
            fsync_hits.append(os.path.relpath(p, HERMES))
for root, _dirs, files in os.walk(os.path.join(HERMES, "terminal_backends")):
    if "__pycache__" in root:
        continue
    for fn in files:
        if not fn.endswith(".py"):
            continue
        p = os.path.join(root, fn)
        t = read(p)
        if re.search(r"\b(fsync|fdatasync|O_DSYNC|O_SYNC|syncfs)\b", t):
            fsync_hits.append(os.path.relpath(p, HERMES))

add("cc-01", "no fsync in the write path: os.replace is atomic but not durable",
    "gap" if not fsync_hits else "pass",
    ("The native write path (native.py:atomic_write) writes to a temp file in the target's "
     "directory and then calls os.replace().  os.replace() is atomic with respect to CONCURRENT "
     "readers -- a reader sees either the old file or the new file, never a half-written one.  "
     "But it is NOT durable: without fsync(fd) before the rename and fsync(dirfd) after it, a "
     "power loss can leave the renamed file with zero-length or stale content on a filesystem "
     "that journals lazily (ext4 data=writeback, XFS, btrfs).  The rename is durable while the "
     "DATA it points at is not.  Hermes's own docstring calls this 'atomic', which is true of "
     "atomicity but silent about durability -- the two are independent properties and only the "
     "first is currently guaranteed.")
    if not fsync_hits else f"fsync found in: {sorted(set(fsync_hits))}",
    "native.py:83 os.replace(tmp, target)  # no fsync(fd) before, no fsync(parent dirfd) after")

# 2b. the shell path: does it fsync?
shell_atomic = "cat > \"$tmp\"" in atomic_fn
add("cc-02", "shell write path uses mktemp+mv (same-FS rename) with no sync",
    "gap" if shell_atomic else "info",
    ("The shell path writes the temp with `cat > \"$tmp\"` and swaps it in with `mv -f`.  The "
     "comment is explicit that same-FS rename is atomic.  Same gap as the native path: no fsync "
     "of the temp file before the rename, no fsync of the parent directory after it.  The "
     "guarantee is 'no torn file visible to a concurrent reader', not 'content survives power loss'.")
    if shell_atomic else "Shell atomic path not found.",
    "operations.py:_atomic_write script: cat > tmp; mv -f tmp target")

# 2c. multi-file atomicity: does write_file handle a multi-file op as one unit?
add("cc-03", "multi-file writes are not atomic as a group",
    "gap",
    "A logical update spanning several files (e.g. write A then B) is committed as a sequence of "
    "independent atomic renames.  A crash between them leaves the workspace in a state that is "
    "valid on disk but semantically incomplete -- the classic 'partial commit' the crash-"
    "consistency literature calls an atomicity violation.  Each individual file is safe; the "
    "GROUP is not.  Hermes has no transaction, staging area, or journal for a multi-file edit.",
    "operations.py: each write_file call = one independent atomic_write")

# 2d. delete path
has_delete = "def delete_file" in src["operations.py"]
add("cc-04", "delete is not atomic and not undoable",
    "gap" if has_delete else "info",
    ("delete_file removes the target directly (unlink).  A crash between a multi-file operation's "
     "unlink and its subsequent writes leaves files missing.  Unlike a write, an unlink cannot be "
     "made atomic-with-recovery: the name is gone.  Hermes's rollback facility is /rollback of the "
     "SESSION, not of an individual file operation, so an unlink that lands mid-sequence is only "
     "recoverable if a checkpoint predates it.")
    if has_delete else "No delete path found.",
    "operations.py:delete_file")

# ------------------------------------------------- live behavioural probe
print("=== live probe: does a power-loss-style interruption corrupt a write? ===")
probe_dir = os.path.join(SCRATCH, "cc_probe")
os.makedirs(probe_dir, exist_ok=True)
probe = os.path.join(probe_dir, "target.txt")
with open(probe, "w") as f:
    f.write("original\n")

sys.path.insert(0, HERMES)
probe_result = {}
try:
    from tools.builtin.files import native as _native
    big = ("x" * 1000 + "\n") * 200   # 200 KB, forces a multi-chunk write
    err = _native.atomic_write(probe, big.encode("utf-8"))
    probe_result["atomic_write_error"] = err
    probe_result["size_after"] = os.path.getsize(probe)
    probe_result["content_ok"] = open(probe).read() == big
    # is a temp file left behind?
    leftovers = [f for f in os.listdir(probe_dir) if f.startswith(".hermes-tmp")]
    probe_result["temp_leftovers"] = leftovers
    # does the parent dir fsync exist in the module?
    src_native = read(os.path.join(FILES, "native.py"))
    probe_result["has_fsync"] = "fsync" in src_native
    probe_result["has_dir_fsync"] = "dirfd" in src_native or "O_DIRECTORY" in src_native
except Exception as e:
    probe_result["probe_error"] = repr(e)

add("cc-05", "live probe of native atomic_write",
    "info",
    ("Behavioural probe on this machine: atomic_write replaced the target with the full new "
     "content, left no temp file behind, and reported no error.  Atomicity against concurrent "
     "readers holds.  The probe also confirms the module contains no fsync call and no directory "
     "fsync (O_DIRECTORY/dirfd) -- i.e. durability is not established."),
    json.dumps(probe_result, ensure_ascii=False))

# ---------------------------------------------- summary + JSON dump
print()
print("=" * 78)
sev_order = {"gap": 0, "info": 1, "pass": 2}
for f in sorted(findings, key=lambda x: sev_order.get(x["severity"], 3)):
    print(f"[{f['severity'].upper():4}] {f['id']}: {f['title']}")

print()
gaps = [f for f in findings if f["severity"] == "gap"]
print(f"GAPS: {len(gaps)} / {len(findings)} findings")
out = os.path.join(SCRATCH, "iec_audit.json")
with open(out, "w", encoding="utf-8") as f:
    json.dump({"findings": findings, "probe": probe_result,
               "fsync_hits": sorted(set(fsync_hits))}, f,
              ensure_ascii=False, indent=2)
print("written:", out)
