# 队友复现与迭代说明（v1.5 基线）

当前主线基线：**`v1.5`**（合并后直接基于 `main`；合并前基于 `feat/v1.5-dual-relaxation`，核心提交 `314e65a`）  
完整架构与 A/B 实测记录见 [V15_OPTIMIZATION_20261211.md](V15_OPTIMIZATION_20261211.md)。

## 1. 拉取最新基线

```bash
git fetch origin
git checkout main && git pull origin main
# 如 PR 尚未合并，可先从 feat/v1.5-dual-relaxation 切出个人分支：
# git checkout -b task/your-experiment origin/feat/v1.5-dual-relaxation
git checkout -b task/your-experiment
```

- `main` 为 PR 保护分支，**不要直接向 `main` 推送**；请在个人分支实验后提 PR。
- 仓库已配置 `.gitattributes` 强制 LF；Windows 下如曾拉取过老文件导致 SHA-256 异常，请执行 `git add --renormalize .` 或重新 checkout。

## 2. 安装依赖

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r dev/requirements.txt
```

## 3. 准备官方自测数据（clone 后本地配置，严禁入库）

`data/selftest/` 被 `.gitignore` 排除。把队内渠道拿到的官方 zip 解压校验到本地目录：

```bash
python3 scripts/setup_selftest.py --zip /path/to/赛题自测场景.zip
ls data/selftest/scene*.json | wc -l   # 应为 10
```

## 4. 离线 fake 复现（不联网、不耗额度）

```bash
cd dev
DATA_ROOT=../data/selftest \
PROCESSOR_FAKE_LLM=1 \
python3 -B src/main.py --task all --test --out-dir ../tmp/team_fake
```

- **v1.5 离线参考基线**：10 场景 `P1 = 53,632.4` → `P2 = 54,235.9`，总耗时 **≈5.9 s**，`norethink/` 与 `rethink/` 各 10 份 1-based JSON。

## 5. 真实 Qwen3.8-27B 复现

严禁把 `.env` 或密钥提交到仓库，使用运行时环境变量注入：

```bash
export LLM_BASE_URL="https://<gateway>/compatible-mode/v1"
export LLM_MODEL="qwen3.8-27b"
export LLM_API_KEY="<your-authorized-key>"

cd dev
DATA_ROOT=../data/selftest \
python3 -B src/main.py --task all --test --out-dir ../tmp/team_real
```

- **v1.5 真实模型参考基线**：10 场景 `P1 = 53,662.7` → `P2 = 54,222.2`（达严格凹松弛上界 `U* = 54,811.9` 的 **98.9%**，均毁伤率 **87.11%**），总耗时 **11.4–15.4 s**（500×200 `scene2_0` 约 `1.17 s`），`10/10` 正常 `stop`，`10/10` `P2 > P1`。
- 注：客户端已硬锁 `enable_thinking=False`，无需担心外部注入 `LLM_ENABLE_THINKING=1`。

## 6. 全量回归测试与场景检查

```bash
# 79 项单元与契约测试（需配置 data/selftest/）
cd dev
python3 -B -m unittest discover -s tests -q

# 场景包 103 项一致性检查（仓库根目录执行）
cd ..
python3 dev/tests/check_scenario_package.py \
  --root . --manifest data/team_scenario/manifest.json
```

## 7. Docker 容器复现

```bash
docker build -t b05-dev ./dev
docker run --rm \
  -e LLM_BASE_URL -e LLM_MODEL -e LLM_API_KEY \
  -v "$PWD/data/selftest:/input:ro" \
  -v "$PWD/tmp/team_docker:/output" \
  b05-dev --task all --test --out-dir /output
```

## 8. 迭代边界与 PR 汇报口径

- **合规红线**：逐场景串行真实调用模型；严禁 10 场景合并 1 次 LLM 调用或跨场景预取；严禁跳过模型；保持单场景流式原子落盘与 1-based 输出；保持 `enable_thinking=False` 锁定。
- **PR 附带数据（方便与 v1.5 做 A/B 对比）**：
  1. 改动文件与核心思路；
  2. `unittest discover -s tests -q`（79+ 项）通过情况；
  3. 10 场景 fake 及真实 Qwen 的 `P1 / P2 / 总耗时`（对照 `v1.5`：`54,222.2` / `11.4–15.4 s` / `U* = 54,811.9`）；
  4. 确认未改动输出格式与容器接口。
