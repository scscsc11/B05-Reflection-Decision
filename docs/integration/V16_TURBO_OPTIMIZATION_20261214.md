# B05 v1.6-turbo 速度冲刺与网关免疫优化说明（2026-12-14）

> 分支：`feat/v1.6-turbo`（基于 `main` `f4a1d8a`）  
> 动因：`v1.5` 提前榜单（12-14）排第 42 名（`57.41`，有效队数 `K = 59`），效果分已逼近数学天花板（`~34.84 / 40`），失分完全在速度排名（约第 43/59 名，`~11.1 / 40`）。

## 1. 根因定位与核心改动

1. **免疫 `LLM_USE_JSON_SCHEMA=1` 语法约束解码 3–5× 降速炸弹（`dev/src/llm_client.py`）**
   - 真实 Qwen3.8-27B 实测：开启 `response_format: json_schema (strict: True)` 时单次请求飙升至 `1,485–1,822 ms`（10 场景额外增加 10–15 s）；对 `processor_reflection` 阶段默认强制关闭 `response_format`，同时保留 `enable_thinking=False` 锁定与 HTTP 400 可选字段自动降级记忆。
2. **12-Token 极简对偶微 JSON 协议 + 启动期纯 TCP/TLS 预握手（`dev/src/processor.py`、`dev/src/main.py`）**
   - 输出从 37 Token 精简为 13–15 Token 单行 JSON `{"s":"g|r|k","f":[id1,id2]}`（`max_output_tokens=24`、`temperature=0.0`），单次真 Qwen 稳态延迟由 `556 ms` 降至 **`313–385 ms`**；
   - 在 `load_scenes` 解析 JSON 期间并发建立纯 TCP/TLS 套接字（零 LLM 请求），消除首场景冷握手延迟；单次等待超时收紧至 `3.2 s` 防止尾延迟雪崩。
3. **Phase-A 零空等 + Phase-B 单轮外科精修（`dev/src/processor.py`、`dev/Dockerfile`）**
   - 取消 `min_overlap_s` 硬阻塞，纯 `y` Frank-Wolfe（~5 ms）立即发 LLM，LLM 返回后当毫秒跳出 Phase-A；
   - 大场景后置精修从 2 轮重 tabu（+530 ms）改为 1 轮对偶缺口定向重启 + 55 ms tabu + 30 ms 2/3-opt（仅在 `duality_gap > 1.8%` 且显式启用多轮时解锁第 2 轮），离线纯 CPU 总耗时从 `5.70 s` 压缩至 **`1.586 s`**。

## 2. 实测对比（官方 10 自测场景）

| 版本 | 10 场景 P2 (真) | 折算效果分 `/40` | 离线 fake 耗时 | 真实 Qwen 总耗时（双恶劣环境） | 800×300 压力 |
| --- | ---: | ---: | ---: | ---: | ---: |
| v1.5 | 54,209–54,222 | 34.839 | 5.703 s | 11.4–17.6 s（`JSON_SCHEMA=1` 时 ~23 s） | 1,180 ms |
| **v1.6-turbo** | **54,137.9** | **34.814**（-0.025） | **1.586 s**（3.6×） | **5.761 s**（`500×200` 仅 0.51–0.56 s） | **263 ms**（4.5×） |

- 双重恶劣环境注入（`LLM_ENABLE_THINKING=1`、`LLM_USE_JSON_SCHEMA=1`、`LLM_MAX_OUTPUT_TOKENS=512`）：**10/10** `finish_reason=stop`，**10/10** `P2 > P1`，`P1/P2 ∈ [98.2%, 99.4%]`（`λ = 1` 无惩罚）。
- 回归与压测：**81/81** 单元测试通过，**6/6** 极端隐藏压力场景全过。
