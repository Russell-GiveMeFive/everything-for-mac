#!/usr/bin/env python3
"""code_quality.py — 语言无关的代码质量度量。

只读源码，不编译、不运行、不联网。用途是给评测加一个"代码本身好不好"的维度，
而不是只看跑分。

    python3 eval/code_quality.py --src ./src
    python3 eval/code_quality.py --src ./src --json /tmp/q.json

输出的指标全部是可复算的（同样的输入永远同样的数），没有 LLM 当裁判。

指标分四类：
  规模   files / code_lines / largest_file / comment_ratio
  结构   max_function_lines / median_function_lines / max_brace_depth
  卫生   todo_count / debug_prints / dead_imports_guess
  风险   risk_constructs（Rust: unwrap/expect/panic/unsafe；JS: any/ts-ignore/eval/innerHTML）
  工程   external_deps / test_count / dup_ratio
"""
from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import sys

LANGS = {
    ".rs": "rust",
    ".js": "js",
    ".mjs": "js",
    ".cjs": "js",
    ".jsx": "js",
    ".ts": "ts",
    ".tsx": "ts",
    ".py": "python",
    ".go": "go",
    ".swift": "swift",
    ".c": "c",
    ".cc": "c",
    ".cpp": "c",
    ".h": "c",
    ".hpp": "c",
}

COMMENT_STYLES = {
    "rust": ("//", "/*", "*/"),
    "js": ("//", "/*", "*/"),
    "ts": ("//", "/*", "*/"),
    "go": ("//", "/*", "*/"),
    "swift": ("//", "/*", "*/"),
    "c": ("//", "/*", "*/"),
    "python": ("#", None, None),
}

RISK_PATTERNS = {
    "rust": [
        (r"\.unwrap\(\)", "unwrap"),
        (r"\.expect\(", "expect"),
        (r"\bpanic!\(", "panic"),
        (r"\bunsafe\b", "unsafe"),
        (r"\bunreachable!\(", "unreachable"),
    ],
    "js": [
        (r":\s*any\b", "any"),
        (r"@ts-ignore", "ts-ignore"),
        (r"\beval\(", "eval"),
        (r"\.innerHTML\s*=", "innerHTML"),
        (r"\bdocument\.write\(", "document.write"),
    ],
    "ts": [
        (r":\s*any\b", "any"),
        (r"@ts-ignore", "ts-ignore"),
        (r"\beval\(", "eval"),
        (r"\.innerHTML\s*=", "innerHTML"),
    ],
    "python": [
        (r"\bexcept\s*:", "bare-except"),
        (r"\beval\(", "eval"),
        (r"\bexec\(", "exec"),
    ],
}
RISK_PATTERNS["swift"] = []
RISK_PATTERNS["go"] = []
RISK_PATTERNS["c"] = []

DEBUG_PATTERNS = {
    "rust": r"\b(println!|eprintln!|dbg!)",
    "js": r"\bconsole\.(log|debug|trace)\(",
    "ts": r"\bconsole\.(log|debug|trace)\(",
    "python": r"\bprint\(",
    "go": r"\bfmt\.Print",
    "swift": r"\bprint\(",
    "c": r"\bprintf\(",
}

FUNC_RE = {
    "rust": re.compile(r"\bfn\s+[A-Za-z_][A-Za-z0-9_]*"),
    "js": re.compile(
        r"(?:\bfunction\s*\*?\s*[A-Za-z_$][\w$]*\s*\(|\b(?:async\s+)?[A-Za-z_$][\w$]*\s*=\s*(?:async\s*)?\([^)]*\)\s*=>|^\s*(?:static\s+)?(?:async\s+)?[A-Za-z_$][\w$]*\s*\([^)]*\)\s*\{)",
        re.M,
    ),
    "ts": re.compile(
        r"(?:\bfunction\s*\*?\s*[A-Za-z_$][\w$]*\s*\(|\b(?:async\s+)?[A-Za-z_$][\w$]*\s*=\s*(?:async\s*)?\([^)]*\)\s*=>|^\s*(?:public|private|protected|static|async|readonly|\s)*[A-Za-z_$][\w$]*\s*\([^)]*\)\s*(?::\s*[\w<>\[\]|,. ]+)?\s*\{)",
        re.M,
    ),
    "python": re.compile(r"^\s*(?:async\s+)?def\s+[A-Za-z_]\w*", re.M),
    "go": re.compile(r"^func\s+(?:\([^)]*\)\s*)?[A-Za-z_]\w*", re.M),
    "swift": re.compile(r"\bfunc\s+[A-Za-z_]\w*"),
    "c": re.compile(r"^[A-Za-z_][\w \*]*\b[A-Za-z_]\w*\s*\([^;]*\)\s*\{", re.M),
}


