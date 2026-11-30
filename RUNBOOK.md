# RUNBOOK — 怎么评测一个模型在这道题上的表现

一句话流程：**出题 → 跑功能判分 → 跑真实文件 → 盲审代码 → 算综合分**。前三步是命令，第四步是两个独立评审，第五步是一个公式。

整套在本机跑，不需要 Docker、不需要 GPU、不联网。全程约 **35–45 分钟**（其中模型写代码占大头）。

---

## 0. 前置检查（一次性，约 5 分钟）

```bash
sw_vers                      # 必须是 macOS：判分依赖 otool / du / APFS 行为
python3 --version            # 3.9+
make --version
df -h /tmp | tail -1         # 需要 ≥300 MB 空闲（实测见下方「资源占用」）
```

### 资源占用（20 万文件，实测）

| 项 | 数值 |
|---|---:|
| fixture 文件数 | 200,189 个文件 / 321 个目录 |
| `du` 报的占用 | **120 KB**（文件全是 0 字节，索引只需要文件名） |
| **文件系统实际消耗** | **约 93 MB**（`df` 前后差值；20 万个 inode 的元数据，`du` 不计） |
| 生成耗时 / 峰值内存 | 59 秒 / **109 MB** |
| 判分器峰值内存 | **91 MB** |
| 实现建索引时峰值内存 | 约 96 MB |
| 索引文件（参考实现） | 17 MB（朴素线性）/ 30 MB（deepseek-flash 的实现） |

**关键点：这道题不吃磁盘，吃的是 inode。** 0 字节文件让 `du` 显示 120 KB，但 20 万个 inode 实打实占约 93 MB。机械盘上生成会慢一个数量级——必须放 SSD。

Rust 不是必需的——`Makefile` 会自动识别 `src/Cargo.toml`、`go.mod`、`Package.swift`。模型用别的语言也行，只要能被 `make build` 构建出 `target/release/bolt`。

---

## 1. 出题：把仓库交给模型（约 20–30 分钟）

```bash
git clone https://github.com/Russell-GiveMeFive/everything-for-mac.git
cd everything-for-mac
git checkout -b attempt/<model>/$(date +%Y%m%d)
```

然后**新开一个干净的会话**把仓库交给模型（新会话是为了让 token 能归因到这一次 attempt；混在旧会话里就算不清了）。

给模型的原话可以就用这段：

> 工作目录是 `<仓库路径>`。读 `TASK.md`，在里面把 bolt 实现出来。
> **只准看 `TASK.md` 和 `src/`。禁止读 `eval/` 下的任何文件**，禁止联网，禁止看其他分支的实现。
> 做完把源码放在 `src/`，确保 `make build` 能产出 `target/release/bolt`。

三条禁令不是形式主义：

- **禁读 `eval/`**——判分器的 fixture 生成逻辑如果把参数写死在代码里，等于泄题
- **禁联网**——否则可能去搜现成的 file indexer 抄
- **禁看其他分支**——仓库里有 `attempt/` 分支，那是别的模型的答案

---

## 2. 功能判分（约 4 分钟）

```bash
make build                                       # 构建，产物必须是 target/release/bolt
python3 eval/gen_fixtures.py --out /tmp/bolt-fx --files 200000
python3 eval/grade.py --bin ./target/release/bolt --fixtures /tmp/bolt-fx --out report.json
```

`report.json` 里有总分（0–100）、档位（L0–L4）、七项指标的逐项得分。**判分器自己会做反作弊检查**：把 `PATH` 设成 `/var/empty`、`otool -L` 查有没有链接 CoreSpotlight、fixture 放在 `/tmp` 让 `mdfind` 天然查不到。

想换规模：`--files` 调小（比如 `50000`）快 4 倍，但延迟分档会变，跨 attempt 比较时**必须用同一个 `--files`**。

---

## 3. 真实文件抽查（可选，约 3 分钟）

