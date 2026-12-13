# B05 反思式决策

本项目为“中国电科网信杯 B05 反思式决策”反无人机集群武器—目标分配（WTA）参赛仓库（队伍：**知行智策队**，编号 `T001624`），维护核心求解与反思引擎、模型客户端、测试套件、团队自主场景与交付验收文档。

## 当前进度（v1.5 主线基线）

- **最新主线成果**：`v1.5` 对偶凹松弛 + 非思考微协议异步反思版本（详见 [V15_OPTIMIZATION_20261211.md](docs/integration/V15_OPTIMIZATION_20261211.md)）。
  - 真实 Qwen3.8-27B 官方 10 自测场景：**10/10** 正常 `stop`、**10/10** `P2 > P1`，`P1 = 53,662.7 → P2 = 54,222.2`（达严格凹松弛上界 `U* = 54,811.9` 的 **98.9%**，均毁伤率 **87.11%**），全量耗时 **11.4–15.4 s**（500×200 基线 `scene2_0` 仅 `1.17 s`）。
  - 离线 fake 10 场景：`P1 = 53,632.4 → P2 = 54,235.9`，总耗时 **5.9 s**。
  - 质量与合规：**79/79** 单元与契约测试通过、**6/6** 极端隐藏压力场景通过、`check_submission.py` 全检 0 问题。
- **场景与证据治理**：两份团队自主场景已定稿并通过 103 项格式与维度一致性校验（见 [SCENARIO_PACKAGE_CHECK.md](docs/scenario/SCENARIO_PACKAGE_CHECK.md) 与 [EVIDENCE_INDEX.md](docs/experiments/EVIDENCE_INDEX.md)）。
- **跨平台换行符保护**：仓库根目录已通过 `.gitattributes` 统一锁定脚本与 JSON 为 LF，避免 Windows `core.autocrlf=true` 导致校验误报或容器脚本异常。

## 目录结构

| 路径 | 内容 |
| --- | --- |
| [dev/src/](dev/src/) | `main.py` 入口、`processor.py` 凹松弛与反思求解核心、`llm_client.py` 持久连接非思考客户端、`scene_io.py` 原子流式读写、`reflection.py`、`experience_store.py` |
| [dev/tests/](dev/tests/) | 79 项单元/契约/接口测试、模拟网关、提交结构检查（`check_submission.py`）、场景一致性检查（`check_scenario_package.py`）与实验证据汇总（`export_experiment_summary.py`） |
| [dev/Dockerfile](dev/Dockerfile) · [dev/run.sh](dev/run.sh) | 容器镜像构建及运行入口（`python:3.11-slim`） |
| [data/team_scenario/](data/team_scenario/) | 团队自研 2 份红蓝对抗场景 JSON 及 `manifest.json` |
| [docs/integration/](docs/integration/) | 各版本实测对比、复现说明（[TEAM_REPRODUCE.md](docs/integration/TEAM_REPRODUCE.md)）与最新 [V15_OPTIMIZATION_20261211.md](docs/integration/V15_OPTIMIZATION_20261211.md) |
| [docs/submission/](docs/submission/) | 交付包构建脚本（`build_submission.py`）与最新交付摘要 |
| [docs/scenario/](docs/scenario/) · [docs/experiments/](docs/experiments/) | 场景设计、103 项一致性检查报告与实验证据追溯索引 |

## 环境与快速验证

建议使用 Python 3.11/3.12（依赖见 `dev/requirements.txt`：`numpy`、`scipy`），官方自测数据按 [SELFTEST_DATA_SETUP.md](docs/operations/SELFTEST_DATA_SETUP.md) 置于本地 `data/selftest/`（不入库）。

```bash
# 1. 全量单元测试与契约回归（预期 79/79 OK）
cd dev
python3 -B -m unittest discover -s tests -q

# 2. 离线 fake 10 场景基准（无需联网与密钥）
DATA_ROOT=../data/selftest PROCESSOR_FAKE_LLM=1 \
  python3 -B src/main.py --task all --test --out-dir ../tmp/v15_fake

# 3. 场景包一致性校验（仓库根目录执行，预期 103 PASS / 0 FAIL）
cd ..
python3 dev/tests/check_scenario_package.py \
  --root . --manifest data/team_scenario/manifest.json
```

容器构建与队友迭代流程详见 [TEAM_REPRODUCE.md](docs/integration/TEAM_REPRODUCE.md)。

## 协作流程与合规红线

- `main` 为 PR 保护分支，**禁止直推 `main`**；成员从最新 `main`（或 `feat/v1.5-dual-relaxation`）切出个人分支开发，完成后提 PR 由队长评估，最终官网提交包由队长统一验收构建。
- **模型配置与密钥**：`LLM_BASE_URL`、`LLM_MODEL`、`LLM_API_KEY` 仅通过运行时环境变量注入，严禁写入代码、镜像或提交到仓库。
- **赛题合规红线**：逐场景串行真实调用模型、单场景完结立即原子落盘、1-based 整数输出、严禁多场景合并单次 LLM 调用或跨场景预取。
