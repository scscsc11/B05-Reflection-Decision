# B05 官网提交包工作区

队伍：**知行智策队**（编号 `T001624`，`workId: 890`）  
当前最新候选版本：**`v1.5`**（2026-12-11 定稿验收，对应核心提交 `314e65a`）  
技术细节：[V15_OPTIMIZATION_20261211.md](../integration/V15_OPTIMIZATION_20261211.md) · 官方更新：[OFFICIAL_UPDATE_20261202.md](../integration/OFFICIAL_UPDATE_20261202.md)

## 当前状态（v1.5 候选交付包）

**1. 可运行代码包：`知行智策队_代码_v1.5.zip`（77,772 B）**

- MD5：`b6a6433707d0a5a71a266c917d71b003`
- SHA-256：`5e73f35f7f62809ea0c1cabe5ed95e1f649af6f037237a4eaefc414b1f508469`
- 验收：`check_submission.py` 0 问题；79/79 单元与契约测试通过；6/6 极端压力测试通过；真实 Qwen3.8-27B 10 场景 `P2 = 54,222.2`、总耗时 `11.4–15.4 s`；20 份 1-based 输出流式原子落盘、全 LF 换行、零硬编码密钥。

**2. 技术方案包：`知行智策队_方案.zip`（4,921,199 B，POSIX `/` 路径）**

- MD5：`59358b1811dafdae5b0a2abd5a117f6e`
- SHA-256：`9e523fb152708f69447c88c6c42b078e94b5392b0d8ccbedd81de3a78b8a2882`
- 内含：`知行智策队_Scene/`（2 份定稿团队场景 JSON）、`知行智策队_红蓝对抗场景描述.pdf`（12 页）、`知行智策队_反思式决策解决方案.pdf`（17 页）、`知行智策队_答辩汇报片.pptx`（12 页）。

**3. 历史版本留档（只读勿覆盖）**

- `v1.4`（2026-12-10 候选，`2ffe044`）、`v1.3`（SHA-256 `92bbdb52...`）、`v1.2`（SHA-256 `c5cc9366...`）、`v1.1`（SHA-256 `13207ced...`）。
- 注：历史验收证据另见 [ENGINEERING_ACCEPTANCE_20261202.md](ENGINEERING_ACCEPTANCE_20261202.md) 与 [EVIDENCE_INDEX.md](../experiments/EVIDENCE_INDEX.md)。

## 构建命令

材料按官方结构放好后运行：

```bash
python3 docs/submission/build_submission.py \
  --team-name "知行智策队" \
  --version "v1.5" \
  --materials-dir /path/to/materials \
  --out-dir submission
```

`materials` 目录结构：

```text
materials/
└── <队名>_方案/
    ├── <队名>_Scene/
    │   └── *.json
    ├── <队名>_红蓝对抗场景描述.pdf
    ├── <队名>_反思式决策解决方案.pdf
    └── <队名>_答辩汇报片.pptx
```

脚本会生成 `<队名>_代码_<版本号>.zip` 与 `<队名>_方案.zip`，并调用 `dev/tests/check_submission.py` 检查；有缺项会返回非零并打印原因。

## 提交前红线

- 代码包只包含 `Dockerfile`、`run.sh`、`requirements.txt`、`src/`，严禁包含 `tests/`、`tmp/`、`.env`、`.env.local`、自测数据。
- 模型地址、模型名、密钥只能运行时环境变量注入，不写入镜像或代码。
- 方案包中的 PDF/场景 JSON 必须与最终定稿一致。
- 官网提交由队长统一确认并留存 SHA-256 与验收输出。
