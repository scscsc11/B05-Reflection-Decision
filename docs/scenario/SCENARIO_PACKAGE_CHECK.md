# 场景包材料清单与一致性检查

> 整理来源：马子越（`task/ug2-scenario-evidence` / `8e71d15`） · 队长整合同步至 `v1.5`（2026-12-13）  
> 职责边界：只读格式与一致性检查，不生成决策数据，不修改场景核心设定。

## 1. 材料清单

材料分两部分：①团队自主红蓝场景（**v1.5 正式方案包已定稿**，见 `data/team_scenario/manifest.json`，与 `知行智策队_方案.zip` 中 `知行智策队_Scene/` 字节级完全一致）；②冻结民用实验数据（提交 `4cb3fbf`、`e4cf792`）。检查口径见 `docs/scenario/SCENARIO_DESIGN.md`。

| 文件名（相对仓库根） | 用途 | 报告章节 | 版本日期 | 确认状态 | 备注 |
| --- | --- | --- | --- | --- | --- |
| data/team_scenario/team_scene_0_50_20.json | 团队场景：近岸低空蜂群拦截基线，50×20 P 矩阵 + 长度 20 的 v 向量 | 第3章 自主场景 / 第5章 实验设置 | 2026-12-11 | 已确认（v1.5 定稿） | SHA-256 校验通过 |
| data/team_scenario/team_scene_1_40_30.json | 团队场景：干扰与增援动态场景，40×30 P 矩阵 + 长度 30 的 v 向量 | 第3章 自主场景 / 第5章 实验设置 | 2026-12-11 | 已确认（v1.5 定稿） | SHA-256 校验通过 |
| docs/experiments/support_tickets_v1/seed_input/benchmark.json | 民用工单种子输入（8 例） | 第3章 数据划分 / 第5章 实验设置 | 2026-11-23 | 已确认 | 4cb3fbf |
| docs/experiments/support_tickets_v1/seed_input/answers.json | 种子标签映射（8 条） | 第3章 数据划分 | 2026-11-23 | 已确认 | 4cb3fbf |
| docs/experiments/support_tickets_v1/heldout_input/benchmark.json | 留出工单输入（24 例，四类各 6） | 第3章 / 第5章 | 2026-11-23 | 已确认 | 4cb3fbf |
| docs/experiments/support_tickets_v1/offline/answers.json | 留出参考答案（24 条） | 第5章 离线评分 | 2026-11-23 | 已确认 | 4cb3fbf |
| docs/experiments/support_tickets_v1/offline/label_rationales.json | 标签依据，供复核 | 第3章 标签依据 | 2026-11-23 | 已确认 | 4cb3fbf |
| docs/experiments/request_guard_v1/seed_input/benchmark.json | 主诉对照种子输入（5 例） | 第5章 条件复核对照 | 2026-11-23 | 已确认 | e4cf792 |
| docs/experiments/request_guard_v1/seed_input/answers.json | 主诉对照种子标签（5 条） | 第5章 条件复核对照 | 2026-11-23 | 已确认 | e4cf792 |
| docs/experiments/request_guard_v1/heldout_input/benchmark.json | 主诉对照留出输入（7 例） | 第5章 条件复核对照 | 2026-11-23 | 已确认 | e4cf792 |
| docs/experiments/request_guard_v1/offline/answers.json | 主诉对照参考答案（7 条） | 第5章 条件复核对照 | 2026-11-23 | 已确认 | e4cf792 |
| docs/experiments/request_guard_v1/offline/scenarios.json | 主诉对照参考场景 | 第5章 条件复核对照 | 2026-11-23 | 已确认 | e4cf792 |

## 2. 一致性检查

检查脚本：`dev/tests/check_scenario_package.py`，清单：`data/team_scenario/manifest.json`。

```bash
python3 dev/tests/check_scenario_package.py \
  --root . \
  --manifest data/team_scenario/manifest.json \
  --out docs/scenario/SCENARIO_PACKAGE_CHECK.md
```

以下区间由脚本自动更新，请勿手动编辑：

<!-- AUTO_CHECK_START -->

## 自动检查结果