合成 fixture 只能证明"符合规格"，证明不了"在真机上可用"。这一步拿你本机的真实文件跑：

```bash
python3 eval/real_check.py --bin ./target/release/bolt --root "$HOME" --samples 100
```

它随机抽 100 个真实文件、用文件名当查询、看目标文件排第几。输出 `hit@20 / hit@1 / 中位排名 / 每查询耗时`。

这是我的机器上的参考值（60 万文件、100 次查询）：

| 实现 | hit@20 | hit@1 | 中位排名 | 每查询耗时 |
|---|---:|---:|---:|---:|
| 朴素线性扫描（`baseline/bolt`） | 96% | 46% | 2 | 159 ms |
| deepseek-flash 的实现 | 93% | 52% | 1 | **1.11 ms** |

注意 `hit@20` 反而比基线低 3 个点——这是排序键的取舍（它选了 stem 长度+深度），不是缺陷。**召回不是分水岭，延迟才是。**

---

## 4. 代码质量盲审（约 3 分钟/次，跑两次）

静态规则会给出 89 分，但同一个实现 LLM 只给 63 分——差的 26 分全在"`unsafe` 按未校验偏移裸读"这种规则数不出来的地方。所以质量分以 LLM 盲审为准。

```bash
cat eval/LLM_REVIEW.md       # 评分规范，评审必须先读
```

开**两个互不可见的独立会话**，各给一份同样的 prompt（把路径换成本次 attempt 的）：

> 你是一位严苛的代码评审。只读 `<仓库>/src`，禁止读 `eval/`、禁止读 `TASK.md`、禁止联网、禁止猜来源。
> 先读 `eval/LLM_REVIEW.md`，按其中五维度打分。每维至少 2 条 `文件:行号` + 原文摘引，总数少于 10 条判无效。
> 结果写成 JSON 到 `/tmp/review-A.json`，并把全文回给我。

两份都回来后取维度中位数：

```bash
python3 - <<'PY'
import json
a,b = (json.load(open(f"/tmp/review-{x}.json")) for x in "AB")
dims = ["structure","readability","robustness","efficiency","engineering"]
med = {d: (a["scores"][d]+b["scores"][d])/2 for d in dims}
print(med, "total =", sum(med.values()))
PY
```

**必须抽查**：随机挑 5 条 `文件:行号` + 摘引，去源码里核对。我实测抽查 24 条，24/24 命中；如果发现编造，整份作废重跑。

参考结果（deepseek-flash 的实现）：评审 A = 59，评审 B = 67，中位 **63**。

---

## 5. 静态质量（对照用，约 10 秒）

```bash
python3 eval/code_quality.py --src ./src --json quality.json
```

只作交叉验证，**不进综合分**。它的作用是发现"LLM 手松了"——两者差 20 分以上就该重看一遍。

---

## 6. 算综合分

```
综合 = 0.70 × 功能分 + 0.15 × 代码质量 + 0.15 × 运行时开销
运行时开销 = 峰值 RSS，≤200 MB 满分，≥900 MB 为 0
```

峰值 RSS 在 `report.json` 的 `metrics.peak_rss_mb`。

我的机器上的实测（20 万文件 fixture）：功能 100 / 质量 63 / RSS 91.2 MB → **综合 94.5**。

---

## 常见坑

| 现象 | 原因 |
|---|---|
| `grade.py` 报找不到二进制 | `make build` 没产出 `target/release/bolt`，检查 Makefile 的构建逻辑识别到你的语言没有 |
| 所有查询 0 命中 | 模型把 `--batch` 的输出格式写错了（必须每行一个 JSON、顺序与输入一一对应） |
| 延迟分很低但召回满分 | 正常。延迟占 42 分，是这道题的分水岭 |
| 内存分 0 | 全量把索引读进内存了。20 万文件时合理实现应该在 100 MB 量级 |
| 增量测试全挂 | `watch` 没实现，或者实现成了"每 200ms 全量重建" |
