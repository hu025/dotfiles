#!/usr/bin/env python3
"""Delegation cost audit for Hermes — measure what a delegated child actually costs.

Measures the RESIDENT context a subagent carries (the "boot sequence") and the
marginal cost per extra turn, from real local data:

  1. skills-index size that every child re-reads every turn
  2. resident prompt composition: skills index + tool schemas + child prompt
  3. the effect of dropping the skills toolset (the one free lever)
  4. per-child token accounting from state.db (cache_read vs input vs output)
  5. the decision rule: when delegation is worth it on this machine

Usage:
  python3 delegation_cost_audit.py [--db ~/.hermes/state.db] [--json out.json]

Read-only. Needs Hermes' own venv for the prompt-assembly path; falls back to
state.db-only numbers if the runtime is not importable.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys

SKILL_GATE = ('skills_list', 'skill_view', 'skill_manage')
HERMES_HOME = os.path.expanduser('~/.hermes/hermes-agent')


def approx_tokens(s: str) -> int:
    """Language-agnostic token approximation: CJK ~1 token/char, latin ~4 chars/token."""
    if not s:
        return 0
    cjk = sum(1 for c in s if '\u4e00' <= c <= '\u9fff')
    return int(cjk + (len(s) - cjk) / 4)


# ── runtime (optional) ────────────────────────────────────────────────────
def load_runtime():
    """Import Hermes' prompt-assembly path. Returns None if unavailable."""
    if HERMES_HOME not in sys.path:
        sys.path.insert(0, HERMES_HOME)
    try:
        from tools.registry import registry, discover_builtin_tools
        discover_builtin_tools()
        from agent.prompt_builder import build_skills_system_prompt
        from agent.subagents.progress import _build_child_system_prompt, child_task_message
        from tools.toolsets import resolve_toolset, _select_tool_names
        return {'registry': registry, 'skills': build_skills_system_prompt,
                'child_sys': _build_child_system_prompt, 'task_msg': child_task_message,
                'resolve_toolset': resolve_toolset, 'select': _select_tool_names}
    except Exception as exc:  # pragma: no cover - environment dependent
        print(f'[warn] Hermes runtime not importable ({exc!r}); '
              f'reporting state.db-only numbers', file=sys.stderr)
        return None


def measure_resident(rt, cap_toolsets):
    """Resident prompt cost for a child capped at *cap_toolsets*."""
    selected = rt['select'](cap_toolsets, [], quiet_mode=True)
    has_skills = any(t in selected for t in SKILL_GATE)
    tools = rt['registry'].get_definitions(selected, quiet=True)
    schema = json.dumps(tools, ensure_ascii=False)
    if has_skills:
        idx = rt['skills'](available_tools=selected, available_toolsets=set(cap_toolsets))
    else:
        idx = ''
    child_sys = rt['child_sys'](role='leaf', max_spawn_depth=1, child_depth=1)
    task = rt['task_msg']('Goal text', 'Context text for the child')
    return {
        'n_tools': len(selected),
        'has_skills_toolset': has_skills,
        'skills_index_chars': len(idx),
        'skills_index_tokens_approx': approx_tokens(idx),
        'tool_schema_tokens_approx': approx_tokens(schema),
        'child_prompt_tokens_approx': approx_tokens(child_sys),
        'task_message_tokens_approx': approx_tokens(task),
        'resident_tokens_approx': (approx_tokens(idx) + approx_tokens(schema)
                                   + approx_tokens(child_sys) + approx_tokens(task)),
        'tool_names': sorted(selected),
    }


