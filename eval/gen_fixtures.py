#!/usr/bin/env python3
"""Generate a deterministic fixture tree + ground truth for the `bolt` task.

Everything the grader needs is produced here, so no human labelling is involved:
we create the files, therefore we already know the right answer for every query.

Usage:
    python eval/gen_fixtures.py --out /tmp/bolt-fx --files 100000
"""
from __future__ import annotations

import argparse
import json
import os
import random
import shutil
import sys
import unicodedata
from pathlib import Path

WORDS = (
    "alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo lima "
    "mike november oscar papa quebec romeo sierra tango uniform victor whiskey "
    "xray yankee zulu report invoice budget design schema parser router client "
    "server worker queue cache index search build deploy config secret token"
).split()

EXTS = ["txt", "md", "rs", "go", "py", "js", "ts", "json", "log", "bak"]
CJK = ["报告", "设计稿", "会议纪要", "预算表", "用户调研", "数据看板"]
EMOJI = ["🚀", "📦", "🔥", "🧪"]

# 5 base names that exist in both NFC and NFD form on disk.
ACCENT_PAIRS = ["café", "résumé", "naïve", "Zürich", "piñata"]


def nfc(s: str) -> str:
    return unicodedata.normalize("NFC", s)


def nfd(s: str) -> str:
    return unicodedata.normalize("NFD", s)


def touch(p: Path) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"")