def strip_comments_and_strings(src: str, lang: str):
    """返回 (去注释去字符串的骨架, 注释行数, 总行数)。

    字符串内容清零（保留引号占位），这样字符串里的 {} 不会干扰括号配对。
    """
    line_comment, block_open, block_close = COMMENT_STYLES.get(lang, ("//", "/*", "*/"))
    out = []
    i, n = 0, len(src)
    comment_lines = set()
    line_no = 1
    in_line_comment = False
    in_block = False
    in_str = None
    while i < n:
        ch = src[i]
        nxt = src[i + 1] if i + 1 < n else ""
        if ch == "\n":
            line_no += 1
            in_line_comment = False
            out.append(ch)
            i += 1
            continue
        if in_line_comment:
            out.append(" ")
            i += 1
            continue
        if in_block:
            if ch == "*" and nxt == "/":
                in_block = False
                i += 2
            else:
                if ch != " ":
                    comment_lines.add(line_no)
                out.append("\n" if ch == "\n" else " ")
                i += 1
            continue
        if in_str:
            if ch == "\\":
                out.append(" ")
                if nxt:
                    out.append(" ")
                i += 2
                continue
            if ch == in_str:
                in_str = None
            out.append(ch if ch == "\n" else " ")
            i += 1
            continue
        if block_open and ch == block_open[0] and src.startswith(block_open, i):
            in_block = True
            comment_lines.add(line_no)
            out.append("  ")
            i += 2
            continue
        if line_comment and src.startswith(line_comment, i):
            in_line_comment = True
            comment_lines.add(line_no)
            out.append(" " * len(line_comment))
            i += len(line_comment)
            continue
        if ch in ("'", '"', "`"):
            # Rust 的生命周期 'a 不算字符串
            if lang == "rust" and ch == "'" and nxt and (nxt.isalpha() or nxt == "_"):
                out.append(ch)
                i += 1
                continue
            in_str = ch
            out.append(ch)
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out), len(comment_lines), src.count("\n") + 1


def analyze_file(path: str, lang: str) -> dict:
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        src = f.read()
    clean, comment_lines, total_lines = strip_comments_and_strings(src, lang)

    code_lines = sum(1 for ln in clean.splitlines() if ln.strip())
    blank_lines = total_lines - code_lines - comment_lines

    # 括号深度
    depth = 0
    max_depth = 0
    for ch in clean:
        if ch == "{":
            depth += 1
            max_depth = max(max_depth, depth)
        elif ch == "}":
            depth = max(0, depth - 1)

    # 函数长度：从签名找到第一个 {，配对到闭合
    funcs = []
    for m in FUNC_RE.get(lang, FUNC_RE["js"]).finditer(clean):
        brace = clean.find("{", m.end())
        if brace < 0 or brace - m.end() > 200:
            continue
        d = 0
        end = -1
        for j in range(brace, min(len(clean), brace + 200000)):
            if clean[j] == "{":
                d += 1
            elif clean[j] == "}":
                d -= 1
                if d == 0:
                    end = j
                    break
        if end < 0:
            continue
        funcs.append(clean.count("\n", brace, end) + 1)

    risks = {}
    for pat, name in RISK_PATTERNS.get(lang, []):
        risks[name] = len(re.findall(pat, src))

    debug_re = DEBUG_PATTERNS.get(lang)
    debug = len(re.findall(debug_re, src)) if debug_re else 0
    todo = len(re.findall(r"\b(TODO|FIXME|XXX|HACK)\b", src))
    tests = len(re.findall(r"#\[test\]|#\[tokio::test\]|^\s*def test_|\bdescribe\(|\bit\(|@Test\b", src, re.M))

    return {
        "path": path,
        "lang": lang,
        "total_lines": total_lines,
        "code_lines": code_lines,
        "comment_lines": comment_lines,
        "blank_lines": blank_lines,
        "max_brace_depth": max_depth,
        "func_sizes": funcs,
        "risks": risks,
        "debug_prints": debug,
        "todo_count": todo,
        "test_count": tests,
    }


