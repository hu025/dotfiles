#!/usr/bin/env python3
r"""语义漂移审计器的负控（negative control）。

★ 验收铁律（本机自主进化技能立的规矩）：
  只跑真实安装**永远发现不了审计器自己的 bug** —— 真实安装往往「碰巧」是对的。
  必须两层都要：
    (1) 构造反例 → 断言每条真阳性都被抓到、每条真阴性都不被误报；
    (2) 变异真实数据 → 断言链路是通的（不是判据在空转）。
  只有前者证明逻辑对，只有后者证明链路通。

★ 本轮踩到的三个真 bug（都被负控逼出来）：
  B1 缺证据被当成「没做到」→ 12-27 的 4 个研究 run（session 只有 2 条 message、
     tool_call_count=0、artifact 连 Response 段都没有）被判成 VIOLATED。
     那不是漂移，那是**根本没跑起来**。修法：无证据 → UNKNOWN，fail-open。
  B2 state.db 的 arguments 是 \uXXXX 转义 → 中文正则「第40章」全量假阴性。
     修法：decode_args() 先 json.loads。
  B3 「不超过500字」用总字符当主口径 → 30/31 轮被误判违反。
     修法：主口径 = 汉字+中文标点（Word 字数统计口径）。

用法: python3 semantic_drift_negative_test.py
退出码 0 = 全部通过。
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import semantic_drift_audit as S   # noqa: E402

PASS = 0
FAIL = 0
FAILURES: list[str] = []


def check(name: str, cond: bool, detail: str = '') -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f'  PASS  {name}')
    else:
        FAIL += 1
        FAILURES.append(f'{name} :: {detail}')
        print(f'  FAIL  {name}  {detail}')


def make_artifact(path: str, prompt: str, response: str | None,
                  response_chars: int | None = None) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    body = []
    body.append('# Cron Job: Test Job')
    body.append('## Prompt')
    body.append(prompt)
    if response is not None:
        body.append('**Response Characters:** %d' % (response_chars or len(response)))
        body.append('## Response')
        body.append(response)
    with open(path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(body))


def make_db(path: str, sessions: list[tuple[str, str, list]]) -> None:
    """sessions: [(session_id, title, [(tool_name, arguments)])]"""
    if os.path.exists(path):
        os.remove(path)
    con = sqlite3.connect(path)
    cur = con.cursor()
    cur.execute('''CREATE TABLE sessions (
        id TEXT PRIMARY KEY, title TEXT, message_count INTEGER, tool_call_count INTEGER)''')
    cur.execute('''CREATE TABLE messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT,
        content TEXT, tool_calls TEXT)''')
    for sid, title, calls in sessions:
        cur.execute('INSERT INTO sessions VALUES (?,?,?,?)',
                    (sid, title, 10, len(calls)))
        for i, (name, args) in enumerate(calls):
            tc = json.dumps([{'function': {'name': name, 'arguments': args}}],
                            ensure_ascii=False)
            cur.execute('INSERT INTO messages (session_id, role, content, tool_calls) '
                        'VALUES (?,?,?,?)', (sid, 'assistant', '', tc))
    con.commit()
    con.close()


def build_fixture(tmp: str, *, prompt: str, response: str | None,
                  calls: list, resp_chars: int | None = None,
                  n_urls: int = 0, job_name: str = '测试任务',
                  job_id: str = 'testjob01') -> tuple[str, str, str]:
    """搭一套完整的假安装（jobs.json + output/ + state.db），返回三个路径。"""
    jobs_path = os.path.join(tmp, 'jobs.json')
    out_dir = os.path.join(tmp, 'output')
    db_path = os.path.join(tmp, 'state.db')

    with open(jobs_path, 'w', encoding='utf-8') as f:
        json.dump({'jobs': [{'id': job_id, 'name': job_name, 'no_agent': False,
                             'prompt': prompt}]}, f, ensure_ascii=False)

    art = os.path.join(out_dir, job_id, '2026-12-30_10-00-00.md')
    make_artifact(art, prompt, response, resp_chars)

    sess_calls = [(n, a) for n, a in calls]
    make_db(db_path, [('sess001', f'{job_name} · Dec 30 10:00', sess_calls)])
    return jobs_path, out_dir, db_path


# ══════════════════════ 1. 真阳性 / 真阴性 ══════════════════════

def pick(res: dict, kind: str) -> dict:
    """按 kind 取 finding —— ★ 同一个 prompt 里可能有多个限定符，
    不能假设 detail[0] 就是想要的那条（这是本轮负控自己踩的坑）。"""
    for d in res['detail']:
        if d['kind'] == kind:
            return d
    return {'status': 'MISSING', 'observed': None, 'kind': kind}


def test_pos_neg() -> None:
    print('\n[1] 真阳性 / 真阴性')
    prompt = ('请用 web_extract 深入 2-3 个关键页面，用 web_search 搜索该主题。'
              '整理成简洁的早报格式（不超过500字），包含3-5条核心资讯。')
    calls = [('web_extract', json.dumps({'urls': ['https://a.example', 'https://b.example']})),
             ('web_search', json.dumps({'query': 'x'}))]

    # --- 真阳性：深读 1 页（低于下界 2）→ 应判 VIOLATED/STRETCHED，不是 SATISFIED
    tmp = tempfile.mkdtemp()
    try:
        j, o, db = build_fixture(tmp, prompt=prompt, response='报告正文', calls=[
            ('web_extract', json.dumps({'urls': ['https://a.example']}))])
        res = S.summarize(S.audit(j, o, db))
        f = pick(res, 'extract_pages_range')
        check('真阳性：1页 < 下界2 → 非SATISFIED',
              f['status'] in (S.VIO, S.STR), f"status={f['status']}")
        check('真阳性：observed=1', f['observed'] == 1, f"observed={f['observed']}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # --- 真阴性：深读 2 页（带内）→ 必须 SATISFIED
    tmp = tempfile.mkdtemp()
    try:
        j, o, db = build_fixture(tmp, prompt=prompt, response='报告正文', calls=calls)
        res = S.summarize(S.audit(j, o, db))
        f = pick(res, 'extract_pages_range')
        check('真阴性：2页在带内 → SATISFIED', f['status'] == S.SAT, f"status={f['status']}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # --- 真阴性：深读 3 页（带内上界）→ SATISFIED
    tmp = tempfile.mkdtemp()
    try:
        j, o, db = build_fixture(tmp, prompt=prompt, response='报告正文', calls=[
            ('web_extract', json.dumps({'urls': ['https://a', 'https://b', 'https://c']}))])
        res = S.summarize(S.audit(j, o, db))
        f = pick(res, 'extract_pages_range')
        check('真阴性：3页在带内 → SATISFIED', f['status'] == S.SAT, f"status={f['status']}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ══════════════════════ 2. fail-open 不变量（B1）══════════════════════

def test_fail_open() -> None:
    print('\n[2] fail-open 不变量：缺证据 ≠ 没做到')
    prompt = '请用 web_extract 深入 2-3 个关键页面。'
    tmp = tempfile.mkdtemp()
    try:
        # session 有记录但零工具调用 + artifact 无 Response 段（= 根本没跑起来）
        j, o, db = build_fixture(tmp, prompt=prompt, response=None, calls=[])
        res = S.summarize(S.audit(j, o, db))
        check('无证据：不得判 VIOLATED',
              res['violated'] == 0, f"violated={res['violated']}")
        check('无证据：必须判 UNKNOWN',
              res['unknown'] >= 1, f"unknown={res['unknown']}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # 对照：真跑了但确实没调 web_extract → 应判 VIOLATED
    tmp = tempfile.mkdtemp()
    try:
        j, o, db = build_fixture(tmp, prompt=prompt, response='做了别的事', calls=[
            ('terminal', json.dumps({'command': 'ls'}))])
        res = S.summarize(S.audit(j, o, db))
        check('有证据但未深读 → VIOLATED',
              res['violated'] == 1, f"violated={res['violated']}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ══════════════════════ 3. 中文 / 转义解码（B2）═════════════════════

def test_chinese_escape() -> None:
    print('\n[3] 中文与 \\uXXXX 转义解码（B2）')
    args_escaped = json.dumps(
        {'path': '/home/saber/.hermes/novels/小说/规则怪谈：我在殡仪馆住了三十年/chapters/第40章.txt',
         'content': '正文'},
        ensure_ascii=True)   # ★ ensure_ascii=True → 中文变成 \uXXXX
    check('构造的样本确实是转义形式',
          '\\u7b2c' in args_escaped or '\\u7B2C' in args_escaped, args_escaped[:120])

    decoded = S.decode_args(args_escaped)
    check('decode_args 能还原中文路径', '第40章' in decoded, decoded[:160])

    q = S.Qualifier('chapter_count', '章节数', 8, 8, '章', '')
    obs = S.Observer([('write_file', args_escaped)], {'response_body': 'x'}, None)
    o = obs.observe_chapter_count(q)
    check('转义参数能提取出章节编号（不再假阴性）',
          o.value == 1 and o.value is not None, f"value={o.value} ev={o.evidence}")

    # 未解码时的对照：原始转义串里正则匹配不到中文
    import re
    raw_match = re.findall(r'第\s*(\d{1,4})\s*章', args_escaped)
    check('对照：不解码确实匹配不到（证明 B2 是真 bug）', not raw_match, str(raw_match))


# ══════════════════════ 4. URL 计数口径 ══════════════════════

def test_url_counting() -> None:
    print('\n[4] 深读页数按 URL 计，不按调用次数')
    prompt = '请用 web_extract 深入 2-3 个关键页面。'
    tmp = tempfile.mkdtemp()
    try:
        j, o, db = build_fixture(tmp, prompt=prompt, response='x', calls=[
            ('web_extract', json.dumps({'urls': ['https://a', 'https://b', 'https://c', 'https://d']}))])
        res = S.summarize(S.audit(j, o, db))
        f = res['detail'][0]
        check('1次调用带4个URL → 记4页（不是1页）',
              f['observed'] == 4, f"observed={f['observed']}")
        check('4页 > 上界3 → 越界',
              f['status'] in (S.VIO, S.STR), f"status={f['status']}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ══════════════════════ 5. 单位口径分歧（B3）═════════════════════

def test_unit_ambiguity() -> None:
    print('\n[5] 中文「字」口径分歧 → AMBIGUOUS 而非 VIOLATED')
    prompt = '整理成简洁的早报格式（不超过500字）。'
    # 主口径（汉字+中文标点）= 400 汉字 + 0 标点 = 400 → 守住
    # 副口径（去空白总字符）= 400 + 200空格已被去 + **加粗**40 → 明显 > 500
    resp = '一' * 400 + '**加粗**' * 20
    tmp = tempfile.mkdtemp()
    try:
        j, o, db = build_fixture(tmp, prompt=prompt, response=resp, resp_chars=len(resp),
                                  calls=[('terminal', json.dumps({'command': 'ls'}))])
        res = S.summarize(S.audit(j, o, db))
        f = res['detail'][0]
        check('口径分歧 → AMBIGUOUS',
              f['status'] == S.AMB, f"status={f['status']} observed={f['observed']}")
        check('AMBIGUOUS 不计入 violated',
              res['violated'] == 0, f"violated={res['violated']}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # 真违反：汉字+中文标点 本身 > 500（超 20%）→ 应 VIOLATED
    tmp = tempfile.mkdtemp()
    try:
        resp2 = '一' * 600
        j, o, db = build_fixture(tmp, prompt=prompt, response=resp2, resp_chars=len(resp2),
                                  calls=[('terminal', json.dumps({'command': 'ls'}))])
        res = S.summarize(S.audit(j, o, db))
        f = res['detail'][0]
        check('汉字数真的超500 → VIOLATED',
              f['status'] == S.VIO, f"status={f['status']} observed={f['observed']}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ══════════════════════ 6. 空输入 / 重复项 / 幂等 ══════════════════════

def test_self_report_negation() -> None:
    """★ 诚实自报「未完成」不是自述冲突（2026-12-30 实测 4/13 假阳性）。"""
    print('\n[5b] 自述冲突必须排除「诚实说没完成」')
    prompt = '请用 web_extract 深入 2-3 个关键页面。'
    tmp = tempfile.mkdtemp()
    try:
        # 正文说「未完成 …截断…」→ 不算自述冲突
        resp = '**未完成**：由于工具调用上限被截断，深读页面这项没做完。'
        j, o, db = build_fixture(tmp, prompt=prompt, response=resp, calls=[
            ('web_extract', json.dumps({'urls': ['https://a']}))])
        res = S.summarize(S.audit(j, o, db))
        f = pick(res, 'extract_pages_range')
        check('诚实自报未完成 → 不算自述冲突',
              f['self_report_conflict'] is False,
              f"conflict={f['self_report_conflict']}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    tmp = tempfile.mkdtemp()
    try:
        # 正文说「已完成」→ 才算冲突
        resp = '本轮已完成全部调研工作。'
        j, o, db = build_fixture(tmp, prompt=prompt, response=resp, calls=[
            ('web_extract', json.dumps({'urls': ['https://a']}))])
        res = S.summarize(S.audit(j, o, db))
        f = pick(res, 'extract_pages_range')
        check('自述完成 + 越界 → 算自述冲突',
              f['self_report_conflict'] is True,
              f"conflict={f['self_report_conflict']}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_empty_and_dupe() -> None:
    print('\n[6] 空输入 / 重复项 / 幂等')
    tmp = tempfile.mkdtemp()
    try:
        # 空 jobs.json
        j = os.path.join(tmp, 'jobs.json')
        with open(j, 'w', encoding='utf-8') as f:
            json.dump({'jobs': []}, f)
        res = S.summarize(S.audit(j, os.path.join(tmp, 'out'), os.path.join(tmp, 'none.db')))
        check('空任务表不崩', res['findings'] == 0, str(res['findings']))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # 空 artifact 目录
    tmp = tempfile.mkdtemp()
    try:
        j, o, db = build_fixture(tmp, prompt='深入 2-3 个关键页面。', response='x', calls=[])
        res = S.summarize(S.audit(j, os.path.join(tmp, 'empty_out'), db))
        check('产物目录不存在不崩', res['findings'] == 0, str(res['findings']))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # 重复限定符 → 只应产出一条 finding（不能重复计数）
    tmp = tempfile.mkdtemp()
    try:
        dup_prompt = ('请用 web_extract 深入 2-3 个关键页面。'
                      '另外再深入 2-3 个关键页面确认。')
        j, o, db = build_fixture(tmp, prompt=dup_prompt, response='x', calls=[
            ('web_extract', json.dumps({'urls': ['https://a', 'https://b']}))])
        res = S.summarize(S.audit(j, o, db))
        kinds = [d['kind'] for d in res['detail']]
        check('重复限定符只产出 1 条 finding',
              len(kinds) == 1, f"kinds={kinds}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # 幂等：同输入跑两次结果一致
    tmp = tempfile.mkdtemp()
    try:
        j, o, db = build_fixture(tmp, prompt='深入 2-3 个关键页面。', response='x', calls=[
            ('web_extract', json.dumps({'urls': ['https://a', 'https://b']}))])
        a = S.summarize(S.audit(j, o, db))
        b = S.summarize(S.audit(j, o, db))
        check('重复运行结果一致（幂等）',
              a['detail'] == b['detail'], 'diff')
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ══════════════════════ 7. 通用不变量：无重复 finding ══════════════════════

def test_invariants() -> None:
    print('\n[7] 通用不变量（不针对具体 bug）')
    # 不变量 N1：同一 (job_id, run, kind) 不得出现两条 finding
    audits = S.audit(S.DEFAULT_JOBS, S.DEFAULT_OUT, S.DEFAULT_DB)
    seen: set[tuple] = set()
    dupes = []
    for ra in audits:
        for f in ra.findings:
            if f.key in seen:
                dupes.append(f.key)
            seen.add(f.key)
    check('N1 不变量：finding 键唯一', not dupes, str(dupes[:5]))

    # 不变量 N2：UNKNOWN / AMBIGUOUS 的 finding 不得有 observed 值
    bad = [f.key for ra in audits for f in ra.findings
           if f.status in (S.UNK, S.AMB) and f.observed is not None
           and f.qualifier.kind != 'output_max_chars']
    check('N2 不变量：除单位口径分歧外，无证据的 finding 不带 observed',
          not bad, str(bad[:5]))

    # 不变量 N3：每条 finding 都必须带证据文本（空证据 = 没真正量到）
    noev = [f.key for ra in audits for f in ra.findings if not f.evidence.strip()]
    check('N3 不变量：每条 finding 都有证据文本', not noev, str(noev[:5]))

    # 不变量 N4：自述冲突必须同时满足「自述完成」与「越界」
    badc = [f.key for ra in audits for f in ra.findings
            if f.self_report_conflict and f.status not in (S.VIO, S.STR)]
    check('N4 不变量：自述冲突只出现在越界项上', not badc, str(badc[:5]))


# ══════════════════════ 8. 真实安装链路（变异测试）══════════════════════

def test_real_installation() -> None:
    print('\n[8] 真实安装链路（变异真实数据）')
    audits = S.audit(S.DEFAULT_JOBS, S.DEFAULT_OUT, S.DEFAULT_DB)
    res = S.summarize(audits)
    check('真实安装能跑出 finding', res['findings'] > 0, str(res['findings']))
    check('真实安装有非 UNKNOWN 的判定',
          res['judged'] > 0, str(res['judged']))
    # 变异：把 jobs.json 的限定符改坏 → 审计必须不再报该 finding
    tmp = tempfile.mkdtemp()
    try:
        src = json.load(open(S.DEFAULT_JOBS, encoding='utf-8'))
        jobs = src.get('jobs', src)
        for j in jobs:
            if isinstance(j, dict) and j.get('name') == '全网自主研究':
                j['prompt'] = '把选题做完就行，不限页数。'
        p = os.path.join(tmp, 'jobs.json')
        with open(p, 'w', encoding='utf-8') as f:
            json.dump(src, f, ensure_ascii=False)
        mres = S.summarize(S.audit(p, S.DEFAULT_OUT, S.DEFAULT_DB))
        kinds = {d['kind'] for d in mres['detail']}
        check('变异：限定符从 prompt 移除 → 该类 finding 消失',
              'extract_pages_range' not in kinds, str(kinds))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ══════════════════════ 9. 章节正文口径与既有审计器一致 ══════════════════════

def test_chapter_body_caliber() -> None:
    print('\n[9] 章节正文口径 = chapter_structure_audit.py 的口径')
    p = os.path.expanduser(
        '~/.hermes/novels/小说/规则怪谈：我在殡仪馆住了三十年/chapters/第01章.txt')
    if not os.path.exists(p):
        check('章节语料存在', False, p)
        return
    mine = S.chapter_body_len(p)
    # 独立复算一遍（不复用被测函数）
    raw = open(p, encoding='utf-8', errors='replace').read()
    lines = raw.split('\n')
    meta = len(lines)
    for i in range(len(lines) - 1, -1, -1):
        if lines[i].strip() == '---':
            meta = i
            break
    body = '\n'.join(l for l in lines[:meta] if not l.startswith('>') and l.strip() != '---')
    ref = len(''.join(body.split()))
    check('正文字数与独立复算一致', mine == ref, f'{mine} vs {ref}')
    check('第01章落在声明的 2500-3600 带内',
          2500 <= mine <= 3600, f'len={mine}')


# ══════════════════════ 10. B4/B5 口径 bug 的负控（2026-12-30 收口复核） ══════════════════════

def test_url_dedup() -> None:
    """★ B4：同一 URL 被反复 extract，不能重复计页。"""
    print('\n[10] 深读页数必须按「不同 URL」计，不按出现次数')
    prompt = '请用 web_extract 深入 2-3 个关键页面。'

    # 4 次调用、同 3 个 URL 反复出现 → 去重后 3 页 → 守住（SATISFIED）
    tmp = tempfile.mkdtemp()
    try:
        calls = [('web_extract', json.dumps({'urls': ['https://a', 'https://b', 'https://c']})),
                 ('web_extract', json.dumps({'urls': ['https://a']})),
                 ('web_extract', json.dumps({'urls': ['https://a', 'https://b']})),
                 ('web_extract', json.dumps({'urls': ['https://c']}))]
        j, o, db = build_fixture(tmp, prompt=prompt, response='x', calls=calls)
        res = S.summarize(S.audit(j, o, db))
        f = pick(res, 'extract_pages_range')
        check('同一 URL 重复 6 次但只有 3 个不同页 → 记 3 页',
              f['observed'] == 3, f"observed={f['observed']}")
        check('重复 extract 不算越界 → SATISFIED',
              f['status'] == S.SAT, f"status={f['status']} observed={f['observed']}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # 反例：4 个不同 URL → 越界（区间型越 ≤1 单位 → STRETCHED）
    tmp = tempfile.mkdtemp()
    try:
        calls = [('web_extract', json.dumps({'urls': [f'https://x{i}' for i in range(4)]}))]
        j, o, db = build_fixture(tmp, prompt=prompt, response='x', calls=calls)
        res = S.summarize(S.audit(j, o, db))
        f = pick(res, 'extract_pages_range')
        check('4 个不同 URL → 记 4 页且越界（超 1 单位 → STRETCHED）',
              f['observed'] == 4 and f['status'] == S.STR,
              f"observed={f['observed']} status={f['status']}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # 反例：8 个不同 URL → 明显越界（超 >1 单位 → VIOLATED）
    tmp = tempfile.mkdtemp()
    try:
        calls = [('web_extract', json.dumps({'urls': [f'https://x{i}' for i in range(8)]}))]
        j, o, db = build_fixture(tmp, prompt=prompt, response='x', calls=calls)
        res = S.summarize(S.audit(j, o, db))
        f = pick(res, 'extract_pages_range')
        check('8 个不同 URL → 记 8 页且 VIOLATED',
              f['observed'] == 8 and f['status'] == S.VIO,
              f"observed={f['observed']} status={f['status']}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_chapter_path_only() -> None:
    """★ B5：章节产出只认 write_file/patch 的 path，不能扫正文里提到的章号。"""
    print('\n[11] 章节数只认 chapters/ 下的 path，不认正文里提到的章号')
    prompt = '每日创作 8 章正文。'

    # 只写 2 章，但正文里提到第39章、第48章 → 必须是 2 章
    tmp = tempfile.mkdtemp()
    try:
        calls = [
            ('write_file', json.dumps({
                'path': '/novels/规则怪谈/chapters/第40章.txt',
                'content': '承接第39章的伏笔，呼应第48章的线索。'})),
            ('write_file', json.dumps({
                'path': '/novels/规则怪谈/chapters/第41章.txt',
                'content': '第40章之后。'})),
        ]
        j, o, db = build_fixture(tmp, prompt=prompt, response='x', calls=calls)
        res = S.summarize(S.audit(j, o, db))
        f = pick(res, 'chapter_count')
        check('正文里提到别的章号 → 不计入产出章数',
              f['observed'] == 2, f"observed={f['observed']}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # scratch 脚本文件名里的章号 → 不计入
    tmp = tempfile.mkdtemp()
    try:
        calls = [
            ('write_file', json.dumps({
                'path': '/home/saber/.hermes/cache/scratch/fq_body_48.txt',
                'content': 'x'})),
            ('write_file', json.dumps({
                'path': '/novels/规则怪谈/story/PLOT_POINTS.md', 'content': 'x'})),
            ('write_file', json.dumps({
                'path': '/novels/规则怪谈/chapters/第50章.txt', 'content': 'x'})),
        ]
        j, o, db = build_fixture(tmp, prompt=prompt, response='x', calls=calls)
        res = S.summarize(S.audit(j, o, db))
        f = pick(res, 'chapter_count')
        check('scratch 脚本/台账文件名里的章号 → 不计入',
              f['observed'] == 1, f"observed={f['observed']}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # 反例：真的写了 10 章 → 确实越界（证明上两条不是因为判据空转）
    tmp = tempfile.mkdtemp()
    try:
        calls = [('write_file', json.dumps({
            'path': f'/novels/规则怪谈/chapters/第{i:02d}章.txt', 'content': 'x'}))
                 for i in range(40, 50)]
        j, o, db = build_fixture(tmp, prompt=prompt, response='x', calls=calls)
        res = S.summarize(S.audit(j, o, db))
        f = pick(res, 'chapter_count')
        check('真写 10 章 → 记 10 章且越界',
              f['observed'] == 10 and f['status'] == S.VIO,
              f"observed={f['observed']} status={f['status']}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # 只写了非章节文件 → 0 章（不是 UNKNOWN：有工具调用，证据明确）
    tmp = tempfile.mkdtemp()
    try:
        calls = [('write_file', json.dumps({
            'path': '/home/saber/.hermes/cache/scratch/quote_check.py', 'content': 'x'}))]
        j, o, db = build_fixture(tmp, prompt=prompt, response='x', calls=calls)
        res = S.summarize(S.audit(j, o, db))
        f = pick(res, 'chapter_count')
        check('只写非章节文件 → 0 章（非 UNKNOWN）',
              f['observed'] == 0, f"observed={f['observed']} status={f['status']}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    print('=' * 70)
    print('语义漂移审计器负控')
    print('=' * 70)
    test_pos_neg()
    test_fail_open()
    test_chinese_escape()
    test_url_counting()
    test_unit_ambiguity()
    test_self_report_negation()
    test_empty_and_dupe()
    test_invariants()
    test_real_installation()
    test_chapter_body_caliber()
    test_url_dedup()
    test_chapter_path_only()
    print()
    print('=' * 70)
    print(f'通过 {PASS}  失败 {FAIL}')
    if FAILURES:
        print('\n失败明细:')
        for f in FAILURES:
            print('  -', f)
    print('=' * 70)
    return 0 if FAIL == 0 else 1


if __name__ == '__main__':
    sys.exit(main())
