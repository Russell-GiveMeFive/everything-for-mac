#!/usr/bin/env bash
# 一键跑完 bolt 的功能判分 + 静态质量，打印摘要。
#
#   ./scripts/run_eval.sh                 # 默认 20 万文件
#   FILES=50000 ./scripts/run_eval.sh     # 小规模快速验证
#   REAL=1 ./scripts/run_eval.sh          # 额外跑真实文件抽查
#
# 退出码：0 = 跑完（不代表满分）；1 = 环境或构建失败。
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

FILES="${FILES:-200000}"
FX="${FX:-/tmp/bolt-fx}"
BIN="${BIN:-./target/release/bolt}"
OUT="${OUT:-report.json}"
QOUT="${QOUT:-quality.json}"
REAL="${REAL:-0}"

say() { printf '\n\033[1m== %s\033[0m\n' "$*"; }

say "0/5 环境检查"
[ "$(uname -s)" = "Darwin" ] || { echo "必须在 macOS 上跑（判分依赖 otool / du / APFS）"; exit 1; }
command -v python3 >/dev/null || { echo "缺 python3"; exit 1; }
command -v make >/dev/null || { echo "缺 make"; exit 1; }
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3,9) else 1)' || { echo "需要 Python 3.9+"; exit 1; }
echo "OK: $(sw_vers -productVersion) / $(python3 --version)"

say "1/5 构建"
make build
[ -x "$BIN" ] || { echo "构建没产出可执行文件：$BIN"; exit 1; }
echo "产物: $BIN ($(du -h "$BIN" | cut -f1))"

say "2/5 生成 fixture（$FILES 个文件）"
python3 eval/gen_fixtures.py --out "$FX" --files "$FILES"

say "3/5 功能判分"
python3 eval/grade.py --bin "$BIN" --fixtures "$FX" --out "$OUT"

if [ "$REAL" = "1" ]; then
  say "3.5/5 真实文件抽查（\$HOME 随机 100 个）"
  python3 eval/real_check.py --bin "$BIN" --root "$HOME" --samples 100 || echo "（真实抽查失败，不影响功能分）"
fi

say "4/5 静态代码质量（仅对照，不进综合分）"
python3 eval/code_quality.py --src ./src --json "$QOUT" || true

say "5/5 摘要"
python3 - "$OUT" "$QOUT" <<'PY'
import json, os, sys
rep_p, q_p = sys.argv[1], sys.argv[2]
rep = json.load(open(rep_p, encoding="utf-8"))
print(f"  功能分   {rep.get('score')}  / 档位 {rep.get('tier')}")
m = (rep.get("metrics") or {})
for k, v in m.items():
    if isinstance(v, dict) and "value" in v:
        print(f"    {k:<16} {v['value']}")
if os.path.exists(q_p):
    q = json.load(open(q_p, encoding="utf-8"))
    print(f"  静态质量 {q.get('quality_score')}（仅供参考，综合分用 LLM 盲审）")
print()
print("  下一步：按 RUNBOOK.md 第 4 步做两次盲审，再算综合分")
PY
