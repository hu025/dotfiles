#!/usr/bin/env python3
"""章节结构体检：重复段落 / 字数 / em dash / 禁用词 / 倒计时序列

用法:
    python3 chapter_structure_audit.py <chapters_dir> [起始章] [结束章]

例:
    python3 chapter_structure_audit.py ~/.hermes/novels/小说/某书/chapters 114 130

输出每章一行摘要 + 重复段明细 + 全局倒计时序列。
"""
import os
import re
import sys
from collections import Counter

BAN = [
    '与此同时', '值得一提', '总而言之', '不难看出', '显而易见', '换句话说',
    '此时此刻', '喃喃', '勾起', '眼中闪过', '不禁', '忍不住', '仿佛', '宛如',
    '一丝', '一抹', '淡淡', '深入', '彰显', '不可或缺', '日益', '显著', '逐步',
    '极为', '极其', '尤为', '相当', '颇为', '而言', '确保', '旨在', '有助于',
    '得以', '随着', '然而', '尽管如此', '在这一刻', '不得不说', '值得注意的是',
    '从这个角度来看', '正因如此', '正是在这种背景下', '最后', '再次', '闪烁',
    '戛然而止',
]


def extract_body(raw):
    """去标题行、截掉元数据区、去掉 markdown 引用块，拼回所有正文段。"""
    body = raw.split('> **爽点**')[0]
    body = body.split('（本章完）')[0].split('**（本章完）**')[0]
    body = re.sub(r'^>.*$', '', body, flags=re.M)
    # 章节文件里的 '---' 是分节符，不是截断标记 —— 所有段的正文都要保留
    return '\n'.join(l for l in body.split('\n') if l.strip() != '---')


def segments(text):
    return [s.strip() for s in re.split(r'\n\s*\n', text) if s.strip()]


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 1
    base = sys.argv[1]
    lo = int(sys.argv[2]) if len(sys.argv) > 2 else 1
    hi = int(sys.argv[3]) if len(sys.argv) > 3 else 9999

    files = {}
    for f in os.listdir(base):
        m = re.search(r'第(\d+)章', f)
        if m:
            files[int(m.group(1))] = os.path.join(base, f)

    countdown_seq = []
    print(f'{"章":>4} {"字数":>6} {"段落":>5} {"最长段":>6} {"em":>4}  禁用词 / 倒计时')
    for n in sorted(files):
        if not (lo <= n <= hi):
            continue
        raw = open(files[n], encoding='utf-8').read()
        body = extract_body(raw)
        segs = segments(body)
        lens = [len(re.sub(r'\s', '', s)) for s in segs]
        chars = len(re.sub(r'\s', '', body))
        em = raw.count('\u2014') + raw.count('\u2013')

        hits = []
        for w in BAN:
            c = body.count(w)
            if c:
                hits.append(f'{w}x{c}')
        cd = re.findall(r'剩余([\d.]+)\s*(小时|天|分钟)', raw)
        if cd:
            countdown_seq.append((n, cd[-1]))

        flags = []
        # P0: 重复段
        cnt = Counter(s for s in segs if len(s) > 30)
        rep = [(s[:50], c) for s, c in cnt.items() if c > 1]
        adj = [i for i in range(len(segs) - 1)
               if len(segs[i]) > 20 and segs[i] == segs[i + 1]]
        if rep or adj:
            flags.append(f'P0重复段({len(rep)}类/{len(adj)}相邻)')
        # 字数越界
        if chars < 2500:
            flags.append(f'P0字数不足({chars}<2500)')
        if chars > 3600:
            flags.append(f'⚠字数偏高({chars})')
        # 非中文字符残留（英文单词混进正文）
        latin = re.findall(r'[A-Za-z]{3,}', body)
        if latin:
            flags.append(f'P1英文残留{set(latin)}')

        print(f'{n:>4} {chars:>6} {len(segs):>5} {max(lens) if lens else 0:>6} {em:>4}  '
              f'{" ".join(hits) if hits else "-"} | {" ".join(flags)}')

        if rep:
            print(f'      ⚠️ 重复长段:')
            for s, c in rep:
                print(f'         x{c}  {s}...')
        if adj:
            print(f'      ⚠️ 相邻完全重复段 idx: {adj}')

    print('\n=== 倒计时序列（必须单调递减） ===')
    for n, cd in countdown_seq:
        print(f'  第{n}章: {cd[0]}{cd[1]}')

    # ★ fail-closed：有任何 P0/P1 标记都必须 exit 非零。
    #   2026-12-16 实测坑：本脚本原先只打印不改退出码，main() 有结果时返回
    #   None → sys.exit(None) → exit 0。于是调用方"看 exit 0 就当通过"会被骗：
    #   输出里明明写着「P0字数不足(19<2500)」，退出码却是 0。
    #   同理，文件名匹配不到「第(\d+)章」时会静默扫到 0 章，输出只有表头，
    #   同样 exit 0 —— 两种失效模式对调用方完全不可见。
    #   现在统一用失败标记计数，任一命中就 exit 1。
    failures = []
    for n in sorted(files):
        if not (lo <= n <= hi):
            continue
        raw = open(files[n], encoding='utf-8').read()
        body = extract_body(raw)
        segs = segments(body)
        lens = [len(re.sub(r'\s', '', s)) for s in segs]
        chars = len(re.sub(r'\s', '', body))
        em = raw.count('—') + raw.count('–')
        cnt = Counter(s for s in segs if len(s) > 30)
        rep = [(s[:50], c) for s, c in cnt.items() if c > 1]
        adj = [i for i in range(len(segs) - 1)
               if len(segs[i]) > 20 and segs[i] == segs[i + 1]]
        latin = re.findall(r'[A-Za-z]{3,}', body)
        hits = [w for w in BAN if body.count(w)]
        if rep or adj:
            failures.append(f'第{n}章: 重复段')
        if chars < 2500:
            failures.append(f'第{n}章: 字数不足({chars}<2500)')
        if chars > 3600:
            failures.append(f'第{n}章: 字数偏高({chars}>3600)')
        if em:
            failures.append(f'第{n}章: em dash={em}')
        if latin:
            failures.append(f'第{n}章: 英文残留{sorted(set(latin))}')
        if hits:
            failures.append(f'第{n}章: 禁用词{hits}')

    # 扫到 0 章 = 参数传错或目录里没有匹配「第NN章」的文件，同样 fail-closed
    scanned = [n for n in sorted(files) if lo <= n <= hi]
    if not scanned:
        failures.append(f'扫到 0 章（区间 {lo}-{hi} 内无匹配「第NN章」的文件——'
                        f'可能是传错参数/目录/文件名格式不对）')

    if failures:
        print('\n=== 体检结论: NEEDS FIX ===')
        for f in failures:
            print(f'  ✗ {f}')
        return 1
    print('\n=== 体检结论: ALL PASS ===')
    return 0


if __name__ == '__main__':
    sys.exit(main())