def dup_ratio(files: list[dict], window: int = 8) -> float:
    """近似重复率：把连续 window 行代码归一化后做指纹，统计落在重复块里的行占比。"""
    seen: dict[int, int] = {}
    total_windows = 0
    dup_windows = 0
    for f in files:
        lines = [_norm_line(x["raw"]) for x in f["lines"] if x["code"]]
        for i in range(max(0, len(lines) - window + 1)):
            block = "\n".join(lines[i : i + window])
            h = hash(block)
            seen[h] = seen.get(h, 0) + 1
            total_windows += 1
    for h, c in seen.items():
        if c > 1:
            dup_windows += c - 1
    return (dup_windows / total_windows) if total_windows else 0.0


def _norm_line(s: str) -> str:
    return re.sub(r"\s+", " ", s.strip())


def collect_raw_lines(path: str, lang: str):
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        src = f.read()
    clean, _, _ = strip_comments_and_strings(src, lang)
    raw = src.splitlines()
    cl = clean.splitlines()
    out = []
    for i, line in enumerate(cl):
        out.append({"raw": raw[i] if i < len(raw) else "", "code": bool(line.strip())})
    return out


def count_deps(root: str) -> dict:
    deps = {"rust": None, "npm": None, "note": ""}
    cargo = os.path.join(root, "Cargo.toml")
    if os.path.exists(cargo):
        with open(cargo, encoding="utf-8", errors="replace") as f:
            txt = f.read()
        m = re.search(r"^\[dependencies\](.*?)(^\[|\Z)", txt, re.S | re.M)
        deps["rust"] = len(re.findall(r"^[A-Za-z0-9_\-]+\s*=", m.group(1), re.M)) if m else 0
    pkg = os.path.join(root, "package.json")
    if os.path.exists(pkg):
        try:
            with open(pkg, encoding="utf-8", errors="replace") as f:
                data = json.load(f)
            deps["npm"] = len(data.get("dependencies") or {})
            deps["note"] = "devDependencies 不计入"
        except Exception:
            deps["npm"] = None
    return deps


