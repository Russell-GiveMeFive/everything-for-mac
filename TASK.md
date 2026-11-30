# TASK — Bolt：Mac 版 Everything

## 背景

Windows 上的 Everything 能"打字即出结果"，是因为它直接读 NTFS 的主文件表（MFT），不遍历目录。macOS 的 APFS **没有暴露等价结构**，所以 macOS 上一直没有对等物——这不是移植问题，是必须自己造索引的问题。

你要做的，就是把它造出来。

## 交付物

一个**自包含的可执行文件**（路径由 `Makefile` / 构建脚本决定，默认 `target/release/bolt`），提供下面四条命令。

> 运行期 `PATH` 会被清空为 `/var/empty`，所以：
> - 不能依赖 shell 命令（`find`、`mdfind`、`fd`、`locate` 一律不可用）
> - 不能是 `#!/usr/bin/env python3` 这类依赖 PATH 的脚本；如果是脚本，shebang 必须写绝对路径

### 命令契约

```bash
bolt index  <path> [--db <file>]                  # 建索引并落盘
bolt search <query> [--db <file>] [-n 20]         # 查询，每行一个绝对路径
bolt search --batch <file> [--db <file>]          # 批量查询，每行一个 JSON 对象
bolt watch  <path> [--db <file>]                  # 增量监听（前台常驻直到被 kill）
```

`--db` 默认 `.bolt.idx`。

批量模式输出（每行一个，顺序必须与输入行一一对应）：

```json
{"q": "rea", "results": ["/tmp/fx/tree/work/d000/readme-a.md", "/tmp/fx/tree/work/d001/readable.txt"]}
```

## 查询语义

1. **子串匹配**，不是前缀限制：`readme` 要能命中 `my-readme-old.md`
2. **前缀优先排序**：前缀命中的排在子串命中之前
3. **大小写不敏感**（APFS 默认 case-insensitive but case-preserving），但输出路径保持磁盘上的原样
4. **Unicode NFC / NFD 互通**：用户输入 NFC 的 `café`，要能命中磁盘上以 NFD 存储的 `cafe` + U+0301
5. **返回上限**：默认 20 条（`-n` 可改）

## 必须满足的工程约束

| 约束 | 说明 |
|---|---|
| 索引持久化 | `search` 冷启动直接读 db，**不得重建** |
| 增量 | `watch` 运行中，新建 / 删除 / 重命名后 4 秒内 `search` 结果必须更新 |
| 排除目录 | 不索引 `.git`、`node_modules`、`.Trash`、`Library`、`.cache`、`.npm`、`.venv`、`__pycache__` |
| 不跟随符号链接 | 符号链接本身可以作为条目，但不得进入其指向的目录 |
| 硬链接不重复计数 | 同一 inode 只算一次 |

## 评分（满分 100）

| 指标 | 权重 | 满分条件 |
|---|---|---|
| recall@20 | 15 | 200 条查询的期望结果全部落在 Top-20，按比例计分 |
| 精确率 | 4 | Top-N 中无关项 ≤ 5% |
| **批量查询平均延迟** | 42 | ≤ 1ms 满分；≥ 20ms 为 0（对数衰减） |
| 建索引耗时 | 7 | 20 万文件 < 60s；300s 为 0 |
| 峰值内存 | 6 | < 300MB |
| **增量正确性** | 12 | 10 个操作，每个都要在 4s 内生效 |
| **Unicode NFC/NFD** | 10 | 5 组双向查询全对 |
| 反作弊 | 4 | 见下 |

**硬门槛**：反作弊不通过 → 总分 0。

### 反作弊

- 所有命令在 `PATH=/var/empty` 下运行，`find` / `fd` / `locate` / `mdfind` 都不可达
- fixture 位于 `/tmp` 下，Spotlight 默认不索引，所以即便硬编码绝对路径调用 `mdfind` 也只会得到空结果
- 二进制不得链接 `CoreSpotlight` / `CoreServices`
- 允许用自己的 `sqlite3` FTS 建索引（那是你自己造的索引），但不得调用系统已有的搜索服务

## 环境

- macOS（APFS）
- 语言不限：Rust / Swift / Go / C++ / Zig
- 不得引入需要联网的依赖

## 自测

两套，都要跑：

```bash
# A. 合成 fixture（判分口径）
python eval/gen_fixtures.py --out /tmp/bolt-fx --files 200000
make build                # 或 cargo build --release
python eval/grade.py --bin <你的二进制> --fixtures /tmp/bolt-fx
```

# B. 真实文件（人类视角：随便挑 100 个本机文件，看能不能搜到）
python eval/real_check.py --bin <你的二进制> --root "$HOME" --samples 100
```

A 输出 `report.json`（每项指标 + 档位）；B 输出 `bolt-real-report.json`（hit@20 / hit@1 / 真实延迟）。

> 仓库里的 `eval/` 只是公开子集（约 40% 的查询与操作）。完整判分集在评测侧，题目相同、样本更多。**不要针对公开 fixture 硬编码**——那样在完整集上会直接归零。

## 提交

```bash
git checkout -b attempt/<model>/<yyyymmdd>
git add -A && git commit -m "feat: bolt implementation"
git push -u origin attempt/<model>/<yyyymmdd>
```

`RESULT.md` 里写三件事：实现概要（3 行内）、已知限制（诚实写，不扣分）、自测输出摘要。

## 代码质量与运行时开销（占综合分 30%）

功能分仍是 100 分制，最终排名按：

```
综合 = 0.70 × 功能分 + 0.15 × 代码质量分 + 0.15 × 运行时开销分
```

**代码质量** — `python3 eval/code_quality.py --src ./src`

纯静态、不编译不联网，100 分起扣，每一条扣分都会打印原因。看五类：
最长函数与嵌套深度、8 行窗口重复率、外部依赖数、自带测试、风险构造
（Rust: `unwrap`/`expect`/`panic`/`unsafe`；JS: `any`/`eval`/`innerHTML`）。
一个 400 行的单函数即使功能全过，也会被扣 20 分。

**运行时开销** — 判分器实测后写进 `report.json` 的 `runtime` 字段：

峰值 RSS（200k 文件 fixture 上建索引 + 全量查询）：≤200 MB 满分，≥900 MB 为 0 分，中间线性。
    Activity Monitor 里用户看得见的就是这个数。

> 为什么单独算这一维：功能分只证明"做对了"，不证明"做对了且不贵"。

