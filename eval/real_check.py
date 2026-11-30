#!/usr/bin/env python3
"""Run `bolt` against REAL files on this machine instead of synthetic fixtures.

Picks N random files from --root, derives a query from each one's filename,
then checks whether the tool can find that exact file in its top results.

    python3 eval/real_check.py --bin ./target/release/bolt --root "$HOME" --samples 100

This is a sanity check on real data, not a substitute for grade.py:
it measures findability + latency, but not incremental / unicode / noise.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import resource
import subprocess
import sys
import time
import unicodedata
from pathlib import Path

SKIP = {".git", "node_modules", ".Trash", ".DS_Store", "Library", ".cache", ".npm",
        ".venv", "__pycache__", ".dshhome", ".uvcache", ".uvpy"}
SAFE_PATH = "/var/empty"


def norm(s: str) -> str:
    return unicodedata.normalize("NFC", s).casefold()


def walk(root: Path, cap: int) -> list[str]:
    out: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [d for d in dirnames if d not in SKIP]
        for f in filenames:
            out.append(os.path.join(dirpath, f))
            if len(out) >= cap:
                return out
    return out


def make_query(name: str) -> str:
    """Derive a query a human would plausibly type for this file."""
    stem = Path(name).stem
    q = norm(stem)
    if len(q) < 3:
        q = norm(name)
    return q[:40]


def _env() -> dict:
    env = dict(os.environ)
    env["PATH"] = SAFE_PATH
    env.pop("PYTHONPATH", None)
    return env


def run(cmd, timeout):
    t0 = time.perf_counter()
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=_env())
    return p.returncode, p.stdout, p.stderr, time.perf_counter() - t0


def peak_rss_mb() -> float:
    v = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    return v / (1024 * 1024) if sys.platform == "darwin" else v / 1024


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin", required=True)
    ap.add_argument("--root", default=str(Path.home()))
    ap.add_argument("--samples", type=int, default=100)
    ap.add_argument("--cap", type=int, default=600_000)
    ap.add_argument("--db", default="/tmp/bolt-real.idx")
    ap.add_argument("--seed", type=int, default=20261130)
    ap.add_argument("--depth", type=int, default=200, help="results requested per query")
    ap.add_argument("--reuse-db", action="store_true", help="skip index if the db already exists")
    ap.add_argument("--batch-file", default="/tmp/bolt-real-queries.txt")
    args = ap.parse_args()

    root = Path(args.root).expanduser().resolve()
    t0 = time.time()
    files = walk(root, args.cap)
    print(f"walked {len(files):,} files under {root} in {time.time() - t0:.1f}s")

    from collections import Counter
    # count by STEM, not basename: the query is the stem, so what matters is
    # how many files that query returns, not how many share the exact filename
    stem_counts = Counter(norm(Path(f).stem) for f in files)
    cand = [f for f in files if len(Path(f).stem) >= 3 and stem_counts[norm(Path(f).stem)] <= 20]
    print(f"{len(cand):,} distinctive files (their stem matches <= 20 files)")
    random.seed(args.seed)
    picks = random.sample(cand, min(args.samples, len(cand)))
    queries = [make_query(os.path.basename(p)) for p in picks]

    batch = Path(args.batch_file)
    batch.write_text("\n".join(queries) + "\n")
    print(f"sampled {len(picks)} real files, e.g. {[os.path.basename(p) for p in picks[:5]]}")

    db = Path(args.db)
    if args.reuse_db and db.exists():
        build_s = 0.0
        rc, err = 0, ""
        print(f"reusing existing index {db}")
    else:
        if db.exists():
            db.unlink()
        rc, _o, err, build_s = run([args.bin, "index", str(root), "--db", str(db)], timeout=3600)
    rss = peak_rss_mb()
    print(f"index rc={rc} {build_s:.1f}s peak_rss={rss:.0f}MB {err.strip()[:200]}")
    if rc != 0:
        return 2
    size_mb = db.stat().st_size / 1024 / 1024 if db.exists() else 0
    print(f"index file: {size_mb:.1f}MB")

    rc, out, err, batch_s = run(
        [args.bin, "search", "--batch", str(batch), "--db", str(db), "-n", str(args.depth)],
        timeout=1800,
    )
    if rc != 0:
        print(f"batch search failed rc={rc}: {err.strip()[:300]}")
        return 3
    mean_ms = batch_s / max(len(picks), 1) * 1000

    lines = [l for l in out.splitlines() if l.strip()]
    hits = hits1 = 0
    ranks: list[int | None] = []
    misses: list[tuple[str, str, int | None]] = []
    for i, (path, q) in enumerate(zip(picks, queries)):
        try:
            obj = json.loads(lines[i]) if i < len(lines) else {}
        except json.JSONDecodeError:
            obj = {}
        res = [str(x) for x in obj.get("results", [])]
        rank = res.index(path) + 1 if path in res else None
        ranks.append(rank)
        if rank is not None and rank <= 20:
            hits += 1
        if rank == 1:
            hits1 += 1
        misses.append((q, os.path.basename(path), rank))

    n = len(picks)
    print()
    print(f"{'metric':<22}{'value':>14}")
    print("-" * 36)
    print(f"{'files indexed':<22}{len(files):>14,}")
    print(f"{'index build':<22}{build_s:>13.1f}s")
    print(f"{'index size':<22}{size_mb:>13.1f}MB")
    print(f"{'peak RSS':<22}{rss:>13.0f}MB")
    print(f"{'mean query latency':<22}{mean_ms:>13.2f}ms")
    found = [r for r in ranks if r is not None]
    med = sorted(found)[len(found) // 2] if found else 0
    print(f"{'hit@20':<22}{hits / n:>13.0%}")
    print(f"{'hit@1':<22}{hits1 / n:>13.0%}")
    print(f"{'found anywhere':<22}{len(found) / n:>13.0%}")
    print(f"{'median rank':<22}{med:>13}")
    print(f"{'outside top ' + str(args.depth):<22}{n - len(found):>13}")

    bad = [m for m in misses if m[2] is None or m[2] > 20]
    if bad:
        print(f"\n{len(bad)} query/queries outside top-20, first 10:")
        for q, name, rank in bad[:10]:
            print(f"  q={q!r:<30} rank={rank!s:<6} expected={name}")

    report = {
        "root": str(root),
        "files": len(files),
        "samples": n,
        "index_s": round(build_s, 2),
        "index_mb": round(size_mb, 1),
        "peak_rss_mb": round(rss, 1),
        "mean_latency_ms": round(mean_ms, 3),
        "hit20": round(hits / n, 4),
        "hit1": round(hits1 / n, 4),
        "found_anywhere": round(len([r for r in ranks if r is not None]) / n, 4),
        "median_rank": med,
        "cases": [{"q": q, "expected": name, "rank": rank} for q, name, rank in misses[:100]],
    }
    out_path = batch.parent / "bolt-real-report.json"
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"\nwrote {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