def score(agg: dict) -> tuple[float, list[str]]:
    """100 分制，扣分项全部可解释。返回 (分数, 说明列表)。"""
    s = 100.0
    notes = []

    def cut(pts, why):
        nonlocal s
        s -= pts
        notes.append(f"-{pts}: {why}")

    mf = agg["max_function_lines"]
    if mf > 200:
        cut(20, f"最长函数 {mf} 行（>200）")
    elif mf > 120:
        cut(10, f"最长函数 {mf} 行（>120）")
    elif mf > 80:
        cut(4, f"最长函数 {mf} 行（>80）")

    d = agg["max_brace_depth"]
    if d > 9:
        cut(12, f"最大嵌套 {d} 层（>9）")
    elif d > 6:
        cut(6, f"最大嵌套 {d} 层（>6）")

    dr = agg["dup_ratio"]
    if dr > 0.15:
        cut(15, f"重复块占比 {dr:.1%}（>15%）")
    elif dr > 0.05:
        cut(6, f"重复块占比 {dr:.1%}（>5%）")

    ext = agg["external_deps"]
    if ext > 10:
        cut(12, f"外部依赖 {ext} 个（>10）")
    elif ext > 5:
        cut(5, f"外部依赖 {ext} 个（>5）")

    risk = agg["risk_total"]
    code = max(1, agg["code_lines"])
    if risk / code > 0.02:
        cut(12, f"风险构造 {risk} 处（{risk / code:.2%} 行密度 >2%）")
    elif risk / code > 0.008:
        cut(5, f"风险构造 {risk} 处（{risk / code:.2%} 行密度 >0.8%）")

    if agg["todo_count"] > 5:
        cut(5, f"TODO/FIXME {agg['todo_count']} 处（>5）")
    if agg["debug_prints"] > 3:
        cut(5, f"调试输出 {agg['debug_prints']} 处（>3）")

    cr = agg["comment_ratio"]
    if cr < 0.01 and agg["code_lines"] > 200:
        cut(5, f"注释率 {cr:.1%}（>200 行代码却几乎没有注释）")

    if agg["test_count"] == 0 and agg["code_lines"] > 300:
        cut(8, "没有自带测试（>300 行代码）")

    return max(0.0, round(s, 1)), notes


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True)
    ap.add_argument("--json", default=None)
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    root = os.path.abspath(args.src)
    if not os.path.isdir(root):
        print(f"not a directory: {root}", file=sys.stderr)
        return 2

    files = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in {"node_modules", "target", "dist", "build", ".git", "__pycache__"}]
        for name in filenames:
            ext = os.path.splitext(name)[1].lower()
            lang = LANGS.get(ext)
            if not lang:
                continue
            path = os.path.join(dirpath, name)
            if os.path.getsize(path) > 2_000_000:
                continue
            try:
                info = analyze_file(path, lang)
                info["lines"] = collect_raw_lines(path, lang)
                files.append(info)
            except Exception as e:  # 单个文件解析失败不影响整体
                print(f"skip {path}: {e}", file=sys.stderr)

    if not files:
        print("no source files found", file=sys.stderr)
        return 2

    all_funcs = [n for f in files for n in f["func_sizes"]]
    risk_total = sum(sum(f["risks"].values()) for f in files)
    code_lines = sum(f["code_lines"] for f in files)
    comment_lines = sum(f["comment_lines"] for f in files)

    deps = count_deps(root)
    ext_deps = (deps["rust"] if deps["rust"] is not None else 0) + (deps["npm"] if deps["npm"] is not None else 0)

    agg = {
        "files": len(files),
        "total_lines": sum(f["total_lines"] for f in files),
        "code_lines": code_lines,
        "comment_lines": comment_lines,
        "comment_ratio": round(comment_lines / max(1, code_lines + comment_lines), 4),
        "largest_file_lines": max(f["code_lines"] for f in files),
        "max_function_lines": max(all_funcs) if all_funcs else 0,
        "median_function_lines": round(statistics.median(all_funcs), 1) if all_funcs else 0,
        "function_count": len(all_funcs),
        "max_brace_depth": max(f["max_brace_depth"] for f in files),
        "risk_total": risk_total,
        "risk_detail": {k: sum(f["risks"].get(k, 0) for f in files) for k in sorted({k for f in files for k in f["risks"]})},
        "debug_prints": sum(f["debug_prints"] for f in files),
        "todo_count": sum(f["todo_count"] for f in files),
        "test_count": sum(f["test_count"] for f in files),
        "external_deps": ext_deps,
        "dep_detail": deps,
        "dup_ratio": round(dup_ratio(files), 4),
        "langs": sorted({f["lang"] for f in files}),
    }
    agg["quality_score"], agg["deductions"] = score(agg)

    if not args.quiet:
        print(f"\ncode quality  {root}")
        print(f"  languages        {', '.join(agg['langs'])}")
        print(f"  files / lines    {agg['files']} files, {agg['code_lines']} code lines")
        print(f"  largest file     {agg['largest_file_lines']} lines")
        print(f"  functions        {agg['function_count']}  max {agg['max_function_lines']}  median {agg['median_function_lines']}")
        print(f"  max nesting      {agg['max_brace_depth']} braces")
        print(f"  comment ratio    {agg['comment_ratio']:.1%}")
        print(f"  duplication      {agg['dup_ratio']:.1%}")
        print(f"  external deps    {agg['external_deps']}  {deps['note']}")
        print(f"  tests            {agg['test_count']}")
        print(f"  risk constructs  {agg['risk_total']}  {agg['risk_detail']}")
        print(f"  debug prints     {agg['debug_prints']}   todo {agg['todo_count']}")
        print(f"  ---> quality      {agg['quality_score']} / 100")
        for n in agg["deductions"]:
            print(f"       {n}")

    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(agg, f, ensure_ascii=False, indent=2)
    return 0


if __name__ == "__main__":
    sys.exit(main())
