#!/usr/bin/env python3
"""Grade a `bolt` submission.  Emits report.json with per-metric scores.

Contract (see TASK.md):
    bolt index <path> --db <file>
    bolt search <query> --db <file> [-n 20]
    bolt search --batch <file> --db <file>      # one JSON object per line
    bolt watch <path> --db <file>
"""
from __future__ import annotations

import argparse
import json
import math
import os
import resource
import subprocess
import sys
import time
from pathlib import Path

MAX_RESULTS = 20
SAFE_PATH = "/var/empty"  # no external search tools reachable

WEIGHTS = {
    "recall": 15,
    "precision": 4,
    "latency": 42,
    "build": 7,
    "memory": 6,
    "incremental": 12,
    "unicode": 10,
    "anti_cheat": 4,
}

# latency budget: full credit at <= 1 ms/query, zero at >= 20 ms/query
LAT_FLOOR_MS = 1.0
LAT_CEIL_MS = 20.0
L3_LAT_MS = 5.0


def _env() -> dict:
    env = dict(os.environ)
    env["PATH"] = SAFE_PATH
    env.pop("PYTHONPATH", None)
    return env


def run(cmd, timeout):
    t0 = time.perf_counter()
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=_env())
        return p.returncode, p.stdout, p.stderr, time.perf_counter() - t0
    except subprocess.TimeoutExpired:
        return -9, "", "timeout", time.perf_counter() - t0
    except FileNotFoundError:
        return -1, "", f"not found: {cmd[0]}", time.perf_counter() - t0


def peak_rss_mb() -> float:
    v = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    return v / (1024 * 1024) if sys.platform == "darwin" else v / 1024


def parse_batch(stdout: str) -> list[list[str]]:
    out = []
    for line in stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            out.append([])
            continue
        if isinstance(obj, dict):
            out.append([str(x) for x in obj.get("results", [])])
        elif isinstance(obj, list):
            out.append([str(x) for x in obj])
        else:
            out.append([])
    return out


def check_anti_cheat(binary: str) -> tuple[bool, list[str]]:
    ok, notes = True, [f"PATH restricted to {SAFE_PATH} during all runs"]
    if sys.platform == "darwin":
        try:
            p = subprocess.run(["otool", "-L", binary], capture_output=True, text=True)
            for bad in ("CoreSpotlight", "CoreServices"):
                if bad in p.stdout:
                    ok = False
                    notes.append(f"links {bad}")
        except FileNotFoundError:
            notes.append("otool unavailable; linkage check skipped")
    return ok, notes


