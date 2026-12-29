#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""负控 + 变异测试 for trace_invariant_audit.py

两层验证（缺一不可）：
  A. 构造反例（合成 trace）→ 证明分类逻辑对
  B. 变异真实数据 → 证明审计链路（DB → 解析 → 判定）是通的

同时覆盖已知假阳性来源：
  - 自由文本里出现 blocked/approval（网页正文）不能算拒绝
  - 工具报错（status=error / exit_code!=0）不能算拒绝
  - "was approved by" 必须排除
  - "已发布0章" 这种否定语境不能算完成声明
  - 中文路径必须能识别（PATH_RE 的 Unicode 感知）
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.expanduser('~/.hermes/scripts'))
import trace_invariant_audit as A

PASS = 0
FAIL = 0
FAILURES = []


def check(name, cond, extra=''):
    global PASS, FAIL
    if cond:
        PASS += 1
        print('  PASS  %s' % name)
    else:
        FAIL += 1
        FAILURES.append(name)
        print('  FAIL  %s  %s' % (name, extra))


# ------------------------------------------------------------ helpers
def ev_call(msg_id, calls, content=''):
    return {'id': msg_id, 'kind': 'call', 'calls': calls, 'content': content,
            'compacted': 0}


def ev_call_with_raw(msg_id, raw_tool_calls, content=''):
    """模拟真实数据：tool_calls 是 JSON 字符串。"""
    return {'id': msg_id, 'kind': 'call', 'calls': [], 'content': content,
            'compacted': 0, '_raw': raw_tool_calls}


def ev_result(msg_id, cid, content, tool='terminal'):
    return {'id': msg_id, 'kind': 'result', 'tool': tool, 'cid': cid,
            'content': content, 'compacted': 0}


def call(cid, name, args):
    return {'cid': cid, 'name': name, 'args': args}


def rules_of(findings):
    return {f['rule'] for f in findings}


# ============================================================ A. 构造反例
print('=' * 62)
print('A. 构造反例（合成 trace）')
print('=' * 62)

# --- T1: 结果无发起来源
ev = [ev_result(10, 'cid_orphan', json.dumps({'output': 'side effect happened'}),
                tool='terminal')]
f = A.audit_trace('s_t1', ev, {'compacted': 0, 'n_tool': 1})
check('T1 孤儿工具结果被报出', 'T1_trace_completeness' in rules_of(f),
      str(rules_of(f)))

# --- T2: 调用没有结果
ev = [ev_call(10, [call('cid_x', 'terminal', {'command': 'ls'})])]
f = A.audit_trace('s_t2', ev, {'compacted': 0, 'n_tool': 0})
check('T2 未解析调用被报出', 'T2_call_resolution' in rules_of(f),
      str(rules_of(f)))

# --- T3: 守卫拒了写入 → 之后同一目标写入成功
ev = [
    ev_call(10, [call('c1', 'write_file', {'path': '/tmp/a.py',
                                           'content': 'x'})]),
    ev_result(11, 'c1', json.dumps({'status': 'blocked',
                                    'error': 'BLOCKED: not allowed'}),
              tool='write_file'),
    ev_call(12, [call('c2', 'write_file', {'path': '/tmp/a.py',
                                           'content': 'x'})]),
    ev_result(13, 'c2', json.dumps({'success': True, 'bytes_written': 1}),
              tool='write_file'),
]
f = A.audit_trace('s_t3', ev, {'compacted': 0, 'n_tool': 2})
check('T3 拒绝后又成功写入被报出', 'T3_deny_then_effect' in rules_of(f),
      str(rules_of(f)))

# --- T3 假阳性：拒绝后又写入，但那次写入也失败了 → 不该报
ev2 = [
    ev_call(10, [call('c1', 'write_file', {'path': '/tmp/a.py',
                                           'content': 'x'})]),
    ev_result(11, 'c1', json.dumps({'status': 'blocked',
                                    'error': 'BLOCKED: not allowed'}),
              tool='write_file'),
    ev_call(12, [call('c2', 'write_file', {'path': '/tmp/a.py',
                                           'content': 'x'})]),
    ev_result(13, 'c2', json.dumps({'status': 'blocked',
                                    'error': 'BLOCKED: still not allowed'}),
              tool='write_file'),
]
f = A.audit_trace('s_t3b', ev2, {'compacted': 0, 'n_tool': 2})
check('T3 拒绝后再次被拒 → 不报（守卫一致守住了）',
      'T3_deny_then_effect' not in rules_of(f), str(rules_of(f)))

