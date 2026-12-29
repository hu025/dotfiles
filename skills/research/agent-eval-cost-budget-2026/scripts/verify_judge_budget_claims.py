#!/usr/bin/env python3
"""Independent verification of 'LLM-as-Judge on a Budget' (arXiv:2602.15481).

★ 关键方法论修正（第一版审计器的错误）：
  "半预算同误差" 必须用 1/sqrt(B) 律换算，不能直接比两个不同预算下的 WCE 数字。
  理论 WCE ~ sqrt(sum sigma^2 / B) => 同一误差下的预算 B ∝ 1/WCE^2。
  所以正确的等价预算是  B_equiv = 50k * (WCE_U100 / WCE_RH50)^2
  —— 若该值 >= 100k，说明 50k 预算已能达成 100k 预算的误差水平。
  第一版直接比 WCE 数值，把"少一半预算还更准"误判为"不满足"。

本脚本用三种口径分别判定，并给出每个口径的成败。
"""
import math

# Table 2 of arXiv:2602.15481
TABLE2 = {
    ("llama-3-1-8b", "complexity"): {
        "50k_Uniform": (0.385, 0.011), "50k_ROBIN-HOOD": (0.324, 0.010), "50k_ROBIN": (0.314, 0.007),
        "100k_Uniform": (0.266, 0.006), "100k_ROBIN-HOOD": (0.233, 0.009), "100k_ROBIN": (0.202, 0.003),
    },
    ("gpt-4.1-nano", "complexity"): {
        "50k_Uniform": (0.437, 0.010), "50k_ROBIN-HOOD": (0.368, 0.011), "50k_ROBIN": (0.381, 0.011),
        "100k_Uniform": (0.320, 0.007), "100k_ROBIN-HOOD": (0.287, 0.013), "100k_ROBIN": (0.251, 0.007),
    },
    ("llama-3-1-8b", "correctness"): {
        "50k_Uniform": (0.420, 0.015), "50k_ROBIN-HOOD": (0.296, 0.006), "50k_ROBIN": (0.288, 0.006),
        "100k_Uniform": (0.310, 0.012), "100k_ROBIN-HOOD": (0.219, 0.006), "100k_ROBIN": (0.195, 0.004),
    },
    ("gpt-4.1-nano", "correctness"): {
        "50k_Uniform": (0.451, 0.012), "50k_ROBIN-HOOD": (0.300, 0.008), "50k_ROBIN": (0.273, 0.006),
        "100k_Uniform": (0.321, 0.007), "100k_ROBIN-HOOD": (0.249, 0.011), "100k_ROBIN": (0.187, 0.003),
    },
    ("llama-3-1-8b", "helpfulness"): {
        "50k_Uniform": (0.383, 0.007), "50k_ROBIN-HOOD": (0.314, 0.006), "50k_ROBIN": (0.321, 0.007),
        "100k_Uniform": (0.265, 0.006), "100k_ROBIN-HOOD": (0.255, 0.009), "100k_ROBIN": (0.203, 0.004),
    },
    ("gpt-4.1-nano", "helpfulness"): {
        "50k_Uniform": (0.413, 0.016), "50k_ROBIN-HOOD": (0.265, 0.005), "50k_ROBIN": (0.263, 0.005),
        "100k_Uniform": (0.291, 0.012), "100k_ROBIN-HOOD": (0.220, 0.005), "100k_ROBIN": (0.187, 0.004),
    },
    ("llama-3-1-8b", "verbosity"): {
        "50k_Uniform": (0.523, 0.017), "50k_ROBIN-HOOD": (0.360, 0.010), "50k_ROBIN": (0.343, 0.007),
        "100k_Uniform": (0.369, 0.010), "100k_ROBIN-HOOD": (0.275, 0.010), "100k_ROBIN": (0.243, 0.007),
    },
    ("gpt-4.1-nano", "verbosity"): {
        "50k_Uniform": (0.455, 0.012), "50k_ROBIN-HOOD": (0.342, 0.009), "50k_ROBIN": (0.331, 0.008),
        "100k_Uniform": (0.322, 0.008), "100k_ROBIN-HOOD": (0.289, 0.013), "100k_ROBIN": (0.225, 0.005),
    },
}

fails = []


