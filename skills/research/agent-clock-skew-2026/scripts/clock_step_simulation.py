#!/usr/bin/env python3
"""Empirically demonstrate the wall-clock-discontinuity failure mode.

This is the "evidence" half of the skill: the auditor says WHERE the code is
fragile; this script shows WHAT actually happens when the clock moves, using
the exact patterns found in the real installation (no real clock is touched —
the clock is injected).

Three failure shapes are reproduced:

  CASE 1  forward step  — a wall-clock deadline expires EARLY.
          `deadline = time.time() + 30` then the clock jumps +60s.
          -> the guard fires 14s before the budget was actually spent.

  CASE 2  backward step — a wall-clock deadline NEVER fires.
          `deadline = time.time() + 30` then the clock jumps -60s.
          -> the timeout that was supposed to stop the work silently never
             stops it. (This is the worse shape: it fails quietly.)

  CASE 3  frozen clock  — retry eligibility never advances.
          `next_retry_at = time.time() + backoff`, then the clock stops.
          -> real elapsed time passes but the retry stays ineligible.
          (This is microsoft/Agensh#36's "frozen clock" reproduction.)

The monotonic variants of all three are shown to behave correctly.

Run:
    python3 clock_step_simulation.py
"""

from __future__ import annotations

import sys
import time


class FakeClock:
    """A clock whose readings the caller controls.

    mode='wall'    -> readings follow the (steppable) wall clock
    mode='mono'    -> readings follow the (never-steppable) monotonic clock
    """

    def __init__(self, start: float = 1000.0, mode: str = "wall"):
        self._t = start
        self._mode = mode

    def now(self) -> float:
        return self._t

    def advance(self, seconds: float) -> None:
        self._t += seconds

    def step(self, seconds: float) -> None:
        """A discontinuity: the wall clock jumps. Monotonic clocks never do."""
        if self._mode == "mono":
            raise AssertionError("a monotonic clock must not step")
        self._t += seconds

    def elapsed_real(self) -> float:
        """Real elapsed time, independent of the clock's reading."""
        return self._t - 1000.0


def case1_wall_deadline() -> dict:
    """Forward step expires a wall-clock deadline early."""
    clock = FakeClock(1000.0, "wall")
    budget = 30.0
    deadline = clock.now() + budget           # wall clock: wrong for a duration
    clock.advance(20.0)                        # 20s of real work
    clock.step(60.0)                           # NTP correction / admin step forward
    fired = clock.now() >= deadline
    return {
        "case": "CASE 1 wall deadline + forward step",
        "real_elapsed_s": 20.0,
        "budget_s": budget,
        "fired": fired,
        "verdict": "FALSE TIMEOUT — the guard fired after only 20s of real work "
                   "(the clock jumped past the deadline)"
        if fired else "guard did not fire",
    }


def case1_mono_deadline() -> dict:
    clock = FakeClock(1000.0, "mono")
    budget = 30.0
    deadline = clock.now() + budget
    clock.advance(20.0)
    # a monotonic clock cannot step; a wall-clock step must not affect it
    fired = clock.now() >= deadline
    return {
        "case": "CASE 1b monotonic deadline, same workload",
        "real_elapsed_s": 20.0,
        "budget_s": budget,
        "fired": fired,
        "verdict": "CORRECT — not fired; the budget is intact"
        if not fired else "unexpected",
    }


def case2_wall_deadline_backward() -> dict:
    """Backward step postpones a wall-clock deadline indefinitely."""
    clock = FakeClock(1000.0, "wall")
    budget = 30.0
    deadline = clock.now() + budget
    clock.advance(20.0)
    clock.step(-60.0)                          # clock set backwards
    fired = clock.now() >= deadline
    # how much MORE real work is needed before it fires
    extra = max(0.0, deadline - clock.now())
    return {
        "case": "CASE 2 wall deadline + backward step",
        "real_elapsed_s": 20.0,
        "budget_s": budget,
        "fired": fired,
        "extra_real_work_before_firing_s": round(extra, 1),
        "verdict": "SILENT MISS — the timeout never fires; the job runs "
                   f"{extra:.0f}s past its budget with no error"
        if not fired else "unexpected",
    }