# ── state.db ──────────────────────────────────────────────────────────────
def db_children(db_path):
    con = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True)
    cur = con.cursor()
    cur.execute("""SELECT id, api_call_count, input_tokens, output_tokens, cache_read_tokens,
                          cache_write_tokens, message_count, tool_call_count, started_at
                   FROM sessions WHERE source='subagent'""")
    cols = [d[0] for d in cur.description]
    kids = [dict(zip(cols, r)) for r in cur.fetchall()]

    # tools the children actually called
    # NOTE: GROUP BY is mandatory. Without it SQLite returns ONE arbitrary
    # tool_name paired with the total row count for that session, which
    # silently fabricates the per-tool attribution (observed on this machine:
    # read_file reported 218 instead of 98, terminal 78 instead of 210).
    tools_used = {}
    for k in kids:
        cur.execute("""SELECT tool_name, COUNT(*) FROM messages
                       WHERE session_id=? AND tool_name IS NOT NULL
                       GROUP BY tool_name""", (k['id'],))
        for t, n in cur.fetchall():
            tools_used[t] = tools_used.get(t, 0) + n

    # the skill index as the child actually received it (from the stored prompt)
    idx_chars = []
    for k in kids:
        cur.execute("""SELECT LENGTH(prompt) FROM system_prompts
                       WHERE hash=(SELECT system_prompt_hash FROM sessions WHERE id=?)""", (k['id'],))
        row = cur.fetchone()
        if row and row[0]:
            cur.execute("""SELECT prompt FROM system_prompts
                           WHERE hash=(SELECT system_prompt_hash FROM sessions WHERE id=?)""", (k['id'],))
            p = cur.fetchone()[0]
            i = p.find('## Skills (mandatory)')
            if i >= 0:
                j = p.find('\n# ', i + 20)
                idx_chars.append((j if j > 0 else len(p)) - i)
    con.close()
    return kids, tools_used, idx_chars


def db_report(db_path):
    kids, tools_used, idx_chars = db_children(db_path)
    if not kids:
        return {'n_children': 0, 'note': 'no source=subagent sessions in state.db'}
    tot = {k: sum((c.get(k) or 0) for c in kids)
           for k in ('api_call_count', 'input_tokens', 'output_tokens',
                     'cache_read_tokens', 'cache_write_tokens')}
    grand = tot['cache_read_tokens'] + tot['input_tokens'] + tot['output_tokens']
    per_turn = sorted((c['cache_read_tokens'] or 0) / (c['api_call_count'] or 1) for c in kids)
    n = len(per_turn)
    skill_calls = {t: v for t, v in tools_used.items() if 'skill' in t.lower()}
    all_calls = sum(tools_used.values())
    return {
        'n_children': len(kids),
        'totals': tot,
        'cache_read_share': round(tot['cache_read_tokens'] / grand, 4) if grand else 0,
        'cache_read_per_turn': {
            'min': per_turn[0], 'p25': per_turn[n // 4], 'median': per_turn[n // 2],
            'p75': per_turn[(3 * n) // 4], 'max': per_turn[-1],
        },
        'skills_index_chars_observed': {
            'min': min(idx_chars) if idx_chars else None,
            'max': max(idx_chars) if idx_chars else None,
        },
        'tools_called': dict(sorted(tools_used.items(), key=lambda x: -x[1])),
        'skill_tool_calls': skill_calls,
        'skill_tool_call_share_of_all_calls': (
            round(sum(skill_calls.values()) / all_calls, 5) if all_calls else 0),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--db', default=os.path.expanduser('~/.hermes/state.db'))
    ap.add_argument('--json', default=None)
    args = ap.parse_args()

    out = {'machine': 'hermes local', 'db': args.db}
    out['state_db'] = db_report(args.db)

    rt = load_runtime()
    if rt:
        PARENT = ['terminal', 'file', 'web', 'skills', 'search', 'browser', 'memory',
                  'cronjob', 'code_execution', 'todo', 'vision', 'image_gen',
                  'session_search', 'x_search', 'tts', 'catalog']
        NO_SKILLS = [t for t in PARENT if t != 'skills']
        out['resident'] = {
            'child_inherits_skills': measure_resident(rt, PARENT),
            'child_without_skills': measure_resident(rt, NO_SKILLS),
            'child_minimal': measure_resident(rt, ['terminal', 'file', 'web']),
        }
        a = out['resident']['child_inherits_skills']['resident_tokens_approx']
        b = out['resident']['child_without_skills']['resident_tokens_approx']
        out['resident']['saving_from_dropping_skills'] = {
            'tokens_per_turn': a - b,
            'share_of_boot': round((a - b) / a, 4) if a else 0,
        }

    text = json.dumps(out, ensure_ascii=False, indent=2)
    print(text)
    if args.json:
        with open(args.json, 'w', encoding='utf-8') as f:
            f.write(text)
        print(f'\nwrote {args.json}', file=sys.stderr)


if __name__ == '__main__':
    main()
