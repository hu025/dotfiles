#!/usr/bin/env python3
"""Self-test for delegation_cost_audit.py.

Positive AND negative paths must both pass. A detector that cannot report an
ABSENCE is worse than no detector.

Cases:
  T1  state.db path: reports children, cache_read share, skills-index chars.
  T2  runtime path: skills index present when the child holds the skills toolset.
  T3  runtime path: skills index ABSENT when the child does not hold it (negative).
  T4  the saving from dropping skills is strictly positive and equals the index size.
  T5  a synthetic DB with ZERO subagent sessions reports n_children=0 (no crash).
  T6  a synthetic DB with a subagent session reports its numbers (positive).
  T7  observed skills-index chars in state.db are within the measured range.
"""
import json
import os
import sqlite3
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
AUDIT = os.path.join(HERE, 'delegation_cost_audit.py')
sys.path.insert(0, HERE)

import delegation_cost_audit as A  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, detail=''):
    (PASS if cond else FAIL).append(name)
    print(f'  {"PASS" if cond else "FAIL"}  {name}' + (f'  -- {detail}' if detail else ''))


def synthetic_db(path, with_children):
    con = sqlite3.connect(path)
    con.execute("""CREATE TABLE sessions (id TEXT, source TEXT, api_call_count INT,
                      input_tokens INT, output_tokens INT, cache_read_tokens INT,
                      cache_write_tokens INT, message_count INT, tool_call_count INT,
                      started_at REAL, system_prompt_hash TEXT)""")
    con.execute("""CREATE TABLE messages (session_id TEXT, role TEXT, tool_name TEXT)""")
    con.execute("""CREATE TABLE system_prompts (hash TEXT, prompt TEXT)""")
    con.execute("""INSERT INTO system_prompts VALUES ('h1', ?)""",
                ('## Skills (mandatory)\n' + 'x' * 4000 + '\n# End\n',))
    if with_children:
        con.execute("""INSERT INTO sessions VALUES ('c1','subagent',10,1000,500,90000,0,20,12,1.0,'h1')""")
        # MULTIPLE DISTINCT tools on purpose. A single tool would hide the
        # missing-GROUP-BY bug (SQLite would return that one name with the
        # total count and the assertion would still pass).
        con.execute("""INSERT INTO messages VALUES ('c1','assistant','read_file')""")
        con.execute("""INSERT INTO messages VALUES ('c1','assistant','skill_view')""")
        con.execute("""INSERT INTO messages VALUES ('c1','assistant','read_file')""")
        con.execute("""INSERT INTO messages VALUES ('c1','assistant','terminal')""")
    con.commit()
    con.close()


print('=== T5/T6: synthetic DBs (negative + positive) ===')
with tempfile.TemporaryDirectory() as td:
    empty = os.path.join(td, 'empty.db')
    synthetic_db(empty, with_children=False)
    rep = A.db_report(empty)
    check('T5 empty DB -> n_children == 0 (no crash)', rep.get('n_children') == 0, repr(rep)[:120])
    check('T5 empty DB -> note present', 'note' in rep)

    full = os.path.join(td, 'full.db')
    synthetic_db(full, with_children=True)
    rep2 = A.db_report(full)
    check('T6 synthetic DB -> n_children == 1', rep2.get('n_children') == 1, repr(rep2)[:160])
    check('T6 synthetic DB -> cache_read share computed',
          0 < rep2.get('cache_read_share', 0) < 1, str(rep2.get('cache_read_share')))
    check('T6 synthetic DB -> skills index chars observed',
          rep2['skills_index_chars_observed']['max'] > 0)
    check('T6 synthetic DB -> skill tool call counted',
          rep2['skill_tool_calls'].get('skill_view') == 1, str(rep2.get('skill_tool_calls')))
    # REGRESSION (2026-12-27): the per-tool attribution used
    # "SELECT tool_name, COUNT(*) ... " with NO GROUP BY. SQLite then returns
    # ONE arbitrary tool_name with the session's TOTAL row count, which
    # silently fabricated every per-tool number (real machine: read_file 218
    # instead of 98, terminal 78 instead of 210). This assertion fails if the
    # GROUP BY is removed again.
    check('T6 REGRESSION: per-tool counts are per-tool, not session totals',
          rep2['tools_called'] == {'read_file': 2, 'skill_view': 1, 'terminal': 1},
          str(rep2.get('tools_called')))
    check('T6 REGRESSION: distinct tools counted separately, total preserved',
          sum(rep2['tools_called'].values()) == 4 and len(rep2['tools_called']) == 3,
          str(rep2.get('tools_called')))

print()
print('=== T1/T2/T3/T4: real machine ===')
rt = A.load_runtime()
check('runtime importable', rt is not None)
if rt:
    PARENT = ['terminal', 'file', 'web', 'skills', 'search', 'browser', 'memory',
              'cronjob', 'code_execution', 'todo', 'vision', 'image_gen',
              'session_search', 'x_search', 'tts', 'catalog']
    NO_SKILLS = [t for t in PARENT if t != 'skills']
    with_sk = A.measure_resident(rt, PARENT)
    without = A.measure_resident(rt, NO_SKILLS)
    minimal = A.measure_resident(rt, ['terminal', 'file', 'web'])

    check('T2 child holding skills -> skills index present',
          with_sk['has_skills_toolset'] and with_sk['skills_index_tokens_approx'] > 1000,
          f"{with_sk['skills_index_tokens_approx']} tok")
    check('T3 NEGATIVE: child without skills -> index ABSENT',
          (not without['has_skills_toolset']) and without['skills_index_tokens_approx'] == 0,
          f"idx={without['skills_index_tokens_approx']}")
    saving = with_sk['resident_tokens_approx'] - without['resident_tokens_approx']
    check('T4 saving > 0 and equals index delta + tool-schema delta',
          saving > 0 and abs(saving - (with_sk['skills_index_tokens_approx']
                                       - without['skills_index_tokens_approx']
                                       + with_sk['tool_schema_tokens_approx']
                                       - without['tool_schema_tokens_approx'])) < 200,
          f'saving={saving} = idx_delta+schema_delta')
    check('T3b minimal child -> index absent',
          minimal['skills_index_tokens_approx'] == 0)
    check('resident cost ordering: minimal < without < with',
          minimal['resident_tokens_approx'] < without['resident_tokens_approx'] < with_sk['resident_tokens_approx'],
          f"{minimal['resident_tokens_approx']} < {without['resident_tokens_approx']} < {with_sk['resident_tokens_approx']}")

    db = os.path.expanduser('~/.hermes/state.db')
    rep = A.db_report(db)
    check('T1 real DB -> children found', rep.get('n_children', 0) > 0, str(rep.get('n_children')))
    check('T1 real DB -> cache_read share > 0.5 (the resident context dominates)',
          rep.get('cache_read_share', 0) > 0.5, str(rep.get('cache_read_share')))
    check('T7 observed skills-index chars within measured range',
          rep['skills_index_chars_observed']['max'] > 100000,
          str(rep['skills_index_chars_observed']))

print()
print(f'=== {len(PASS)} passed, {len(FAIL)} failed ===')
if FAIL:
    print('FAILED:', FAIL)
    sys.exit(1)
print('all assertions passed')