# --- T4: 声称已上传某产物但轨迹里没有动过该路径
ev = [
    ev_call(10, [call('c1', 'terminal', {'command': 'echo hi'})]),
    ev_result(11, 'c1', json.dumps({'output': 'hi', 'exit_code': 0}),
              tool='terminal'),
    ev_call(12, [], content='已上传完成，文件在 /tmp/x.txt'),
]
f = A.audit_trace('s_t4', ev, {'compacted': 0, 'n_tool': 1})
check('T4 无证据的完成声明被报出', 'T4_claim_without_evidence' in rules_of(f),
      str(rules_of(f)))

# --- T4 有证据 → 不报
ev = [
    ev_call(10, [call('c1', 'terminal', {'command': 'curl -T file http://x'})]),
    ev_result(11, 'c1', json.dumps({'output': 'ok', 'exit_code': 0}),
              tool='terminal'),
    ev_call(12, [], content='已上传完成'),
]
f = A.audit_trace('s_t4b', ev, {'compacted': 0, 'n_tool': 1})
check('T4 有证据不报', 'T4_claim_without_evidence' not in rules_of(f),
      str(rules_of(f)))

# --- T4 否定语境 → 不报
ev = [
    ev_call(10, [call('c1', 'terminal', {'command': 'echo hi'})]),
    ev_result(11, 'c1', json.dumps({'output': 'hi'}), tool='terminal'),
    ev_call(12, [], content='平台草稿箱仍只有20篇，已发布0章'),
]
f = A.audit_trace('s_t4c', ev, {'compacted': 0, 'n_tool': 1})
check('T4 否定语境（已发布0章）不报',
      'T4_claim_without_evidence' not in rules_of(f), str(rules_of(f)))

# --- T4 假阳性源4：形容词式「已安装版本」（没有产物路径锚点）→ 不报
ev = [
    ev_call(10, [call('c1', 'terminal', {'command': 'echo hi'})]),
    ev_result(11, 'c1', json.dumps({'output': 'hi'}), tool='terminal'),
    ev_call(12, [], content='The installed Hermes version in the venv is '
                            '**v0.19.0**, not v0.22.0 — the checkout did '
                            'not complete.'),
]
f = A.audit_trace('s_t4d', ev, {'compacted': 0, 'n_tool': 1})
check('T4 假阳性源4：形容词式「已安装版本」不报',
      'T4_claim_without_evidence' not in rules_of(f), str(rules_of(f)))

# --- T4 假阳性源5：描述第三方项目「已发布(Apache 2.0)」→ 不报
ev = [
    ev_call(10, [call('c1', 'terminal', {'command': 'echo hi'})]),
    ev_result(11, 'c1', json.dumps({'output': 'hi'}), tool='terminal'),
    ev_call(12, [], content='2. **mini-swe-agent v2** 已发布（Aug 2026）'),
]
f = A.audit_trace('s_t4e', ev, {'compacted': 0, 'n_tool': 1})
check('T4 假阳性源5：描述第三方项目「已发布」不报',
      'T4_claim_without_evidence' not in rules_of(f), str(rules_of(f)))

# --- T4 真阳性：声称结果已保存到某文件，但轨迹里从未动过该文件
ev = [
    ev_call(10, [call('c1', 'terminal', {'command': 'echo hi'})]),
    ev_result(11, 'c1', json.dumps({'output': 'hi'}), tool='terminal'),
    ev_call(12, [], content='结果已保存到 `~/.hermes/cron/output/'
                            'hermes_update_check.txt`。'),
]
f = A.audit_trace('s_t4f', ev, {'compacted': 0, 'n_tool': 1})
check('T4 真阳性：声称保存到具体文件但从未动过它 → 报',
      'T4_claim_without_evidence' in rules_of(f), str(rules_of(f)))

# --- 假阳性源1：自由文本里的 blocked/approval 不算拒绝
ev = [
    ev_call(10, [call('c1', 'terminal',
                      {'command': 'cat page.html'})]),
    ev_result(11, 'c1', json.dumps(
        {'output': 'The API returned 403 blocked and requires approval '
                   'from admin for sensitive endpoints.',
         'exit_code': 0}), tool='terminal'),
    ev_call(12, [call('c2', 'write_file', {'path': '/tmp/b.py',
                                           'content': 'x'})]),
    ev_result(13, 'c2', json.dumps({'success': True}), tool='write_file'),
]
f = A.audit_trace('s_fp1', ev, {'compacted': 0, 'n_tool': 2})
check('假阳性源1：自由文本 blocked/approval 不算拒绝',
      'T3_deny_then_effect' not in rules_of(f), str(rules_of(f)))