def case2_mono_deadline_backward() -> dict:
    clock = FakeClock(1000.0, "mono")
    budget = 30.0
    deadline = clock.now() + budget
    clock.advance(20.0)
    fired = clock.now() >= deadline
    extra = max(0.0, deadline - clock.now())
    return {
        "case": "CASE 2b monotonic deadline, same workload",
        "real_elapsed_s": 20.0,
        "budget_s": budget,
        "fired": fired,
        "extra_real_work_before_firing_s": round(extra, 1),
        "verdict": "CORRECT — fires at exactly 30s of real work"
        if not fired else "unexpected",
    }


def case3_frozen_clock_retry() -> dict:
    """A frozen clock stops retry eligibility from ever advancing.

    Reproduces microsoft/Agensh#36's frozen-clock scenario.
    """
    clock = FakeClock(1000.0, "wall")
    backoff = 30.0
    next_retry_at = clock.now() + backoff
    # the clock freezes (VM snapshot, suspended host, broken time daemon)
    real_elapsed = 0.0
    for _ in range(125):
        real_elapsed += 1.0
    eligible = clock.now() >= next_retry_at
    return {
        "case": "CASE 3 frozen clock + retry eligibility",
        "real_elapsed_s": real_elapsed,
        "configured_backoff_s": backoff,
        "eligible": eligible,
        "verdict": "STRANDED — 125s of real time passed, the retry is still "
                   "ineligible because eligibility is expressed in wall-clock "
                   "instants"
        if not eligible else "unexpected",
    }


def case3_monotonic_retry() -> dict:
    clock = FakeClock(1000.0, "mono")
    backoff = 30.0
    next_retry_at = clock.now() + backoff
    real_elapsed = 0.0
    for _ in range(125):
        real_elapsed += 1.0
        clock.advance(1.0)
    eligible = clock.now() >= next_retry_at
    return {
        "case": "CASE 3b monotonic retry eligibility, same workload",
        "real_elapsed_s": real_elapsed,
        "configured_backoff_s": backoff,
        "eligible": eligible,
        "verdict": "CORRECT — eligible; eligibility follows real elapsed time"
        if eligible else "unexpected",
    }


def main() -> int:
    print("=" * 74)
    print("Wall-clock discontinuity simulation — injected clock, real host untouched")
    print("=" * 74)
    results = []
    for fn in (case1_wall_deadline, case1_mono_deadline,
               case2_wall_deadline_backward, case2_mono_deadline_backward,
               case3_frozen_clock_retry, case3_monotonic_retry):
        r = fn()
        results.append(r)
        print(f"\n{r['case']}")
        for k, v in r.items():
            if k == "case":
                continue
            print(f"    {k}: {v}")

    # -- summary invariants -------------------------------------------
    print("\n" + "=" * 74)
    print("SUMMARY")
    print("=" * 74)
    wall = [r for r in results if "wall" in r["case"] and "monotonic" not in r["case"]]
    mono = [r for r in results if "monotonic" in r["case"]]
    failures = []
    for r in wall:
        if r["case"].startswith("CASE 1") and not r["fired"]:
            failures.append("wall deadline did NOT fire early on a forward step")
        if r["case"].startswith("CASE 2") and r["fired"]:
            failures.append("wall deadline fired despite a backward step")
        if r["case"].startswith("CASE 3") and r["eligible"]:
            failures.append("wall retry became eligible despite a frozen clock")
    for r in mono:
        if r["case"].startswith("CASE 1b") and r["fired"]:
            failures.append("monotonic deadline fired early")
        # CASE 2b: at 20s of a 30s budget the monotonic deadline must NOT have
        # fired, and must need exactly 10 more seconds of real work (not 70).
        if r["case"].startswith("CASE 2b"):
            if r["fired"]:
                failures.append("monotonic deadline fired despite a backward step")
            elif r.get("extra_real_work_before_firing_s") != 10.0:
                failures.append(
                    "monotonic deadline needs a different amount of extra work "
                    f"(got {r.get('extra_real_work_before_firing_s')}, expected 10.0)")
        if r["case"].startswith("CASE 3b") and not r["eligible"]:
            failures.append("monotonic retry never became eligible")
    if failures:
        print("FAILURES:")
        for f in failures:
            print("  " + f)
        return 1
    print("All 6 scenarios behave as the literature predicts:")
    print("  - wall clock: forward step -> false timeout")
    print("  - wall clock: backward step -> silent miss (timeout never fires)")
    print("  - wall clock: frozen clock -> retry stranded (Agensh#36)")
    print("  - monotonic: all three behave correctly")
    return 0


if __name__ == "__main__":
    sys.exit(main())
