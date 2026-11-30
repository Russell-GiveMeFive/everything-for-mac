# bolt

Mac 版 Everything：给 APFS 造一个文件名索引，查询要在 10ms 内出结果。

题目规格见 [TASK.md](TASK.md)。评分器在 `eval/`，**不要修改**。

## 快速开始

```bash
# 1. 生成测试数据（约 10 万文件，首次 1–2 分钟）
python3 eval/gen_fixtures.py --out /tmp/bolt-fx --files 200000

# 2. 构建
make build

# 3. 判分
python3 eval/grade.py --bin target/release/bolt --fixtures /tmp/bolt-fx
```

`grade.py` 输出 `report.json`，含每项指标、总分与档位（L0–L4）。

## 目录

```
TASK.md          题目规格（先读这个）
eval/            判分器 + fixture 生成器（只读）
src/             你的代码
baseline/bolt    一个故意写得最慢的参考实现，接口参考用，性能约 0 分
```

## 口径提醒

- 运行期 `PATH=/var/empty`，不能 shell out 到 `find` / `mdfind` / `fd` / `locate`
- fixture 在 `/tmp` 下，Spotlight 不索引，调 `mdfind` 也拿不到结果
- 仓库里的 `eval/` 只是公开子集（约 40%），完整判分集在评测侧；**别针对公开 fixture 硬编码**

## 分支

```bash
git checkout -b attempt/<model>/<yyyymmdd>
```
