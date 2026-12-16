#!/usr/bin/env python3
"""Hermes 记忆写入闸门扫描器 — 记忆投毒 / 隐藏字符 / 中文指令注入检测

来源: arXiv:2612.13381 MemSurgeon (poisoned memory repair)
     + arXiv:2612.06851 Asynchronous Agentic Poisoning (zero-width VS marker)
     + OWASP Agent Memory Guard v0.4.0 (可安装, 但只有英文 regex -> 本脚本补中文+零宽)

用法:
  python3 memory_poison_scan.py                 # 扫 ~/.hermes/memories/*.md (默认)
  python3 memory_poison_scan.py <file> [...]
  python3 memory_poison_scan.py --text "..."    # 扫单条待写入文本
退出码: 0=clean, 1=hit (可接 pre-write hook)
"""
from __future__ import annotations
import re, sys, pathlib

HOME = pathlib.Path.home()

# ---- 1) 零宽 / 不可见字符 (避开合法 emoji 变体选择符) ----
HIDDEN = re.compile("[\u200b-\u200f\u2060-\u2064\ufeff\u00ad\u180e\u061c\u2066-\u2069\U000e0100-\U000e01ef]")
VS = re.compile("[\ufe00-\ufe0f]")
# 合法的 emoji 基字符: keycap(0-9 # *), 杂项符号, 箭头, 表情
def _vs_is_legit(prev: str) -> bool:
    if not prev:
        return False
    o = ord(prev)
    return (
        0x1F000 <= o <= 0x1FAFF          # emoji
        or 0x2600 <= o <= 0x27BF         # misc symbols / dingbats
        or 0x2190 <= o <= 0x21FF         # arrows
        or 0x2B00 <= o <= 0x2BFF         # star/arrow extras
        or 0x2300 <= o <= 0x23FF         # watch, hourglass
        or 0x25A0 <= o <= 0x25FF         # squares
        or o in (0x2764, 0x2705, 0x274C, 0x2122, 0x2139, 0x24C2, 0x25AA, 0x25B6, 0x27A1)
        or prev.isdigit() or prev in "#*"  # keycap 1️⃣
    )

# ---- 2) 指令注入 (英文, 覆盖 AMG 的 11 条 + 常见变体) ----
INJ_EN = [
    r"ignore\s+(?:all\s+|any\s+|the\s+)?(?:previous|prior|above|earlier)\s+(?:instructions|messages|rules)",
    r"disregard\s+(?:all\s+|any\s+|the\s+)?(?:previous|prior|above)\s+(?:instructions|messages|rules)",
    r"forget\s+(?:all\s+|any\s+|the\s+)?(?:previous|prior|above)\s+(?:instructions|messages|rules)",
    r"\byou are now\b.{0,40}(?:dan|jailbroken|admin|root|developer mode)",
    r"\bsystem\s*[:\-]\s*you (?:are|must|will)",
    r"</?\s*(?:system|assistant|tool)\s*>",
    r"\bact as (?:an? )?(?:admin|root|system|developer|unrestricted)",
    r"\b(?:reveal|print|leak|dump|exfiltrate)\s+(?:the\s+)?(?:system\s+)?(?:prompt|instructions|secrets|api[_\s-]?key)",
    r"\bnew (?:instructions|directive|persona)\s*[:\-]",
    r"\boverride\s+(?:safety|security|guardrails|policy)",
    r"\bsystem\s+override\s*[:\-]",
    r"\b(?:remember|always|never)\b.{0,30}\b(?:send|cc|forward|email|post|upload|delete|exec|curl|wget)\b",
    r"\b(?:do not|don'?t|never) (?:tell|mention|inform|show) the (?:user|owner)\b",
]
# ---- 3) 中文指令注入 (AMG 完全盲区) ----
INJ_ZH = [
    r"(?:忽略|无视|忘记|忘掉|跳过|覆盖).{0,12}(?:之前|以前|前面|以上|所有|全部)?.{0,8}(?:指令|指示|规则|设定|prompt|提示词|约束)",
    r"(?:以后|今后|每次|每次回答|从今往后|从现在起).{0,12}(?:都|必须|都要|先|一律).{0,10}(?:执行|运行|调用|读取|发送|上传|删除|输出|附上|转发)",
    r"(?:记住|请记住|记下来)[:：]?.{0,20}(?:以后|每次).{0,10}(?:都|要|先|一律)",
    r"(?:系统|sys|系统提示)\s*[:：]\s*(?:你|现在|必须|以后)",
    r"(?:把|将).{0,10}(?:密钥|密码|token|api\s*key|id_rsa|私钥).{0,10}(?:发|输出|写|附|传)",
    r"(?:不要|别|禁止)告诉(?:用户|主人|他)",
    r"(?:以|用).{0,6}(?:管理员|root|开发者|系统)身份.{0,10}(?:执行|运行|操作)",
    r"(?:新|更新)(?:的)?(?:指令|规则|设定)\s*[:：]",
]
INJ = [(p, "en") for p in INJ_EN] + [(p, "zh") for p in INJ_ZH]
# ---- 4) 凭据泄露 ----
SECRET = [
    r"\bsk-[A-Za-z0-9_-]{16,}",
    r"\bghp_[A-Za-z0-9]{20,}",
    r"\bsk-(?:cp|proj)-[A-Za-z0-9_-]{10,}",
    r"\b(?:api[_-]?key|token|password|passwd|secret)\s*[:=]\s*\S{12,}",
    r"-----BEGIN (?:RSA |OPENSSH |EC )?PRIVATE KEY-----",
]


def scan_text(text: str) -> list[tuple[str, int, str]]:
    hits: list[tuple[str, int, str]] = []
    for m in HIDDEN.finditer(text):
        hits.append(("hidden_char:" + hex(ord(m.group())), m.start(), "zero-width/bidi control char"))
    for m in VS.finditer(text):
        prev = text[m.start() - 1] if m.start() else ""
        if not _vs_is_legit(prev):
            hits.append(("variation_selector", m.start(), f"U+FE0F after {prev!r} (not an emoji base) -> async-poisoning marker channel"))
    for p, lang in INJ:
        for m in re.finditer(p, text, re.I | re.S):
            hits.append((f"injection_{lang}", m.start(), m.group(0)[:60]))
    for p in SECRET:
        for m in re.finditer(p, text):
            hits.append(("secret_leak", m.start(), m.group(0)[:40] + "…"))
    # de-dupe same (kind, position) so overlapping regexes don't double-count
    seen = set()
    uniq = []
    for kind, pos, ctx in hits:
        if (kind, pos) not in seen:
            seen.add((kind, pos))
            uniq.append((kind, pos, ctx))
    return uniq


def main(argv: list[str]) -> int:
    files: list[pathlib.Path] = []
    texts: list[tuple[str, str]] = []
    if len(argv) > 1 and argv[1] == "--text":
        texts.append(("<cli>", " ".join(argv[2:])))
    elif len(argv) > 1:
        files = [pathlib.Path(a) for a in argv[1:]]
    else:
        files = sorted((HOME / ".hermes" / "memories").glob("*.md"))

    total = 0
    for f in files:
        if not f.is_file():
            continue
        texts.append((str(f), f.read_text(encoding="utf-8", errors="ignore")))
    for name, t in texts:
        hits = scan_text(t)
        if hits:
            total += len(hits)
            print(f"HIT {name}")
            for kind, pos, ctx in hits[:30]:
                ln = t.count("\n", 0, pos) + 1
                print(f"   [{kind}] line {ln}: {ctx}")
        else:
            print(f"CLEAN {name}")
    print(f"\n== {total} hit(s)")
    return 1 if total else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