| 文件 | 用途 | 报告章节 | 版本日期 | 确认状态 | 检查项 | 结果 | 说明 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| data/team_scenario/team_scene_0_50_20.json | 团队自研合成场景：50 红方对 20 蓝方基线拦截 | 第3章 自主场景 / 第5章 实验设置 | 2026-12-11 | 已确认（v1.5 正式方案包定稿） | 文件存在 | PASS | data/team_scenario/team_scene_0_50_20.json |
| data/team_scenario/team_scene_0_50_20.json | 团队自研合成场景：50 红方对 20 蓝方基线拦截 | 第3章 自主场景 / 第5章 实验设置 | 2026-12-11 | 已确认（v1.5 正式方案包定稿） | JSON 可解析 | PASS | parse_constant 已启用 |
| data/team_scenario/team_scene_0_50_20.json | 团队自研合成场景：50 红方对 20 蓝方基线拦截 | 第3章 自主场景 / 第5章 实验设置 | 2026-12-11 | 已确认（v1.5 正式方案包定稿） | 必需字段 scenario_id | PASS | 存在 |
| data/team_scenario/team_scene_0_50_20.json | 团队自研合成场景：50 红方对 20 蓝方基线拦截 | 第3章 自主场景 / 第5章 实验设置 | 2026-12-11 | 已确认（v1.5 正式方案包定稿） | 必需字段 title | PASS | 存在 |
| data/team_scenario/team_scene_0_50_20.json | 团队自研合成场景：50 红方对 20 蓝方基线拦截 | 第3章 自主场景 / 第5章 实验设置 | 2026-12-11 | 已确认（v1.5 正式方案包定稿） | 必需字段 rows | PASS | 存在 |
| data/team_scenario/team_scene_0_50_20.json | 团队自研合成场景：50 红方对 20 蓝方基线拦截 | 第3章 自主场景 / 第5章 实验设置 | 2026-12-11 | 已确认（v1.5 正式方案包定稿） | 必需字段 columns | PASS | 存在 |
| data/team_scenario/team_scene_0_50_20.json | 团队自研合成场景：50 红方对 20 蓝方基线拦截 | 第3章 自主场景 / 第5章 实验设置 | 2026-12-11 | 已确认（v1.5 正式方案包定稿） | 必需字段 P | PASS | 存在 |
| data/team_scenario/team_scene_0_50_20.json | 团队自研合成场景：50 红方对 20 蓝方基线拦截 | 第3章 自主场景 / 第5章 实验设置 | 2026-12-11 | 已确认（v1.5 正式方案包定稿） | 必需字段 v | PASS | 存在 |
| data/team_scenario/team_scene_0_50_20.json | 团队自研合成场景：50 红方对 20 蓝方基线拦截 | 第3章 自主场景 / 第5章 实验设置 | 2026-12-11 | 已确认（v1.5 正式方案包定稿） | 类型 scenario_id | PASS | string |
| data/team_scenario/team_scene_0_50_20.json | 团队自研合成场景：50 红方对 20 蓝方基线拦截 | 第3章 自主场景 / 第5章 实验设置 | 2026-12-11 | 已确认（v1.5 正式方案包定稿） | 类型 title | PASS | string |
| data/team_scenario/team_scene_0_50_20.json | 团队自研合成场景：50 红方对 20 蓝方基线拦截 | 第3章 自主场景 / 第5章 实验设置 | 2026-12-11 | 已确认（v1.5 正式方案包定稿） | 类型 rows | PASS | integer |
| data/team_scenario/team_scene_0_50_20.json | 团队自研合成场景：50 红方对 20 蓝方基线拦截 | 第3章 自主场景 / 第5章 实验设置 | 2026-12-11 | 已确认（v1.5 正式方案包定稿） | 类型 columns | PASS | integer |
| data/team_scenario/team_scene_0_50_20.json | 团队自研合成场景：50 红方对 20 蓝方基线拦截 | 第3章 自主场景 / 第5章 实验设置 | 2026-12-11 | 已确认（v1.5 正式方案包定稿） | 类型 P | PASS | array |
| data/team_scenario/team_scene_0_50_20.json | 团队自研合成场景：50 红方对 20 蓝方基线拦截 | 第3章 自主场景 / 第5章 实验设置 | 2026-12-11 | 已确认（v1.5 正式方案包定稿） | 类型 v | PASS | array |
| data/team_scenario/team_scene_0_50_20.json | 团队自研合成场景：50 红方对 20 蓝方基线拦截 | 第3章 自主场景 / 第5章 实验设置 | 2026-12-11 | 已确认（v1.5 正式方案包定稿） | 向量 v | PASS | 维度 20 |
| data/team_scenario/team_scene_0_50_20.json | 团队自研合成场景：50 红方对 20 蓝方基线拦截 | 第3章 自主场景 / 第5章 实验设置 | 2026-12-11 | 已确认（v1.5 正式方案包定稿） | 矩阵 P | PASS | 维度 50x20 |
| data/team_scenario/team_scene_0_50_20.json | 团队自研合成场景：50 红方对 20 蓝方基线拦截 | 第3章 自主场景 / 第5章 实验设置 | 2026-12-11 | 已确认（v1.5 正式方案包定稿） | 有限数值 | PASS | 无 NaN/Inf |
| data/team_scenario/team_scene_1_40_30.json | 团队自研合成场景：干扰与增援动态场景 | 第3章 自主场景 / 第5章 实验设置 | 2026-12-11 | 已确认（v1.5 正式方案包定稿） | 文件存在 | PASS | data/team_scenario/team_scene_1_40_30.json |
| data/team_scenario/team_scene_1_40_30.json | 团队自研合成场景：干扰与增援动态场景 | 第3章 自主场景 / 第5章 实验设置 | 2026-12-11 | 已确认（v1.5 正式方案包定稿） | JSON 可解析 | PASS | parse_constant 已启用 |
| data/team_scenario/team_scene_1_40_30.json | 团队自研合成场景：干扰与增援动态场景 | 第3章 自主场景 / 第5章 实验设置 | 2026-12-11 | 已确认（v1.5 正式方案包定稿） | 必需字段 scenario_id | PASS | 存在 |
| data/team_scenario/team_scene_1_40_30.json | 团队自研合成场景：干扰与增援动态场景 | 第3章 自主场景 / 第5章 实验设置 | 2026-12-11 | 已确认（v1.5 正式方案包定稿） | 必需字段 title | PASS | 存在 |
| data/team_scenario/team_scene_1_40_30.json | 团队自研合成场景：干扰与增援动态场景 | 第3章 自主场景 / 第5章 实验设置 | 2026-12-11 | 已确认（v1.5 正式方案包定稿） | 必需字段 rows | PASS | 存在 |
| data/team_scenario/team_scene_1_40_30.json | 团队自研合成场景：干扰与增援动态场景 | 第3章 自主场景 / 第5章 实验设置 | 2026-12-11 | 已确认（v1.5 正式方案包定稿） | 必需字段 columns | PASS | 存在 |
| data/team_scenario/team_scene_1_40_30.json | 团队自研合成场景：干扰与增援动态场景 | 第3章 自主场景 / 第5章 实验设置 | 2026-12-11 | 已确认（v1.5 正式方案包定稿） | 必需字段 P | PASS | 存在 |
| data/team_scenario/team_scene_1_40_30.json | 团队自研合成场景：干扰与增援动态场景 | 第3章 自主场景 / 第5章 实验设置 | 2026-12-11 | 已确认（v1.5 正式方案包定稿） | 必需字段 v | PASS | 存在 |
| data/team_scenario/team_scene_1_40_30.json | 团队自研合成场景：干扰与增援动态场景 | 第3章 自主场景 / 第5章 实验设置 | 2026-12-11 | 已确认（v1.5 正式方案包定稿） | 类型 scenario_id | PASS | string |
| data/team_scenario/team_scene_1_40_30.json | 团队自研合成场景：干扰与增援动态场景 | 第3章 自主场景 / 第5章 实验设置 | 2026-12-11 | 已确认（v1.5 正式方案包定稿） | 类型 title | PASS | string |
| data/team_scenario/team_scene_1_40_30.json | 团队自研合成场景：干扰与增援动态场景 | 第3章 自主场景 / 第5章 实验设置 | 2026-12-11 | 已确认（v1.5 正式方案包定稿） | 类型 rows | PASS | integer |
| data/team_scenario/team_scene_1_40_30.json | 团队自研合成场景：干扰与增援动态场景 | 第3章 自主场景 / 第5章 实验设置 | 2026-12-11 | 已确认（v1.5 正式方案包定稿） | 类型 columns | PASS | integer |
| data/team_scenario/team_scene_1_40_30.json | 团队自研合成场景：干扰与增援动态场景 | 第3章 自主场景 / 第5章 实验设置 | 2026-12-11 | 已确认（v1.5 正式方案包定稿） | 类型 P | PASS | array |
| data/team_scenario/team_scene_1_40_30.json | 团队自研合成场景：干扰与增援动态场景 | 第3章 自主场景 / 第5章 实验设置 | 2026-12-11 | 已确认（v1.5 正式方案包定稿） | 类型 v | PASS | array |
| data/team_scenario/team_scene_1_40_30.json | 团队自研合成场景：干扰与增援动态场景 | 第3章 自主场景 / 第5章 实验设置 | 2026-12-11 | 已确认（v1.5 正式方案包定稿） | 向量 v | PASS | 维度 30 |
| data/team_scenario/team_scene_1_40_30.json | 团队自研合成场景：干扰与增援动态场景 | 第3章 自主场景 / 第5章 实验设置 | 2026-12-11 | 已确认（v1.5 正式方案包定稿） | 矩阵 P | PASS | 维度 40x30 |
| data/team_scenario/team_scene_1_40_30.json | 团队自研合成场景：干扰与增援动态场景 | 第3章 自主场景 / 第5章 实验设置 | 2026-12-11 | 已确认（v1.5 正式方案包定稿） | 有限数值 | PASS | 无 NaN/Inf |
| docs/experiments/support_tickets_v1/seed_input/benchmark.json | 民用工单种子输入（8 例），用于构建知识种子 | 第3章 数据划分 / 第5章 实验设置 | 2026-11-23 | 已确认 | 文件存在 | PASS | docs/experiments/support_tickets_v1/seed_input/benchmark.json |
| docs/experiments/support_tickets_v1/seed_input/benchmark.json | 民用工单种子输入（8 例），用于构建知识种子 | 第3章 数据划分 / 第5章 实验设置 | 2026-11-23 | 已确认 | JSON 可解析 | PASS | parse_constant 已启用 |
| docs/experiments/support_tickets_v1/seed_input/benchmark.json | 民用工单种子输入（8 例），用于构建知识种子 | 第3章 数据划分 / 第5章 实验设置 | 2026-11-23 | 已确认 | 必需字段 domain | PASS | 存在 |
| docs/experiments/support_tickets_v1/seed_input/benchmark.json | 民用工单种子输入（8 例），用于构建知识种子 | 第3章 数据划分 / 第5章 实验设置 | 2026-11-23 | 已确认 | 必需字段 labels | PASS | 存在 |
| docs/experiments/support_tickets_v1/seed_input/benchmark.json | 民用工单种子输入（8 例），用于构建知识种子 | 第3章 数据划分 / 第5章 实验设置 | 2026-11-23 | 已确认 | 必需字段 cases | PASS | 存在 |
| docs/experiments/support_tickets_v1/seed_input/benchmark.json | 民用工单种子输入（8 例），用于构建知识种子 | 第3章 数据划分 / 第5章 实验设置 | 2026-11-23 | 已确认 | 必需字段 cases.0.id | PASS | 存在 |
| docs/experiments/support_tickets_v1/seed_input/benchmark.json | 民用工单种子输入（8 例），用于构建知识种子 | 第3章 数据划分 / 第5章 实验设置 | 2026-11-23 | 已确认 | 必需字段 cases.0.topic | PASS | 存在 |
| docs/experiments/support_tickets_v1/seed_input/benchmark.json | 民用工单种子输入（8 例），用于构建知识种子 | 第3章 数据划分 / 第5章 实验设置 | 2026-11-23 | 已确认 | 必需字段 cases.0.text | PASS | 存在 |
| docs/experiments/support_tickets_v1/seed_input/benchmark.json | 民用工单种子输入（8 例），用于构建知识种子 | 第3章 数据划分 / 第5章 实验设置 | 2026-11-23 | 已确认 | 类型 domain | PASS | string |
| docs/experiments/support_tickets_v1/seed_input/benchmark.json | 民用工单种子输入（8 例），用于构建知识种子 | 第3章 数据划分 / 第5章 实验设置 | 2026-11-23 | 已确认 | 类型 labels | PASS | object |
| docs/experiments/support_tickets_v1/seed_input/benchmark.json | 民用工单种子输入（8 例），用于构建知识种子 | 第3章 数据划分 / 第5章 实验设置 | 2026-11-23 | 已确认 | 类型 cases | PASS | array |
| docs/experiments/support_tickets_v1/seed_input/benchmark.json | 民用工单种子输入（8 例），用于构建知识种子 | 第3章 数据划分 / 第5章 实验设置 | 2026-11-23 | 已确认 | 类型 cases.0.features | PASS | array |
| docs/experiments/support_tickets_v1/seed_input/benchmark.json | 民用工单种子输入（8 例），用于构建知识种子 | 第3章 数据划分 / 第5章 实验设置 | 2026-11-23 | 已确认 | 有限数值 | PASS | 无 NaN/Inf |
| docs/experiments/support_tickets_v1/seed_input/answers.json | 种子案例编号到类别的映射（8 条） | 第3章 数据划分 | 2026-11-23 | 已确认 | 文件存在 | PASS | docs/experiments/support_tickets_v1/seed_input/answers.json |
| docs/experiments/support_tickets_v1/seed_input/answers.json | 种子案例编号到类别的映射（8 条） | 第3章 数据划分 | 2026-11-23 | 已确认 | JSON 可解析 | PASS | parse_constant 已启用 |
| docs/experiments/support_tickets_v1/seed_input/answers.json | 种子案例编号到类别的映射（8 条） | 第3章 数据划分 | 2026-11-23 | 已确认 | 必需字段 r2-1b871f313273 | PASS | 存在 |
| docs/experiments/support_tickets_v1/seed_input/answers.json | 种子案例编号到类别的映射（8 条） | 第3章 数据划分 | 2026-11-23 | 已确认 | 有限数值 | PASS | 无 NaN/Inf |
| docs/experiments/support_tickets_v1/heldout_input/benchmark.json | 民用工单留出输入（24 例，四类各 6） | 第3章 数据划分 / 第5章 实验设置 | 2026-11-23 | 已确认 | 文件存在 | PASS | docs/experiments/support_tickets_v1/heldout_input/benchmark.json |
| docs/experiments/support_tickets_v1/heldout_input/benchmark.json | 民用工单留出输入（24 例，四类各 6） | 第3章 数据划分 / 第5章 实验设置 | 2026-11-23 | 已确认 | JSON 可解析 | PASS | parse_constant 已启用 |
| docs/experiments/support_tickets_v1/heldout_input/benchmark.json | 民用工单留出输入（24 例，四类各 6） | 第3章 数据划分 / 第5章 实验设置 | 2026-11-23 | 已确认 | 必需字段 domain | PASS | 存在 |
| docs/experiments/support_tickets_v1/heldout_input/benchmark.json | 民用工单留出输入（24 例，四类各 6） | 第3章 数据划分 / 第5章 实验设置 | 2026-11-23 | 已确认 | 必需字段 labels | PASS | 存在 |
| docs/experiments/support_tickets_v1/heldout_input/benchmark.json | 民用工单留出输入（24 例，四类各 6） | 第3章 数据划分 / 第5章 实验设置 | 2026-11-23 | 已确认 | 必需字段 cases | PASS | 存在 |
| docs/experiments/support_tickets_v1/heldout_input/benchmark.json | 民用工单留出输入（24 例，四类各 6） | 第3章 数据划分 / 第5章 实验设置 | 2026-11-23 | 已确认 | 类型 domain | PASS | string |
| docs/experiments/support_tickets_v1/heldout_input/benchmark.json | 民用工单留出输入（24 例，四类各 6） | 第3章 数据划分 / 第5章 实验设置 | 2026-11-23 | 已确认 | 类型 labels | PASS | object |
| docs/experiments/support_tickets_v1/heldout_input/benchmark.json | 民用工单留出输入（24 例，四类各 6） | 第3章 数据划分 / 第5章 实验设置 | 2026-11-23 | 已确认 | 类型 cases | PASS | array |
| docs/experiments/support_tickets_v1/heldout_input/benchmark.json | 民用工单留出输入（24 例，四类各 6） | 第3章 数据划分 / 第5章 实验设置 | 2026-11-23 | 已确认 | 有限数值 | PASS | 无 NaN/Inf |
| docs/experiments/support_tickets_v1/offline/answers.json | 留出案例参考标签（24 条），离线评分只读 | 第5章 离线评分 | 2026-11-23 | 已确认 | 文件存在 | PASS | docs/experiments/support_tickets_v1/offline/answers.json |
| docs/experiments/support_tickets_v1/offline/answers.json | 留出案例参考标签（24 条），离线评分只读 | 第5章 离线评分 | 2026-11-23 | 已确认 | JSON 可解析 | PASS | parse_constant 已启用 |
| docs/experiments/support_tickets_v1/offline/answers.json | 留出案例参考标签（24 条），离线评分只读 | 第5章 离线评分 | 2026-11-23 | 已确认 | 必需字段 r2-13e86ddef3c2 | PASS | 存在 |
| docs/experiments/support_tickets_v1/offline/answers.json | 留出案例参考标签（24 条），离线评分只读 | 第5章 离线评分 | 2026-11-23 | 已确认 | 有限数值 | PASS | 无 NaN/Inf |
| docs/experiments/support_tickets_v1/offline/label_rationales.json | 留出案例标签依据，供资料复核 | 第3章 标签依据 | 2026-11-23 | 已确认 | 文件存在 | PASS | docs/experiments/support_tickets_v1/offline/label_rationales.json |
| docs/experiments/support_tickets_v1/offline/label_rationales.json | 留出案例标签依据，供资料复核 | 第3章 标签依据 | 2026-11-23 | 已确认 | JSON 可解析 | PASS | parse_constant 已启用 |
| docs/experiments/support_tickets_v1/offline/label_rationales.json | 留出案例标签依据，供资料复核 | 第3章 标签依据 | 2026-11-23 | 已确认 | 有限数值 | PASS | 无 NaN/Inf |
| docs/experiments/request_guard_v1/seed_input/benchmark.json | 主诉对照种子输入（5 例） | 第5章 条件复核对照 | 2026-11-23 | 已确认 | 文件存在 | PASS | docs/experiments/request_guard_v1/seed_input/benchmark.json |
| docs/experiments/request_guard_v1/seed_input/benchmark.json | 主诉对照种子输入（5 例） | 第5章 条件复核对照 | 2026-11-23 | 已确认 | JSON 可解析 | PASS | parse_constant 已启用 |
| docs/experiments/request_guard_v1/seed_input/benchmark.json | 主诉对照种子输入（5 例） | 第5章 条件复核对照 | 2026-11-23 | 已确认 | 必需字段 domain | PASS | 存在 |
| docs/experiments/request_guard_v1/seed_input/benchmark.json | 主诉对照种子输入（5 例） | 第5章 条件复核对照 | 2026-11-23 | 已确认 | 必需字段 labels | PASS | 存在 |
| docs/experiments/request_guard_v1/seed_input/benchmark.json | 主诉对照种子输入（5 例） | 第5章 条件复核对照 | 2026-11-23 | 已确认 | 必需字段 cases | PASS | 存在 |
| docs/experiments/request_guard_v1/seed_input/benchmark.json | 主诉对照种子输入（5 例） | 第5章 条件复核对照 | 2026-11-23 | 已确认 | 必需字段 cases.0.id | PASS | 存在 |
| docs/experiments/request_guard_v1/seed_input/benchmark.json | 主诉对照种子输入（5 例） | 第5章 条件复核对照 | 2026-11-23 | 已确认 | 必需字段 cases.0.topic | PASS | 存在 |
| docs/experiments/request_guard_v1/seed_input/benchmark.json | 主诉对照种子输入（5 例） | 第5章 条件复核对照 | 2026-11-23 | 已确认 | 必需字段 cases.0.text | PASS | 存在 |
| docs/experiments/request_guard_v1/seed_input/benchmark.json | 主诉对照种子输入（5 例） | 第5章 条件复核对照 | 2026-11-23 | 已确认 | 类型 domain | PASS | string |
| docs/experiments/request_guard_v1/seed_input/benchmark.json | 主诉对照种子输入（5 例） | 第5章 条件复核对照 | 2026-11-23 | 已确认 | 类型 labels | PASS | object |
| docs/experiments/request_guard_v1/seed_input/benchmark.json | 主诉对照种子输入（5 例） | 第5章 条件复核对照 | 2026-11-23 | 已确认 | 类型 cases | PASS | array |
| docs/experiments/request_guard_v1/seed_input/benchmark.json | 主诉对照种子输入（5 例） | 第5章 条件复核对照 | 2026-11-23 | 已确认 | 类型 cases.0.features | PASS | array |
| docs/experiments/request_guard_v1/seed_input/benchmark.json | 主诉对照种子输入（5 例） | 第5章 条件复核对照 | 2026-11-23 | 已确认 | 有限数值 | PASS | 无 NaN/Inf |
| docs/experiments/request_guard_v1/seed_input/answers.json | 主诉对照种子标签（5 条） | 第5章 条件复核对照 | 2026-11-23 | 已确认 | 文件存在 | PASS | docs/experiments/request_guard_v1/seed_input/answers.json |
| docs/experiments/request_guard_v1/seed_input/answers.json | 主诉对照种子标签（5 条） | 第5章 条件复核对照 | 2026-11-23 | 已确认 | JSON 可解析 | PASS | parse_constant 已启用 |
| docs/experiments/request_guard_v1/seed_input/answers.json | 主诉对照种子标签（5 条） | 第5章 条件复核对照 | 2026-11-23 | 已确认 | 必需字段 req-s01 | PASS | 存在 |
| docs/experiments/request_guard_v1/seed_input/answers.json | 主诉对照种子标签（5 条） | 第5章 条件复核对照 | 2026-11-23 | 已确认 | 有限数值 | PASS | 无 NaN/Inf |
| docs/experiments/request_guard_v1/heldout_input/benchmark.json | 主诉对照留出输入（7 例） | 第5章 条件复核对照 | 2026-11-23 | 已确认 | 文件存在 | PASS | docs/experiments/request_guard_v1/heldout_input/benchmark.json |
| docs/experiments/request_guard_v1/heldout_input/benchmark.json | 主诉对照留出输入（7 例） | 第5章 条件复核对照 | 2026-11-23 | 已确认 | JSON 可解析 | PASS | parse_constant 已启用 |
| docs/experiments/request_guard_v1/heldout_input/benchmark.json | 主诉对照留出输入（7 例） | 第5章 条件复核对照 | 2026-11-23 | 已确认 | 必需字段 domain | PASS | 存在 |
| docs/experiments/request_guard_v1/heldout_input/benchmark.json | 主诉对照留出输入（7 例） | 第5章 条件复核对照 | 2026-11-23 | 已确认 | 必需字段 labels | PASS | 存在 |
| docs/experiments/request_guard_v1/heldout_input/benchmark.json | 主诉对照留出输入（7 例） | 第5章 条件复核对照 | 2026-11-23 | 已确认 | 必需字段 cases | PASS | 存在 |
| docs/experiments/request_guard_v1/heldout_input/benchmark.json | 主诉对照留出输入（7 例） | 第5章 条件复核对照 | 2026-11-23 | 已确认 | 类型 domain | PASS | string |
| docs/experiments/request_guard_v1/heldout_input/benchmark.json | 主诉对照留出输入（7 例） | 第5章 条件复核对照 | 2026-11-23 | 已确认 | 类型 labels | PASS | object |
| docs/experiments/request_guard_v1/heldout_input/benchmark.json | 主诉对照留出输入（7 例） | 第5章 条件复核对照 | 2026-11-23 | 已确认 | 类型 cases | PASS | array |
| docs/experiments/request_guard_v1/heldout_input/benchmark.json | 主诉对照留出输入（7 例） | 第5章 条件复核对照 | 2026-11-23 | 已确认 | 有限数值 | PASS | 无 NaN/Inf |
| docs/experiments/request_guard_v1/offline/answers.json | 主诉对照留出参考答案（7 条） | 第5章 条件复核对照 | 2026-11-23 | 已确认 | 文件存在 | PASS | docs/experiments/request_guard_v1/offline/answers.json |
| docs/experiments/request_guard_v1/offline/answers.json | 主诉对照留出参考答案（7 条） | 第5章 条件复核对照 | 2026-11-23 | 已确认 | JSON 可解析 | PASS | parse_constant 已启用 |
| docs/experiments/request_guard_v1/offline/answers.json | 主诉对照留出参考答案（7 条） | 第5章 条件复核对照 | 2026-11-23 | 已确认 | 必需字段 req-h01 | PASS | 存在 |
| docs/experiments/request_guard_v1/offline/answers.json | 主诉对照留出参考答案（7 条） | 第5章 条件复核对照 | 2026-11-23 | 已确认 | 有限数值 | PASS | 无 NaN/Inf |
| docs/experiments/request_guard_v1/offline/scenarios.json | 主诉对照参考场景，供条件复核读取 | 第5章 条件复核对照 | 2026-11-23 | 已确认 | 文件存在 | PASS | docs/experiments/request_guard_v1/offline/scenarios.json |
| docs/experiments/request_guard_v1/offline/scenarios.json | 主诉对照参考场景，供条件复核读取 | 第5章 条件复核对照 | 2026-11-23 | 已确认 | JSON 可解析 | PASS | parse_constant 已启用 |
| docs/experiments/request_guard_v1/offline/scenarios.json | 主诉对照参考场景，供条件复核读取 | 第5章 条件复核对照 | 2026-11-23 | 已确认 | 有限数值 | PASS | 无 NaN/Inf |