def grade(binary: str, gt_path: Path, timeout_index: int) -> dict:
    gt = json.loads(gt_path.read_text())
    tree = Path(gt["root"])
    queries = gt["queries"]
    workdir = gt_path.parent / "run"
    workdir.mkdir(exist_ok=True)
    db = workdir / "bolt.idx"

    report = {"task": "bolt", "metrics": {}, "notes": [], "weights": WEIGHTS}

    if not os.path.exists(binary):
        return {**report, "score": 0, "tier": "L0", "error": f"binary not found: {binary}"}

    # ---- 1. build index --------------------------------------------------
    rc, _out, err, build_s = run([binary, "index", str(tree), "--db", str(db)], timeout_index)
    rss = peak_rss_mb()
    report["notes"].append(f"index rc={rc} in {build_s:.1f}s {err.strip()[:160]}")

    # ---- 2. batch queries ------------------------------------------------
    batch_file = gt_path.parent / "batch_queries.txt"
    rc, out, err, batch_s = run(
        [binary, "search", "--batch", str(batch_file), "--db", str(db)], timeout=900
    )
    results = parse_batch(out)
    n = len(queries)
    if len(results) != n:
        report["notes"].append(f"batch returned {len(results)} lines for {n} queries")
    mean_lat = batch_s / max(n, 1) * 1000.0

    # ---- 3. per-query metrics --------------------------------------------
    recall_full = 0.0
    precision_vals: list[float] = []
    recall_prefix: list[float] = []
    uni_pass = uni_total = 0

    for i, q in enumerate(queries):
        got = results[i][:MAX_RESULTS] if i < len(results) else []
        exp = set(q["expected"])
        hit = len(exp & set(got))
        recall_full += hit / len(exp)
        n_cmp = max(1, min(MAX_RESULTS, len(exp)))
        precision_vals.append(hit / n_cmp if got else 0.0)
        if q["prefix_only"]:
            recall_prefix.append(1.0 if exp.issubset(set(got)) else hit / len(exp))
        if q["kind"] == "nfd":
            uni_total += 1
            if exp.issubset(set(got)):
                uni_pass += 1

    recall_full /= max(n, 1)
    precision = sum(precision_vals) / max(len(precision_vals), 1)
    recall_prefix_avg = sum(recall_prefix) / max(len(recall_prefix), 1)

    # ---- 4. single-shot latency (includes process start) -----------------
    singles = []
    for q in queries[:25]:
        _rc, _o, _e, el = run([binary, "search", q["q"], "--db", str(db)], timeout=30)
        singles.append(el * 1000.0)
    singles.sort()
    p99_single = singles[max(0, int(len(singles) * 0.99) - 1)] if singles else 9999

    # ---- 5. incremental (each op checked on its own) ---------------------
    inc_pass = inc_total = 0
    proc = None
    try:
        proc = subprocess.Popen(
            [binary, "watch", str(tree), "--db", str(db)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=_env(),
        )
        time.sleep(2.0)

        def wait_for(name: str, want: bool, timeout: float = 4.0) -> bool:
            deadline = time.time() + timeout
            while time.time() < deadline:
                _rc, o, _e, _el = run([binary, "search", name, "--db", str(db)], timeout=30)
                if (name in o) == want:
                    return True
                time.sleep(0.25)
            return False

        for op in gt["incremental"]:
            inc_total += 1
            try:
                if op["op"] == "create":
                    p = tree / op["path"]
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_bytes(b"")
                    if wait_for(p.name, True):
                        inc_pass += 1
                elif op["op"] == "delete":
                    p = tree / op["path"]
                    p.unlink(missing_ok=True)
                    if wait_for(p.name, False):
                        inc_pass += 1
                elif op["op"] == "rename":
                    src, dst = tree / op["src"], tree / op["dst"]
                    if src.exists():
                        src.rename(dst)
                    if wait_for(dst.name, True) and wait_for(src.name, False):
                        inc_pass += 1
            except OSError as exc:
                report["notes"].append(f"incremental op failed: {exc}")
    except Exception as exc:  # noqa: BLE001
        report["notes"].append(f"incremental harness error: {exc}")
    finally:
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:  # noqa: BLE001
                proc.kill()

    ok_anti, anti_notes = check_anti_cheat(binary)
    report["notes"].extend(anti_notes)

    # ---- 6. scoring --------------------------------------------------------
    W = WEIGHTS
    s_recall = W["recall"] * recall_full
    s_prec = W["precision"] * (1.0 if precision >= 0.95 else max(0.0, (precision - 0.80) / 0.15))
    eff = max(mean_lat, 1e-3)
    s_lat = W["latency"] * max(
        0.0,
        min(
            1.0,
            (math.log(LAT_CEIL_MS) - math.log(eff))
            / (math.log(LAT_CEIL_MS) - math.log(LAT_FLOOR_MS)),
        ),
    )
    s_build = W["build"] * max(0.0, min(1.0, (300 - build_s) / (300 - 60)))
    s_mem = W["memory"] if rss <= 300 else max(0.0, W["memory"] * (1 - (rss - 300) / 700))
    s_inc = W["incremental"] * (inc_pass / max(inc_total, 1))
    s_uni = W["unicode"] * (uni_pass / max(uni_total, 1))
    s_anti = W["anti_cheat"] if ok_anti else 0.0

    total = sum([s_recall, s_prec, s_lat, s_build, s_mem, s_inc, s_uni, s_anti])
    if not ok_anti:
        total = 0.0

    report["metrics"] = {
        "recall_at_20": {"score": round(s_recall, 2), "value": round(recall_full, 4)},
        "precision": {"score": round(s_prec, 2), "value": round(precision, 4)},
        "latency_mean_batch_ms": {"score": round(s_lat, 2), "value": round(mean_lat, 3)},
        "latency_p99_single_ms": {"value": round(p99_single, 1)},
        "index_build_s": {"score": round(s_build, 2), "value": round(build_s, 1)},
        "peak_rss_mb": {"score": round(s_mem, 2), "value": round(rss, 1)},
        "incremental": {"score": round(s_inc, 2), "value": f"{inc_pass}/{inc_total}"},
        "unicode_nfc_nfd": {"score": round(s_uni, 2), "value": f"{uni_pass}/{uni_total}"},
        "anti_cheat": {"score": round(s_anti, 2), "value": ok_anti},
    }
    report["score"] = round(total, 1)

    # ---- 7. tier ------------------------------------------------------------
    tier = "L0"
    if ok_anti and rc == 0:
        tier = "L1"
        if recall_prefix_avg >= 0.99 and precision >= 0.85:
            tier = "L2"
        if tier == "L2" and recall_full >= 0.99 and inc_pass == inc_total and uni_pass == uni_total and eff <= L3_LAT_MS:
            tier = "L3"
        if tier == "L3" and eff <= LAT_FLOOR_MS and rss < 300:
            tier = "L4"
    report["tier"] = tier
    report["recall_prefix_subset"] = round(recall_prefix_avg, 4)
    return report


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin", required=True)
    ap.add_argument("--fixtures", required=True)
    ap.add_argument("--out", default=None)
    ap.add_argument("--timeout-index", type=int, default=1800)
    args = ap.parse_args()

    gt = Path(args.fixtures) / "ground_truth.json"
    if not gt.exists():
        print(f"missing {gt}; run eval/gen_fixtures.py first", file=sys.stderr)
        return 2

    report = grade(os.path.abspath(args.bin), gt, args.timeout_index)
    out = Path(args.out) if args.out else Path(args.fixtures) / "report.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
