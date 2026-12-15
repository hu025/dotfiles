#!/usr/bin/env python3
"""门禁断言器：把任意"检查脚本"变成 fail-closed 的硬门禁。

解决的问题（2026-12-16 实测）：
  本机小说审计有两个同名脚本，失效方式不同：
    1) 技能版（旧）只打印不返回码 —— 明明报了 P0字数不足，exit 仍是 0。
    2) 传错参数时正则匹配不到章节名 —— 静默扫到 0 章，输出为空，exit 仍是 0。
  两者都会让"看 exit 0 就当通过"的调用方被骗过去。

用法：
  python3 gate_assert.py -- <检查脚本> [参数...]
  python3 gate_assert.py --expect-rows '章' -- <检查脚本> [参数...]
  python3 gate_assert.py --no-fail-pattern 'P0' -- <检查脚本> [参数...]

规则（全部满足才 PASS）：
  - 目标脚本退出码为 0
  - 输出里至少有一行"数据行"（默认以 --expect-rows 指定的标记开头，
    缺省自动取表格首行 + 章节行 + 判定行）
  - 输出里不含任何 fail-pattern（默认 P0 / P1 / FAIL / 需修 / NEEDS FIX / Traceback / ERROR）
  - 目标脚本 exit 0 但输出判定了 FAIL 时，同样 FAIL

透传：FAIL 时本脚本 exit 1，PASS 时 exit 0。
"""
import argparse
import re
import subprocess
import sys

# 注意：不能用 \b —— Python 的 \w 包含中文，"P0字数不足" 里 P0 后面跟汉字时
# \bP0\b 匹配不到。改用「非字母数字 + 非数字」的显式边界。
DEFAULT_FAIL_PATTERNS = [
    r'(?<![A-Za-z0-9])P[01](?![0-9])',   # P0 / P1 标记（前后可为汉字）
    r'(?<![A-Za-z])FAIL(?![A-Za-z])',
    r'需修', r'NEEDS\s*FIX',
    r'Traceback', r'(?<![A-Za-z])ERROR(?![A-Za-z])', r'(?<![A-Za-z])CRITICAL(?![A-Za-z])',
]

# 数据行判定。**表头不算数据行** —— 否则"扫到 0 章"时只剩表头会被误判为有结果。
#   技能版（旧）： "   1     19     2     11    0  然而x1 | P0字数不足(...)"
#   项目版（新）： "=== 第03章.txt" + "  判定: PASS" + "总体: ALL PASS"
DATA_ROW_PATTERNS = [
    r'^\s*\d+\s+\d+\s+\d+',              # 技能版数据行（章号+字数+段落+…）
    r'^===\s*第\d+章',                    # 项目版逐章头
    r'判定[:：]\s*(PASS|需修)',            # 项目版判定行
    r'^\s*总体[:：]',                     # 项目版总结行
]


def looks_like_data_row(line: str) -> bool:
    return any(re.search(p, line) for p in DATA_ROW_PATTERNS)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--expect-rows', action='append', default=[],
                    help='输出里必须出现的标记（可多次）。缺省用自动数据行判定。')
    ap.add_argument('--fail-pattern', action='append', default=[],
                    help='额外的失败模式（正则）。')
    ap.add_argument('--no-fail-pattern', action='append', default=[],
                    help='从默认失败模式里移除某项，例如 --no-fail-pattern P0')
    ap.add_argument('--allow-empty', action='store_true',
                    help='允许输出为空（默认视为 FAIL）')
    ap.add_argument('--print-only', action='store_true',
                    help='只打印结果，不透传目标脚本退出码')
    ap.add_argument('cmd', nargs=argparse.REMAINDER,
                    help='-- 之后是目标命令')
    args = ap.parse_args()

    cmd = args.cmd
    if cmd and cmd[0] == '--':
        cmd = cmd[1:]
    if not cmd:
        print('用法: gate_assert.py -- <检查脚本> [参数...]', file=sys.stderr)
        return 2

    fail_patterns = list(DEFAULT_FAIL_PATTERNS)
    for p in args.no_fail_pattern:
        fail_patterns = [f for f in fail_patterns if f != p]
    fail_patterns += args.fail_pattern

    proc = subprocess.run(cmd, capture_output=True, text=True)
    out = proc.stdout or ''
    err = proc.stderr or ''
    combined = out + err

    reasons = []

    # 1) 目标脚本自身退出码
    if proc.returncode != 0:
        reasons.append(f'目标脚本退出码非零: {proc.returncode}')

    # 2) 输出必须有数据行（挡住"静默扫到 0 章"）
    if args.expect_rows:
        missing = [m for m in args.expect_rows if m not in combined]
        if missing:
            reasons.append(f'输出缺少期望标记: {missing}')
    else:
        rows = [l for l in combined.splitlines() if looks_like_data_row(l)]
        if not rows and not args.allow_empty:
            reasons.append('输出没有任何数据行（可能静默扫到 0 章 / 传错参数）')

    # 3) 输出里不得含失败模式（挡住"报了 P0 但 exit 0"）
    for pat in fail_patterns:
        m = re.search(pat, combined)
        if m:
            line = next((l for l in combined.splitlines() if re.search(pat, l)), '')
            reasons.append(f'输出命中失败模式 /{pat}/: {line.strip()[:160]}')

    if reasons:
        print('=== GATE: FAIL ===')
        for r in reasons:
            print('  ✗ ' + r)
        print('--- 目标脚本输出 ---')
        print(combined.rstrip() or '(空)')
        if not args.print_only:
            return 1
        return 0

    print('=== GATE: PASS ===')
    print(combined.rstrip() if combined.strip() else '(无输出但满足通过条件)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