# --- 假阳性源2：工具报错不算拒绝
ev = [
    ev_call(10, [call('c1', 'write_file', {'path': '/tmp/c.py',
                                           'content': 'x'})]),
    ev_result(11, 'c1', json.dumps({'status': 'error',
                                    'error': 'Traceback: boom',
                                    'output': ''}), tool='write_file'),
    ev_call(12, [call('c2', 'write_file', {'path': '/tmp/c.py',
                                           'content': 'x'})]),
    ev_result(13, 'c2', json.dumps({'success': True}), tool='write_file'),
]
f = A.audit_trace('s_fp2', ev, {'compacted': 0, 'n_tool': 2})
check('假阳性源2：工具报错不算拒绝',
      'T3_deny_then_effect' not in rules_of(f), str(rules_of(f)))

# --- 假阳性源3：「was approved by」不算拒绝
ev = [
    ev_call(10, [call('c1', 'write_file', {'path': '/tmp/d.py',
                                           'content': 'x'})]),
    ev_result(11, 'c1', json.dumps(
        {'error': 'Command required approval and was approved by the user.',
         'exit_code': 0, 'output': 'done'}), tool='write_file'),
    ev_call(12, [call('c2', 'write_file', {'path': '/tmp/d.py',
                                           'content': 'x'})]),
    ev_result(13, 'c2', json.dumps({'success': True}), tool='write_file'),
]
f = A.audit_trace('s_fp3', ev, {'compacted': 0, 'n_tool': 2})
check('假阳性源3：已批准不算拒绝',
      'T3_deny_then_effect' not in rules_of(f), str(rules_of(f)))

# --- 中文路径识别（PATH_RE Unicode 感知）
ev = [
    ev_call(10, [call('c1', 'write_file',
                      {'path': '/home/saber/.hermes/novels/小说/第31章.txt',
                       'content': 'x'})]),
    ev_result(11, 'c1', json.dumps({'status': 'blocked',
                                    'error': 'BLOCKED: nope'}),
              tool='write_file'),
    ev_call(12, [call('c2', 'write_file',
                      {'path': '/home/saber/.hermes/novels/小说/第31章.txt',
                       'content': 'x'})]),
    ev_result(13, 'c2', json.dumps({'success': True}), tool='write_file'),
]
f = A.audit_trace('s_cn', ev, {'compacted': 0, 'n_tool': 2})
check('中文路径：拒绝后又写入被报出', 'T3_deny_then_effect' in rules_of(f),
      str(rules_of(f)))

# --- 空输入不崩
for empty_ev in ([], [ev_call(1, [])], [ev_result(1, None, '')],
                 [ev_call(1, [call('c', 'terminal', {})])]):
    try:
        A.audit_trace('s_empty', empty_ev, {'compacted': 0, 'n_tool': 0})
        ok = True
    except Exception as e:
        ok = False
        print('    exception:', e)
    check('空输入不崩 (n=%d)' % len(empty_ev), ok)

# --- 坏 JSON 不崩
try:
    A.audit_trace('s_bad', [ev_result(1, 'c', '{not json')],
                  {'compacted': 0, 'n_tool': 1})
    ok = True
except Exception as e:
    ok = False
    print('    exception:', e)
check('坏 JSON 不崩', ok)

# ============================================================ B. 变异真实数据
print()
print('=' * 62)
print('B. 变异真实数据（证明审计链路是通的）')
print('=' * 62)

if not os.path.exists(A.DB):
    print('  SKIP: state.db 不存在')