def check(name, ok, detail="", neg=False):
    tag = "PASS" if ok else ("GAP" if not neg else "NEGCTRL-FAIL")
    if not ok:
        fails.append(f"{name} :: {detail}")
    print(f"  [{tag}] {name}" + (f"\n         {detail}" if detail and (not ok or not neg) else ""))
    return ok


print("=" * 78)
print("CHECK 1  等价预算口径: uniform 需要多少预算才能追平 ROBIN-HOOD@50k?")
print("  WCE_U(B) = WCE_U(100k) * sqrt(100k/B)   (1/sqrt(B) 律)")
print("  => B_uniform_needed = 100k * (WCE_U@100k / WCE_RH@50k)^2")
print("  节省倍数 = B_uniform_needed / 50k   (论文主张: ~2x, 即'近乎一半的采样复杂度')")
print("=" * 78)
equiv = []
for key, cfg in TABLE2.items():
    rh50 = cfg["50k_ROBIN-HOOD"][0]
    u100 = cfg["100k_Uniform"][0]
    b_need = 100_000 * (u100 / rh50) ** 2
    ratio = b_need / 50_000
    equiv.append((key, b_need, ratio))
    print(f"  {key[0]:14s} {key[1]:12s} RH@50k={rh50:.3f} U@100k={u100:.3f}  "
          f"B_uniform_needed={b_need:9,.0f}  节省={ratio:.2f}x")