报告引用检查：报告引用 docs/scenario/SCENARIO_DESIGN.md — PASS — 存在
报告引用检查：报告引用 docs/integration/V15_OPTIMIZATION_20261211.md — PASS — 存在
报告引用检查：报告引用 docs/experiments/support_tickets_v1/README.md — PASS — 存在
报告引用检查：报告引用 docs/experiments/request_guard_v1/README.md — PASS — 存在

<!-- AUTO_CHECK_END -->

## 3. 核查记录与闭环说明

1. **原差异 1（实验数据 11 处 SHA-256 不符）— 已查明并解决**
   - 经在 WSL/Linux（LF 原始字节）实测核验，`support_tickets_v1`（6 份）与 `request_guard_v1`（5 份）共 **11/11 文件与各自 `manifest.json` 的 SHA-256 完全一致**，数据零损坏。
   - 原差异系 Windows 客户端开启 `git core.autocrlf=true` 自动将 LF 转为 CRLF 导致（转 CRLF 后 11 处哈希与原排查表逐位吻合）。仓库根目录已新增 `.gitattributes` 锁定 `*.json text eol=lf` 根治该问题。
2. **原差异 2（民用工单临时产物未入库）— 保持预期**
   - `offline_score.json`、`request_cost.json`、`comparison.json`、`invocation_logs/` 属运行期 `tmp/` 产物，不纳入版本库，在 `docs/experiments/EVIDENCE_INDEX.md` 中严格按实际证据口径标注。
3. **原差异 3（团队场景确认状态）— 已定稿闭环**
   - `team_scene_0_50_20.json`（`6ffe46db...`）与 `team_scene_1_40_30.json`（`f2d527fc...`）已确认作为 `v1.5` 正式方案包场景定稿。