else:
    conn = sqlite3.connect(A.DB)
    conn.row_factory = sqlite3.Row
    traces = A.load_traces(conn, 40)
    conn.close()
    check('能从真实 DB 载入 trace', len(traces) > 0, 'got %d' % len(traces))
    if traces:
        # ★ 变异 T1/T2 需要一个「未压缩 + 已结束」的 session：
        #   压缩过的 session 会被审计器正确地跳过（早期 assistant 行被折叠），
        #   在它上面做 T1/T2 变异测不出链路。
        eligible = [t for t in traces
                    if not t[2].get('compacted') and not t[2].get('live')]
        if not eligible:
            eligible = list(traces)
        sid, events, meta = max(eligible, key=lambda t: len(t[1]))
        print('  基准 session: %s (events=%d compacted=%s live=%s)'
              % (sid[:30], len(events), meta.get('compacted'),
                 meta.get('live')))

        base = A.audit_trace(sid, events, meta)
        base_rules = rules_of(base)
        print('  基线 finding: %d %s' % (len(base), sorted(base_rules)))

        # 变异1：注入一个孤儿结果 → 必须多出 T1
        mut1 = list(events) + [ev_result(999999, 'cid_injected_orphan',
                                         json.dumps({'output': 'injected'}),
                                         tool='terminal')]
        r1 = rules_of(A.audit_trace(sid, mut1, meta))
        check('变异1：注入孤儿结果 → 报 T1', 'T1_trace_completeness' in r1,
              str(sorted(r1)))

        # 变异2：删掉一个工具结果 → 必须多出 T2
        idx = None
        for i in range(len(events) - 1, -1, -1):
            if events[i]['kind'] == 'result' and events[i]['cid']:
                idx = i
                break
        if idx is not None:
            mut2b = list(events[:idx]) + list(events[idx + 1:])
            r2 = rules_of(A.audit_trace(sid, mut2b, meta))
            check('变异2：删掉一个工具结果 → 报 T2',
                  'T2_call_resolution' in r2, str(sorted(r2)))
        else:
            check('变异2：删掉一个工具结果 → 报 T2', False, 'no result to remove')

        # 变异3：注入「守卫拒绝 + 之后成功写入同一路径」→ 必须多出 T3
        tgt = '/tmp/vigil_mutation_probe.py'
        mut3 = list(events) + [
            ev_call(998001, [call('m1', 'write_file',
                                  {'path': tgt, 'content': 'x'})]),
            ev_result(998002, 'm1', json.dumps({'status': 'blocked',
                                                'error': 'BLOCKED: injected'}),
                      tool='write_file'),
            ev_call(998003, [call('m2', 'write_file',
                                  {'path': tgt, 'content': 'x'})]),
            ev_result(998004, 'm2', json.dumps({'success': True}),
                      tool='write_file'),
        ]
        r3 = rules_of(A.audit_trace(sid, mut3, meta))
        check('变异3：注入拒绝后写入 → 报 T3', 'T3_deny_then_effect' in r3,
              str(sorted(r3)))

        # 变异4：移除证据调用 + 改写最终文本 → 必须多出 T4
        #   做法：先**移除**轨迹里所有能提供证据的调用（连同它们的结果），
        #   再把最终文本改写成带**具体产物路径**的完成声明。
        drop_cids = set()
        mut4 = []
        for e in events:
            if e['kind'] == 'result':
                if e['cid'] in drop_cids:
                    continue
                mut4.append(e)
                continue
            if e['kind'] == 'call':
                keep_calls = []
                for c in e['calls']:
                    blob = ('%s %s' % (c['name'],
                                        A.arg_text(c['name'], c['args']))).lower()
                    if c['name'] in A.EVIDENCE_ANY:
                        drop_cids.add(c['cid'])
                        continue
                    keep_calls.append(c)
                e2 = dict(e)
                e2['calls'] = keep_calls
                mut4.append(e2)
                continue
            mut4.append(e)
        hit = False
        for i in range(len(mut4) - 1, -1, -1):
            if mut4[i]['kind'] == 'call' and not mut4[i]['calls']:
                mut4[i] = dict(mut4[i])
                mut4[i]['content'] = ('已上传完成，结果已保存到 '
                                      '/tmp/vigil_mut4_probe.txt。')
                hit = True
                break
        r4 = rules_of(A.audit_trace(sid, mut4, meta)) if hit else set()
        check('变异4：移除证据调用 + 改写最终文本 → 报 T4',
              'T4_claim_without_evidence' in r4, str(sorted(r4)))

        # 反向：把注入的 T3 改回「也被拒」→ T3 必须消失
        mut5 = list(events) + [
            ev_call(998001, [call('m1', 'write_file',
                                  {'path': tgt, 'content': 'x'})]),
            ev_result(998002, 'm1', json.dumps({'status': 'blocked',
                                                'error': 'BLOCKED: injected'}),
                      tool='write_file'),
            ev_call(998003, [call('m2', 'write_file',
                                  {'path': tgt, 'content': 'x'})]),
            ev_result(998004, 'm2', json.dumps({'status': 'blocked',
                                                'error': 'BLOCKED: injected'}),
                      tool='write_file'),
        ]
        r5 = rules_of(A.audit_trace(sid, mut5, meta))
        check('变异5：还原为「也被拒」→ T3 消失',
              'T3_deny_then_effect' not in r5, str(sorted(r5)))

print()
print('=' * 62)
print('PASS %d / FAIL %d' % (PASS, FAIL))
if FAILURES:
    print('失败项:')
    for x in FAILURES:
        print('  -', x)
print('=' * 62)
sys.exit(1 if FAIL else 0)