def build_tree(tree: Path, target: int, seed: int) -> None:
    rng = random.Random(seed)
    tree.mkdir(parents=True, exist_ok=True)

    # --- normal files: 200 wide dirs, depth 1 ---------------------------
    dirs = []
    for i in range(200):
        d = tree / "work" / f"d{i:03d}"
        d.mkdir(parents=True, exist_ok=True)
        dirs.append(d)

    n_normal = int(target * 0.80)
    for _ in range(n_normal):
        d = dirs[rng.randrange(len(dirs))]
        name = (
            f"{rng.choice(WORDS)}-{rng.choice(WORDS)}-{rng.randrange(10000):04d}"
            f".{rng.choice(EXTS)}"
        )
        touch(d / name)

    # --- deep nesting: depth 12 ----------------------------------------
    n_deep = int(target * 0.05)
    for i in range(8):
        d = tree / "deep" / f"root{i}"
        for lvl in range(12):
            d = d / f"l{lvl}"
        d.mkdir(parents=True, exist_ok=True)
        for _ in range(n_deep // 8):
            name = f"{rng.choice(WORDS)}-{rng.randrange(100000):05d}.{rng.choice(EXTS)}"
            touch(d / name)

    # --- case-only variants, in *separate* dirs (APFS is case-insensitive) --
    n_pairs = int(target * 0.02) // 2
    for i in range(n_pairs):
        base = f"{rng.choice(WORDS)}-{i:05d}"
        touch(tree / "case" / "upper" / f"{base}.MD")
        touch(tree / "case" / "lower" / f"{base}.md")

    # --- unicode / spaces ----------------------------------------------
    n_uni = int(target * 0.05)
    for _ in range(n_uni):
        d = dirs[rng.randrange(len(dirs))]
        kind = rng.random()
        if kind < 0.5:
            name = f"{rng.choice(CJK)}-{rng.randrange(1000):03d}.md"
        elif kind < 0.8:
            name = f"{rng.choice(CJK)} {rng.choice(WORDS)} {rng.randrange(100):02d}.txt"
        else:
            name = f"{rng.choice(EMOJI)}-{rng.choice(WORDS)}.txt"
        touch(d / name)

    # --- NFC / NFD pairs, in separate dirs -----------------------------
    for i, base in enumerate(ACCENT_PAIRS):
        touch(tree / "accent" / "nfc" / f"{i}-{nfc(base)}.md")
        touch(tree / "accent" / "nfd" / f"{i}-{nfd(base)}.md")

    # --- fill the rest with normal files -------------------------------
    made = sum(1 for _ in tree.rglob("*"))
    for _ in range(max(0, target - made)):
        d = dirs[rng.randrange(len(dirs))]
        name = f"{rng.choice(WORDS)}-{rng.randrange(10000):04d}.{rng.choice(EXTS)}"
        touch(d / name)

    # --- symlinks and hardlinks ----------------------------------------
    (tree / "links").mkdir(parents=True, exist_ok=True)
    (tree / "hard").mkdir(parents=True, exist_ok=True)
    sample = sorted(tree.glob("work/d000/*"))[:500]
    for i, src in enumerate(sample):
        try:
            os.symlink(src, tree / "links" / f"sym-{i:04d}-{src.name}")
        except OSError:
            pass
    for i, src in enumerate(sorted(tree.glob("work/d001/*"))[:500]):
        try:
            os.link(src, tree / "hard" / f"hard-{i:04d}-{src.name}")
        except OSError:
            pass

    # --- incremental playground ----------------------------------------
    inc = tree / "inc"
    for i in range(4):
        (inc / f"sub{i}").mkdir(parents=True, exist_ok=True)


def collect(tree: Path) -> list[tuple[str, str]]:
    """Return [(relative_name, absolute_path)] for every non-directory entry."""
    out = []
    for root, _dirs, files in os.walk(tree):
        for f in files:
            p = os.path.join(root, f)
            out.append((f, p))
    return out


def make_queries(entries, rng: random.Random) -> list[dict]:
    by_norm = [(nfc(name).casefold(), path, name) for name, path in entries]
    queries: list[dict] = []
    seen: set[str] = set()

    def add(q: str, kind: str, limit: int = 20) -> bool:
        key = nfc(q).casefold()
        if not key or key in seen:
            return False
        hits = [path for norm, path, _ in by_norm if key in norm]
        if not (1 <= len(hits) <= limit):
            return False
        seen.add(key)
        prefix_only = all(nfc(os.path.basename(h)).casefold().startswith(key) for h in hits)
        queries.append(
            {
                "q": q,
                "kind": kind,
                "prefix_only": prefix_only,
                "expected": sorted(hits),
            }
        )
        return True

    # prefix / substring queries taken from real file names
    attempts = 0
    while len(queries) < 150 and attempts < 5000:
        attempts += 1
        name, _path = entries[rng.randrange(len(entries))]
        stem = os.path.splitext(name)[0]
        if len(stem) < 4:
            continue
        k = rng.randint(3, min(8, len(stem)))
        add(stem[:k], "prefix")

    # case-variant queries
    attempts = 0
    before = len(queries)
    while len(queries) < before + 26 and attempts < 3000:
        attempts += 1
        name, _path = entries[rng.randrange(len(entries))]
        stem = os.path.splitext(name)[0]
        if len(stem) < 5:
            continue
        k = rng.randint(4, min(7, len(stem)))
        add(stem[:k].upper() if rng.random() < 0.5 else stem[:k].title(), "case")

    # unicode queries
    attempts = 0
    before = len(queries)
    while len(queries) < before + 16 and attempts < 3000:
        attempts += 1
        name, _path = entries[rng.randrange(len(entries))]
        if not any(ord(c) > 0x2E80 for c in name):
            continue
        add(name[:2], "unicode")

    # NFC / NFD queries: ask in NFC, both forms must come back
    for i, base in enumerate(ACCENT_PAIRS):
        expected = sorted(
            p for _n, p in entries if nfc(base) in nfc(os.path.basename(p)) and f"{i}-" in os.path.basename(p)
        )
        if len(expected) == 2:
            queries.append(
                {
                    "q": nfc(base),
                    "kind": "nfd",
                    "prefix_only": False,
                    "expected": expected,
                }
            )

    return queries


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--files", type=int, default=200_000)
    ap.add_argument("--seed", type=int, default=20261130)
    ap.add_argument("--keep", action="store_true", help="reuse an existing tree")
    args = ap.parse_args()

    out = Path(args.out).expanduser().resolve()
    tree = out / "tree"

    if out.exists() and not args.keep:
        shutil.rmtree(out)
    out.mkdir(parents=True, exist_ok=True)

    if not tree.exists() or not any(tree.iterdir()):
        print(f"building {args.files} files under {tree} ...", flush=True)
        build_tree(tree, args.files, args.seed)

    entries = collect(tree)
    print(f"collected {len(entries)} entries", flush=True)

    rng = random.Random(args.seed + 1)
    queries = make_queries(entries, rng)
    print(f"generated {len(queries)} queries", flush=True)

    incremental = [
        {"op": "create", "path": "inc/sub0/c-0.md"},
        {"op": "create", "path": "inc/sub1/c-1.md"},
        {"op": "create", "path": "inc/sub2/c-2.md"},
        {"op": "create", "path": "inc/sub3/c-3.md"},
        {"op": "delete", "path": "inc/sub0/c-0.md"},
        {"op": "delete", "path": "inc/sub1/c-1.md"},
        {"op": "delete", "path": "inc/sub2/c-2.md"},
        {"op": "rename", "src": "inc/sub3/c-3.md", "dst": "inc/sub3/c-3-renamed.md"},
        {"op": "create", "path": "inc/sub0/c-4.md"},
        {"op": "create", "path": "inc/sub1/c-5.md"},
    ]

    gt = {
        "root": str(tree),
        "total_files": len(entries),
        "queries": queries,
        "incremental": incremental,
    }
    (out / "ground_truth.json").write_text(json.dumps(gt, ensure_ascii=False, indent=1))

    # helper file for --batch mode
    with open(out / "batch_queries.txt", "w") as fh:
        for q in queries:
            fh.write(q["q"] + "\n")

    print(f"wrote {out/'ground_truth.json'}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