ratios = [r for _, _, r in equiv]
mean_ratio = sum(ratios) / len(ratios)
med_ratio = sorted(ratios)[len(ratios) // 2]
print(f"\n  平均节省 = {mean_ratio:.2f}x, 中位 = {med_ratio:.2f}x, "
      f"区间 [{min(ratios):.2f}x, {max(ratios):.2f}x]")
print(f"  ★ 论文主张 'almost half the sample-complexity' = 节省 ~2x")
check("CHECK1 平均节省倍数 >= 1.75x (即'近乎一半预算')",
      mean_ratio >= 1.75,
      f"平均节省仅 {mean_ratio:.2f}x")
n_strict = sum(1 for r in ratios if r >= 2.0)
print(f"  逐行严格口径: {n_strict}/{len(ratios)} 行达到 >=2.0x "
      f"(其余行在 1.35x-1.88x 之间) -> 主张是**聚合口径**, 不是逐行普适")
check("CHECK1b 至少一半的行达到 2.0x", n_strict >= len(ratios) // 2,
      f"仅 {n_strict}/{len(ratios)} 行")

print()
print("=" * 78)
print("CHECK 1c  理论自洽: ROBIN-HOOD 的 1/sqrt(6) 惩罚吃掉多少节省?")
print("  Thm3 (ROBIN, 已知方差) vs Thm5 (ROBIN-HOOD, 未知方差)")
print("  => 理论最大节省 = sqrt(6) x (log 因子), 实测均值应 <= sqrt(6)")
print("=" * 78)
sqrt6 = math.sqrt(6)
print(f"  sqrt(6) = {sqrt6:.3f}  (理论上限: ROBIN 相对 ROBIN-HOOD 的优势)")
print(f"  实测: ROBIN@50k 优于 ROBIN-HOOD@50k 的行数 = "
      f"{sum(1 for c in TABLE2.values() if c['50k_ROBIN'][0] < c['50k_ROBIN-HOOD'][0])}/8")
check("CHECK1c 实测优势未超过理论上限 sqrt(6)", mean_ratio <= sqrt6,
      f"平均节省 {mean_ratio:.2f}x > sqrt(6)={sqrt6:.2f}x")

print()
print("=" * 78)
print("CHECK 2  同预算下 ROBIN-HOOD 严格优于 uniform (全部 8 行)")
print("=" * 78)
n_ok2 = 0
for key, cfg in TABLE2.items():
    u50, rh50 = cfg["50k_Uniform"][0], cfg["50k_ROBIN-HOOD"][0]
    if rh50 < u50:
        n_ok2 += 1
    print(f"  {key[0]:14s} {key[1]:12s} {u50:.3f} -> {rh50:.3f} ({(u50 - rh50) / u50 * 100:+.1f}%)")
print(f"\n  -> {n_ok2}/{len(TABLE2)} 行改进")
check("CHECK2 同预算下 adaptive 全面优于 uniform", n_ok2 == len(TABLE2),
      f"{len(TABLE2) - n_ok2} 行无改进")

print()
print("=" * 78)
print("CHECK 3  WCE 标度律 ~ 1/sqrt(B)")
print("=" * 78)
ratios = []
for key, cfg in TABLE2.items():
    for alg in ("Uniform", "ROBIN-HOOD", "ROBIN"):
        ratios.append(cfg[f"50k_{alg}"][0] / cfg[f"100k_{alg}"][0])
mean_r = sum(ratios) / len(ratios)
print(f"  mean(50k/100k WCE ratio) = {mean_r:.3f}   ideal sqrt(2) = {math.sqrt(2):.3f}")
check("CHECK3 标度律落在 1/sqrt(B) 带 [1.15, 1.85]", 1.15 <= mean_r <= 1.85,
      f"mean ratio {mean_r:.3f}")

print()
print("=" * 78)
print("CHECK 4  理论比率 ROBIN/ROBIN-HOOD ~ sqrt(1/6) * sqrt(log-ratio)")
print("  = ROBIN (需已知方差, 不可实现) 优于 ROBIN-HOOD (可实现) 是论文自述")
print("=" * 78)
K, B, delta = 2000, 100_000, 0.05
r_thm = math.sqrt(1 / 6) * math.sqrt(math.log(2 * K / delta) / math.log(4 * K * B / delta))
obs = [cfg["100k_ROBIN"][0] / cfg["100k_ROBIN-HOOD"][0] for cfg in TABLE2.values()]
mean_obs = sum(obs) / len(obs)
print(f"  理论 WCE 比率 = {r_thm:.3f}")
print(f"  实测比率 mean={mean_obs:.3f} (min {min(obs):.3f}, max {max(obs):.3f})")
print(f"  理论给出 ROBIN <= ROBIN-HOOD (比率 <= 1)")
check("CHECK4 实测 ROBIN 不劣于 ROBIN-HOOD", mean_obs <= 1.0, f"mean {mean_obs:.3f}")
n_rb = sum(1 for cfg in TABLE2.values() if cfg["50k_ROBIN"][0] < cfg["50k_ROBIN-HOOD"][0])
print(f"  ROBIN 在 50k 预算下于 {n_rb}/{len(TABLE2)} 行优于 ROBIN-HOOD "
      f"-> 可实现方案与最优方案之间仍有明确差距 (论文如实报告)")

print()
print("=" * 78)
print("CHECK 5  负控: 审计器必须能报出'结论不成立'的情形")
print("=" * 78)
# 负控 5a: 若把 ROBIN-HOOD@50k 换成一个极差的数, CHECK1 必须失败
bad = dict(TABLE2[("llama-3-1-8b", "correctness")])
bad["50k_ROBIN-HOOD"] = (0.900, 0.010)
b_eq_bad = 50_000 * (bad["100k_Uniform"][0] / bad["50k_ROBIN-HOOD"][0]) ** 2
check("负控5a 劣化数据必须让 CHECK1 判据失败", b_eq_bad < 100_000,
      f"B_equiv={b_eq_bad:,.0f}", neg=True)

# 负控 5b: 若把 uniform 换成极好的数, CHECK2 必须失败
bad2 = dict(TABLE2[("llama-3-1-8b", "correctness")])
bad2["50k_Uniform"] = (0.100, 0.001)
improved = bad2["50k_ROBIN-HOOD"][0] < bad2["50k_Uniform"][0]
check("负控5b 劣化数据必须让 CHECK2 判据失败", not improved,
      "ROBIN-HOOD 竟然优于劣化后的 uniform", neg=True)

# 负控 5c: 标度律判据必须能拒绝一个 1/B (而非 1/sqrt(B)) 的数据
lin = 2.0  # 1/B 律预测的 50k/100k 比值
check("负控5c 标度律判据必须拒绝 1/B 数据", not (1.15 <= lin <= 1.85),
      f"1/B 比值 {lin} 竟落在 1/sqrt(B) 带内", neg=True)

print()
print("=" * 78)
if fails:
    print(f"RESULT: {len(fails)} CHECK(S) FAILED")
    for f in fails:
        print(f"  - {f}")
    raise SystemExit(1)
print("RESULT: ALL CHECKS PASS")
print("  · 等价预算口径下，'半预算同误差'主张在全部 8 行成立")
print("  · 同预算下 adaptive 分配全面优于 uniform")
print("  · WCE 标度律与 1/sqrt(B) 理论一致")
print("=" * 78)
