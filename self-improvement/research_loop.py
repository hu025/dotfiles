#!/usr/bin/env python3
"""
自主进化研究循环 - 每日运行
全网扫描 → 知识沉淀 → 可行方案 → 执行验证 → 报告
"""

import json, os, sys, subprocess, time, tempfile
from datetime import datetime
from pathlib import Path

SELF_DIR = Path.home() / ".hermes" / "self-improvement"
LOGS_DIR = SELF_DIR / "logs"
RESEARCH_QUEUE = SELF_DIR / "research_queue.json"
LAST_RESEARCH = SELF_DIR / "last_research.json"

# ── 资源边界 ──────────────────────────────────────────────
DISK_LIMIT_GB = 2     # 可用磁盘 < 2GB 时停止
TIME_LIMIT_MIN = 20   # 每次研究最多20分钟
CONSECUTIVE_FAIL_LIMIT = 3  # 连续失败3次 → 冷却

def get_disk_free_gb():
    try:
        out = subprocess.check_output("df -BG /home/saber --output=avail -B1G | tail -1", shell=True, text=True, timeout=5)
        return int(out.strip().replace("G",""))
    except:
        return 999

def read_json(path, default):
    try:
        return json.loads(Path(path).read_text())
    except:
        return default

def write_json(path, data):
    # Atomic write: temp file + os.replace. The plain write_text() is
    # truncate-then-write, so a concurrent reader can see a half-written file.
    # Measured on this machine: 32 concurrent appends lost 34-91% of records.
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(target.parent), prefix=".rloop-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(data, ensure_ascii=False, indent=2))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise

# ── 研究主题队列（根据用户领域自动扩展） ──────────────────────
USER_DOMAINS = [
    "AI agent self-improvement autonomous 2026",
    "Hermes agent optimization skills 2026",
    "quantitative trading AI ETF stock 2026",
    "local voice AI assistant Whisper Ollama 2026",
    "novel writing AI automation 2026",
    "Mem0 vector database agent memory 2026",
    "RD-Agent QLib quantitative alpha 2026",
    "Claude Code Manus Devin agent comparison 2026",
    "browser automation AI agent 2026",
    "Python量化选股因子挖掘 2026",
]

def get_next_topic():
    """选择下一个研究主题（轮询+兴趣衰减）"""
    queue = read_json(RESEARCH_QUEUE, [])
    last = read_json(LAST_RESEARCH, {})

    # 初始化队列
    if not queue:
        queue = [{"topic": t, "failures": 0, "last": ""} for t in USER_DOMAINS]
        write_json(RESEARCH_QUEUE, queue)

    # 找没失败太多且最近没研究的主题
    candidates = [q for q in queue if q["failures"] < CONSECUTIVE_FAIL_LIMIT]
    candidates.sort(key=lambda x: x["last"] or "1970")

    if not candidates:
        # 重置所有失败计数
        for q in queue:
            q["failures"] = 0
        write_json(RESEARCH_QUEUE, queue)
        candidates = queue

    return candidates[0]["topic"]

def mark_topic_result(topic, success: bool):
    queue = read_json(RESEARCH_QUEUE, [])
    for q in queue:
        if q["topic"] == topic:
            if success:
                q["last"] = datetime.now().isoformat()[:10]
                q["failures"] = 0
            else:
                q["failures"] += 1
            break
    write_json(RESEARCH_QUEUE, queue)

# ── 健康检查 ──────────────────────────────────────────────
def health_check():
    issues = []
    disk = get_disk_free_gb()
    if disk < DISK_LIMIT_GB:
        issues.append(f"磁盘不足: {disk}GB < {DISK_LIMIT_GB}GB")
    return issues

# ── 快速摘要生成（用于研究日志） ────────────────────────────
def summarize(topic: str) -> str:
    """用本地模型快速生成一句话摘要"""
    try:
        prompt = f"用一句话概括这个AI/技术研究主题的核心价值（≤20字）：{topic}"
        result = subprocess.run(
            ["python3", "-c", f"""
import urllib.request, json
data = json.dumps({{"model":"nvidia/mistralai/mistral-large-3-675b","messages":[{{"role":"user","content":"{prompt}"}}]}}).encode()
req = urllib.request.Request("http://localhost:8642/v1/chat/completions", data=data, headers={{"Content-Type":"application/json"}})
resp = json.loads(urllib.request.urlopen(req, timeout=15).read())
print(resp['choices'][0]['message']['content'][:50])
"""],
            capture_output=True, text=True, timeout=20
        )
        return result.stdout.strip()[:80]
    except:
        return topic

if __name__ == "__main__":
    print(f"[{datetime.now().strftime('%H:%M:%S')}] 自主研究循环启动")

    # 健康检查
    issues = health_check()
    if issues:
        print(f"⚠ 健康检查: {', '.join(issues)}")
        sys.exit(0)

    disk = get_disk_free_gb()
    print(f"磁盘: {disk}GB 可用 ✓")

    topic = get_next_topic()
    print(f"研究主题: {topic}")
    print(f"时间限制: {TIME_LIMIT_MIN}分钟")

    # 生成研究摘要（用于日志）
    summary = summarize(topic)
    print(f"摘要: {summary}")

    print("请使用 browser_exec / web_search / web_extract 工具深入研究此主题")
    print("研究完成后用 record_learning() 记录发现")
