#!/usr/bin/env python3
"""Verify the cron-session branch weakness in Hermes' summarizer prompt.

has_user_turn=False -> _SECTION_INSTRUCTIONS[False]['constraints'] says only
  "[Runtime, configuration, and technical constraints only. Do not invent user preferences.]"
has_user_turn=True  -> demands safety constraints be quoted VERBATIM.

Cron/agent jobs have no user-authored turns, so they take the weak branch.
"""
import os, re, sys

ROOT = os.path.expanduser("~/.hermes/hermes-agent")
src = open(os.path.join(ROOT, "agent", "context_compressor.py"), encoding="utf-8").read()

# extract _SECTION_INSTRUCTIONS
i = src.find("_SECTION_INSTRUCTIONS: dict[bool, dict[str, str]] = {")
j = src.find("\nclass ContextCompressor", i)
block = src[i:j]

print("=== _SECTION_INSTRUCTIONS['constraints'] ===")
for m in re.finditer(r'"constraints":\s*\((.*?)\n\s*\),', block, re.S):
    txt = m.group(1).strip()
    print("-" * 70)
    print(txt[:600])

print()
print("=== does the False branch demand verbatim safety preservation? ===")
false_part = block[block.find("False: {"):]
verbat = "VERBATIM" in false_part
safety = "safety" in false_part.lower()
print(f"  mentions VERBATIM : {verbat}")
print(f"  mentions safety   : {safety}")
true_part = block[:block.find("False: {")]
print(f"  True branch has VERBATIM : {'VERBATIM' in true_part}")
print(f"  True branch has safety   : {'safety' in true_part.lower()}")

print()
print("=== _transcript_has_real_user_turn: what counts as a real user turn? ===")
k = src.find("def _transcript_has_real_user_turn")
if k > 0:
    seg = src[k:k + 1400]
    print(seg[:1200])
