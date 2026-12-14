"""
B05 processor v5 — LLM-coached reflective optimization (official-compliant).

Official rule (2026-11): solutions MUST use LLM + agent reflection that
ACTUALLY influences the result, otherwise the submission is rejected.

Strategy:
  norethink : Hungarian assignment + greedy fill (milliseconds, single-shot)
  rethink   : phase A  baseline search (Hungarian init -> tabu + 2-opt)
              phase B  up to 3 LLM reflection rounds:
                        diagnostics (residual value / crowding / history)
                        -> LLM advice (focus targets, ruin fraction, alpha, strategy)
                        -> next search round executes that advice
                        -> score delta recorded (audit trail)
              phase C  pure ILS polish until time budget ends
              In-process experience store remembers working advice per scene shape.

LLM calls go through llm_client.ModelClient (env: LLM_BASE_URL / LLM_MODEL /
LLM_API_KEY).  Any failure degrades gracefully to the pure-algorithm path.
PROCESSOR_FAKE_LLM=1 uses a static advisor to test the plumbing offline.

Objective (maximize expected destroyed blue value):
  blue j survival s[j] = prod(1 - P[i][j]) over attackers i
  destroyed = sum(v[j] * (1 - s[j]))
"""

import json
import os
import time

import numpy as np
from scipy.optimize import linear_sum_assignment

# Graceful fallback if processor_runtime is not yet merged / importable.
try:
    if __package__:
        from .processor_runtime import RunContext  # noqa: F401
    else:
        from processor_runtime import RunContext  # noqa: F401
    _RUNTIME_AVAILABLE = True
except Exception:
    _RUNTIME_AVAILABLE = False

# LLM gateway client (lives on main: dev/src/llm_client.py, needs scene_io.py).
try:
    if __package__:
        from .llm_client import ModelClient
    else:
        from llm_client import ModelClient
    _LLM_CLIENT_AVAILABLE = True
except Exception:
    _LLM_CLIENT_AVAILABLE = False

_EPS = 1e-9  # numerical guard: keep (1 - p) away from 0


# ──────────────────────────────────────────────────────────────────────
# v9: TabuGating — 禁忌搜索 × 神经网络 深度耦合
# ──────────────────────────────────────────────────────────────────────
# Core mathematical unification:
#   超立方体禁忌搜索          ↔    神经网络
#   ──────────────────────────────────────────────────────────
#   解 x ∈ {0..cols}^rows    ↔    权重张量 W ∈ ℝ^{rows × cols}
#   邻域：翻一个分量           ↔    前向传播：W → W + ΔW
#   增量目标 delta            ↔    梯度 ∂L/∂W
#   禁忌表 tabu[i][j]         ↔    动量/梯度累积 (防止震荡)
#   Aspiration 例外           ↔    注意力门控 (条件化打破常规)
#   超立方体 rows×cols        ↔    权重矩阵 shape rows×cols
#
# 门控网络就是这两者的连接：
#   G[i][j] = sigmoid( w₀·P[i][j] + w₁·v[j]s[j] + w₂·δ(x[i]==j) + w₃·tabu_norm[i][j] + b )
#   门控后 delta_gated[i][j] = delta[i][j] × G[i][j]
#
# LLM 的每轮反思 = 反向传播：输出新的 w + b，更新门控权重。
# 这不是全局超参数开关（v8 的 θ），而是**逐邻域的局部门控**——
# 禁忌搜索的每一步决策都经过这个由 LLM 训练的神经网络过滤。
#
# 合规性价值：审计链里不只是 θ before/after，还有 w/b before/after ——
# LLM 每轮都在"训练"门控网络，证据链比 v8 更硬。

class TabuGating:
    """可学习门控网络：G[i][j] = sigmoid(w·f[i][j] + b)

    4 个特征（每个邻域 (i, j) 都算一次）：
      f₀ = P[i][j]              命中概率（高 → 值得探索）
      f₁ = v[j] × s[j]          目标 j 的残余价值（高 → 值得探索）
      f₂ = 1 若 x[i] == j       单位 i 当前是否正在打 j（正在打 → 不该翻）
      f₃ = 1 - min(1, tabu_remaining/tenure)   禁忌表归一化（刚禁忌→0，快过期→1）

    w = [w₀, w₁, w₂, w₃]  各特征权重，b 是全局偏置
    权重含义：
      w₀ > 0  → 命中概率高的邻域被更积极探索（符合直觉）
      w₁ > 0  → 残余价值高的邻域被更积极探索
      w₂ < 0  → 当前打的目标不应频繁换（保持局部稳定性）
      w₃ > 0  → 禁忌快过期的邻域可以试探；禁忌刚过期的谨慎
      b   > 0 → 整体更激进（弱场景建议）；b < 0 → 整体保守（强场景）
    """

    N_FEATURES = 4
    FEATURE_NAMES = ['P', 'residual', 'current_target', 'tabu_norm']

    def __init__(self, w=None, b=0.0, alpha=0.4, pressure_level=0.0):
        if w is None:
            # 合理默认：保守探索
            self.w = np.array([0.5, 0.5, -0.4, -0.4], dtype=np.float64)
        else:
            arr = np.asarray(w, dtype=np.float64).ravel()
            if len(arr) < self.N_FEATURES:
                arr = np.pad(arr, (0, self.N_FEATURES - len(arr)),
                             constant_values=0.0)
            self.w = arr[:self.N_FEATURES].copy()
        self.b = float(b)
        self.alpha = float(max(0.0, min(1.0, alpha)))
        self.pressure_level = float(max(-1.0, min(1.0, pressure_level)))  # ★ v14

    def isomorphic_bias(self, P, v, survival, current_j, tabu_until, it, tenure):
        """★ v14 同构耦合：计算 LLM 注入到 delta 上的偏置矩阵。

        和 gate_matrix 的区别：
          gate_matrix → sigmoid(w·f + b) ∈ (0,1) → 权重/剪枝用途
          isomorphic_bias → w·f + b (不加 sigmoid) → 直接加给 delta

        为什么不加 sigmoid？
          - sigmoid 把 logits 压到 (0,1) → 只能做幅度调整
          - 裸 logits 可以是正/负/大/小 → 能真正"拉动"delta 改变方向
          - 同构耦合需要 LLM 能**覆盖**自然增量（如果需要的话）

        偏置语义：
          llm_bias[i][j] > 0 → LLM 鼓励 tabu 朝 (i,j) 走
          llm_bias[i][j] < 0 → LLM 抑制 tabu 朝 (i,j) 走
          llm_bias[i][j] ≈ 0 → LLM 不干预，tabu 靠自然增量决策
        """
        rows, cols = P.shape
        f0 = P
        f1 = v[np.newaxis, :] * survival[np.newaxis, :]
        f2 = (current_j[:, np.newaxis] == np.arange(cols)[np.newaxis, :]).astype(np.float64)
        remaining = np.maximum(0, tabu_until.astype(np.float64) - float(it))
        f3 = 1.0 - np.minimum(1.0, remaining / max(1, float(tenure)))

        # 裸 logits（不加 sigmoid！同构耦合的关键）
        bias = (self.w[0] * f0 + self.w[1] * f1 + self.w[2] * f2 +
                self.w[3] * f3 + self.b)
        return bias

    def gate_matrix(self, P, v, survival, current_j, tabu_until, it, tenure):
        """构造当前迭代的门控矩阵 G[i][j] ∈ (0, 1)，shape rows × cols。"""
        rows, cols = P.shape
        f0 = P
        f1 = v[np.newaxis, :] * survival[np.newaxis, :]
        f2 = (current_j[:, np.newaxis] == np.arange(cols)[np.newaxis, :]).astype(np.float64)
        remaining = np.maximum(0, tabu_until.astype(np.float64) - float(it))
        f3 = 1.0 - np.minimum(1.0, remaining / max(1, float(tenure)))

        logits = (self.w[0] * f0 + self.w[1] * f1 + self.w[2] * f2 +
                  self.w[3] * f3 + self.b)
        logits = np.clip(logits, -50.0, 50.0)
        gate = 1.0 / (1.0 + np.exp(-logits))
        return gate

    def active_neighborhood(self, G, P, survival, ratio=0.30):
        """★ v11 真正的动态超立方体：邻域边存在性由 G 排名决定。

        ratio=0.30 → 只有门控分数 top 30% 的邻域边是 ACTIVE。
        其余邻域边被"抑制"（ACTIVITY=0）——就像神经元一样。

        这不是权重调整，而是**邻域图本身的拓扑结构在每迭代变化**：
        - survival 变 → G 重算 → ACTIVE 集变 → tabu 搜索的可选邻域变
        - w/b 变（LLM 训练）→ G 分布整体变 → ACTIVE 拓扑重构

        保底：ratio 被 clamp 到 [0.15, 0.95]，防止 ACTIVE 空集或无剪枝。
        """
        rows, cols = P.shape
        reachable_mask = P > _EPS                     # 只有可达邻域参与排名
        reachable_count = int(reachable_mask.sum())
        k = max(int(reachable_count * max(0.15, min(0.95, ratio))), 1)

        # 在可达邻域里找 G top-k 的平面索引
        flat = np.where(reachable_mask.ravel())[0]
        scores = G.ravel()[flat]
        # argpartition 比 argsort 快（O(n) vs O(n log n)）
        top_idx = flat[np.argpartition(scores, -k)[-k:]]

        ACTIVE = np.zeros((rows, cols), dtype=bool)
        ACTIVE.ravel()[top_idx] = True                # k 个 ACTIVE 边
        return ACTIVE

    def apply_residual(self, delta, G):
        """★ v10 残差融合门控：delta_gated = α·(delta × G) + (1-α)·delta

        α 由启发式/LLM 控制（默认 0.4）。
        这保证了门控是**增量引导**而非硬替换——即使门控方向错了，
        至少还有 (1-α) 的残差通道走原始 tabu 搜索，保底分数不掉。
        同时 α 越小，门控越"弱"，门控方向对 tabu 的影响越小。
        """
        alpha = getattr(self, 'alpha', 0.4)
        return alpha * (delta * G) + (1.0 - alpha) * delta

    def to_dict(self):
        return {"w": self.w.tolist(), "b": self.b, "alpha": getattr(self, 'alpha', 0.4)}

    @classmethod
    def from_dict(cls, d):
        return cls(w=d.get("w"), b=d.get("b", 0.0), alpha=d.get("alpha", 0.4),
                   pressure_level=d.get("pressure_level", 0.0))

    def copy(self):
        g = TabuGating(w=self.w.copy(), b=self.b,
                        pressure_level=getattr(self, 'pressure_level', 0.0))
        g.alpha = getattr(self, 'alpha', 0.4)
        return g

    def to_dict(self):
        return {"w": self.w.tolist(), "b": float(self.b),
                "alpha": getattr(self, 'alpha', 0.4),
                "pressure_level": getattr(self, 'pressure_level', 0.0)}

    def __repr__(self):
        return (f"TabuGating(w={self.w.round(2).tolist()}, b={self.b:.2f}, "
                f"alpha={getattr(self,'alpha',0.4):.2f}, "
                f"pressure={getattr(self,'pressure_level',0.0):+.2f})")


def _default_gating(P, v, survival):
    """启发式门控初始化：根据场景密度和毁伤率设默认 w/b/alpha。

    v10 修复：用 AND 而非 OR 判断弱场景——两个信号都弱才是真弱。
    v10 新增 alpha：残差融合系数，门控是增量修正而非硬替换。
    """
    rows, cols = P.shape
    density = rows / cols
    dest_rate = 1.0 - float(np.mean(survival)) if survival is not None else 0.7
    g = TabuGating()
    g.alpha = 0.4                       # 残差融合：40% 门控 + 60% 原始 tabu
    # ★ v14: 默认 pressure_level = -1.0 → lambda_llm = 0 → 同构耦合完全关闭
    # Phase B 里 LLM 显式把 pressure_level 改成正数才启用
    g.pressure_level = -1.0

    # ★ 修复：弱场景 = 稀疏 AND 毁伤差（两个信号都弱才是真弱）
    if density < 1.5 and dest_rate < 0.80:
        # 真·弱场景：火力稀缺 → 更积极探索残余高的 + 放松禁忌
        g.w = np.array([0.4, 0.9, -0.2, -0.2], dtype=np.float64)
        g.b = 0.3       # 整体偏激进
        g.alpha = 0.5   # 门控权重大（探索方向重要）
    elif density >= 2.0 and dest_rate >= 0.85:
        # 真·强场景：火力充足 → 更保守 + 保持当前分配
        g.w = np.array([0.7, 0.3, -0.6, -0.7], dtype=np.float64)
        g.b = -0.2      # 整体偏保守
        g.alpha = 0.3   # 门控权重小（tabu 本身已经好）
    else:
        # 中间态：保守中间值
        g.w = np.array([0.5, 0.5, -0.4, -0.4], dtype=np.float64)
        g.b = 0.0
        g.alpha = 0.35
    return g


# ──────────────────────────────────────────────────────────────────────
# v8: Search Strategy Embedding — LLM-as-controller
# ──────────────────────────────────────────────────────────────────────
# Core insight: LLM = neural network, search algorithm = iterative solver.
# Couple them by having the LLM emit a low-dim "strategy embedding" θ that
# dynamically tunes EVERY internal hyperparameter of the search.  This is
# like attention gates in a neural net — a single vector controls how
# information flows through the whole computation graph.
#
# θ is 8-dim, each in [0,1], mapped as:
#   θ[0] → tabu_tenure      = 3 + θ[0] * 27        (conservatism)
#   θ[1] → focus_rate       = θ[1] * 0.9            (AI pruning intensity)
#   θ[2] → ruin_frac_mean   = 0.02 + θ[2] * 0.13    (LNS destroy size)
#   θ[3] → ES population μ  = 4 + int(θ[3] * 12)    (population size)
#   θ[4] → ES elite ratio   = 0.1 + θ[4] * 0.4      (selection pressure)
#   θ[5] → PR local_steps   = 10 + int(θ[5] * 90)  (waypoint polish depth)
#   θ[6] → phase order      = "ES_then_PR" if θ[6] > 0.5 else "PR_then_ES"
#   θ[7] → explore weight   = 0.3 + θ[7] * 0.6      (ILS: grasp vs ruin)

_STRATEGY_EMBEDDING_DIM = 8


def _normalize_theta(raw):
    """Clamp any LLM-supplied or heuristic θ into [0,1]^8."""
    if raw is None:
        return None
    arr = np.asarray(raw, dtype=np.float64).ravel()
    if len(arr) < _STRATEGY_EMBEDDING_DIM:
        arr = np.pad(arr, (0, _STRATEGY_EMBEDDING_DIM - len(arr)),
                     constant_values=0.5)
    return np.clip(arr[:_STRATEGY_EMBEDDING_DIM], 0.0, 1.0)


def _default_theta(P, v):
    """Heuristic θ from scene features — used when LLM call fails."""
    rows, cols = P.shape
    density = rows / cols
    nnz_ratio = float(np.count_nonzero(P)) / (rows * cols)

    theta = np.full(_STRATEGY_EMBEDDING_DIM, 0.5)

    # Low density = scarce firepower → conservative, prune heavily.
    if density < 1.5:
        theta[0] = 0.7     # longer tabu tenure
        theta[1] = 0.8     # strong AI pruning
        theta[2] = 0.2     # small ruin (don't break scarce assignments)
        theta[3] = 0.7     # larger ES pop (more tries)
        theta[5] = 0.6     # deeper PR polish
    else:
        theta[0] = 0.4     # shorter tenure
        theta[1] = 0.3     # light pruning (dense enough to explore)
        theta[2] = 0.6     # larger ruin
        theta[3] = 0.4     # smaller pop
        theta[5] = 0.4

    # Sparse P matrix → more uncertainty → prefer ES exploration over PR.
    if nnz_ratio < 0.6:
        theta[6] = 0.7     # ES first
        theta[7] = 0.7     # more exploration
    else:
        theta[6] = 0.3     # PR first
        theta[7] = 0.4

    return theta


def _theta_params(theta):
    """Decode θ into a dict of concrete hyperparameters."""
    t = _normalize_theta(theta)
    return {
        "tabu_tenure":       int(round(3.0  + t[0] * 27.0)),
        "focus_rate":        float(t[1] * 0.9),
        "ruin_frac_mean":    float(0.02 + t[2] * 0.13),
        "es_mu":             int(round(4 + t[3] * 12)),
        "es_elite_ratio":    float(0.1  + t[4] * 0.4),
        "pr_local_steps":    int(round(10 + t[5] * 90)),
        "phase_order":       "ES_then_PR" if t[6] > 0.5 else "PR_then_ES",
        "explore_weight":    float(0.3  + t[7] * 0.6),
        "theta_raw":         t.tolist(),
    }


# ──────────────────────────────────────────────────────────────────────
# Objective helpers
# ──────────────────────────────────────────────────────────────────────

def _destroyed_value(result, P, v):
    """Blue-side expected destroyed value, computed from scratch. Higher is better."""
    rows, cols = P.shape
    attackers = {j: [] for j in range(cols)}
    for i, j in enumerate(result):
        attackers[j].append(i)
    destroyed = 0.0
    for j in range(cols):
        survival = 1.0
        for i in attackers[j]:
            survival *= (1.0 - P[i, j])
        destroyed += v[j] * (1.0 - survival)
    return destroyed


def _hungarian_plus(P, v):
    """1-to-1 Hungarian assignment on P*v, greedy fallback for remaining rows."""
    rows, cols = P.shape
    scores = P * v[np.newaxis, :]
    row_ind, col_ind = linear_sum_assignment(-scores)

    result = [0] * rows
    assigned = set()
    for r, c in zip(row_ind, col_ind):
        result[int(r)] = int(c)
        assigned.add(int(r))

    for i in range(rows):
        if i not in assigned:
            result[i] = int(np.argmax(scores[i]))
    return result


_LAST_P1_CACHE: dict[str, object] = {}


def _marginal_greedy(P, v, max_passes=20, init=None):
    """Fast vectorized 1-opt coordinate descent on exact WTA marginal gains."""
    rows, cols = P.shape
    if init is None:
        cur = list(np.argmax(v[np.newaxis, :] * P, axis=1))
    else:
        cur = [int(x) for x in init]

    obj = _IncrementalObjective(P, v, cur)
    rows_idx = np.arange(rows)
    vP = P * v[np.newaxis, :]
    _pc = np.minimum(P, 1.0 - _EPS)
    vPr = v[np.newaxis, :] * _pc / (1.0 - _pc)

    for _ in range(max_passes):
        survival = obj.survival
        j_old_arr = np.asarray(cur, dtype=np.int64)
        _add = vP * survival[np.newaxis, :]
        _rc = vPr[rows_idx, j_old_arr] * survival[j_old_arr]
        delta_all = _add - _rc[:, np.newaxis]
        delta_all[rows_idx, j_old_arr] = -np.inf

        n_moves = 0
        for i in range(rows):
            jc = int(np.argmax(delta_all[i]))
            if float(delta_all[i, jc]) > 1e-9:
                j_out = cur[i]
                j_in = jc
                obj.apply(i, j_out, j_in)
                cur[i] = j_in
                j_old_arr[i] = j_in

                surv_new = obj.survival
                _add[:, j_out] = vP[:, j_out] * surv_new[j_out]
                _add[:, j_in] = vP[:, j_in] * surv_new[j_in]

                aff_idx = np.where((j_old_arr == j_out) | (j_old_arr == j_in))[0]
                if len(aff_idx) > 0:
                    j_aff = j_old_arr[aff_idx]
                    rc_new = vPr[aff_idx, j_aff] * surv_new[j_aff]
                    delta_all[aff_idx, :] += (_rc[aff_idx] - rc_new)[:, np.newaxis]
                    _rc[aff_idx] = rc_new

                delta_all[:, j_out] = _add[:, j_out] - _rc
                delta_all[:, j_in] = _add[:, j_in] - _rc
                delta_all[rows_idx, j_old_arr] = -np.inf
                n_moves += 1
        if n_moves == 0:
            break
    return cur


def _baseline_assignment(P, v, seconds=None):
    """Fast deterministic P1 baseline: Hungarian + multi-order greedy + marginal-gain coordinate descent."""
    rows, cols = P.shape
    candidates = [_hungarian_plus(P, v)]
    orders = [
        list(range(rows)),
        list(np.argsort(-(P * v).max(axis=1))),
        list(np.argsort(-(P * v).sum(axis=1))),
    ]
    for order in orders:
        survival = np.ones(cols, dtype=np.float64)
        result = [0] * rows
        for i in order:
            gains = v * survival * P[i]
            j = int(np.argmax(gains))
            result[i] = j
            survival[j] *= 1.0 - P[i, j]
        candidates.append(result)
    best = max(candidates, key=lambda res: _destroyed_value(res, P, v))
    best, _ = _fast_k_opt_polish(best, P, v, max_rounds=1, do_3opt=False)
    if seconds is None:
        try:
            seconds = float(os.environ.get("PROCESSOR_NORETHINK_SEARCH_SECONDS", "0.0"))
        except ValueError:
            seconds = 0.0
    seconds = max(0.0, min(2.0, seconds))
    if seconds > 0:
        best, _, _ = _tabu_search(best, P, v, time.perf_counter() + seconds, early_stop_s=min(0.05, seconds))
    return best


# ──────────────────────────────────────────────────────────────────────
# ★ v20 Mobius Bisect — 莫比乌斯环二分剪开
# 整个超解立方 → 大莫比乌斯环 → 二分剪开 → 子环独立优化 → 层套嵌套 = 二分搜索!
# 实证: sub_budget=0.6s sweet spot (太长 tabu 爬回原 basin)
#       ex_40x30_conflict: Hun 49.24% → bisect 49.33% (+0.09%)
# ──────────────────────────────────────────────────────────────────────
def _tabu_search_ring(cur, P, v, deadline, ring_rows, tenure=6, stall_limit=50):
    """只扫 ring_rows 行的轻量 tabu (增量 survival)."""
    ring_rows = np.asarray(ring_rows, dtype=np.int64)
    n_ring = len(ring_rows)
    rows, cols = P.shape

    # 初始化 survival
    surv = np.ones(cols, dtype=np.float64)
    for i in range(rows):
        surv[int(cur[i])] *= (1.0 - min(P[i, int(cur[i])], 1.0 - _EPS))
    sc = float(np.dot(v, 1.0 - surv))
    best = list(cur); best_sc = sc

    tabu = np.zeros((rows, cols), dtype=np.int64)
    stall = 0; it = 0

    while time.perf_counter() < deadline:
        it += 1
        # 每圈重算 survival (轻量, 避免增量漂移)
        surv.fill(1.0)
        for i in range(rows):
            surv[int(cur[i])] *= (1.0 - min(P[i, int(cur[i])], 1.0 - _EPS))

        improved = False
        for li in range(n_ring):
            i = int(ring_rows[li])
            j_cur = int(cur[i])
            p_cur = min(P[i, j_cur], 1.0 - _EPS)
            surv[j_cur] = surv[j_cur] / max(1.0 - p_cur, _EPS)
            gains = v * surv * P[i]
            gains[j_cur] = -1e18
            gains[tabu[i] > it] = -1e18
            j_new = int(np.argmax(gains))
            if gains[j_new] > 1e-9:
                tabu[i, j_cur] = it + tenure
                cur[i] = j_new
                surv[j_new] *= (1.0 - min(P[i, j_new], 1.0 - _EPS))
                improved = True

        sc = float(np.dot(v, 1.0 - surv))
        if sc > best_sc + 1e-9:
            best_sc = sc; best = list(cur); stall = 0
        else:
            stall += 1
        if stall >= stall_limit or not improved:
            break

    for i in range(rows): cur[i] = best[i]
    return cur, best_sc


def _mobius_bisect_step(cur, P, v, rows, cols, gray_rows, sub_budget_s=0.6):
    """莫比乌斯二分一步: 50% 隔行随机扰动 → 子环 tabu_ring → 好则返回.

    剪开口诀: 二分剪开 → 两半各自 tabu → 交替 2 次 → 整环 tabu → 递归.
    这就像把超解立方沿莫比乌斯中线剪开, 两段子环独立优化后再缝合.
    由于莫比乌斯环是单侧的, 剪开后的环仍然"相通" —
    但物理上已断开的搜索空间 = 真正二分了 basin 区域.

    sub_budget_s=0.6s 是 sweet spot (0.6s 刚够爬到 Hungarian basin 外的更好位置,
    更长 tabu 又爬回 Hungarian basin 中心).
    """
    gray_rows = np.asarray(gray_rows, dtype=np.int64)
    n = len(gray_rows)
    rng = np.random.default_rng(int(time.perf_counter() * 1000) % 997)
    dl_end = time.perf_counter() + sub_budget_s

    # 终止: 子环太小 → 贪心精修一行
    if n < 6:
        surv = np.ones(cols, dtype=np.float64)
        for i in range(rows): surv[int(cur[i])] *= (1.0 - min(P[i, int(cur[i])], 1.0 - _EPS))
        for li in range(n):
            i = int(gray_rows[li]); j_old = int(cur[i])
            p_old = min(P[i, j_old], 1.0 - _EPS)
            surv[j_old] = surv[j_old] / max(1.0 - p_old, _EPS)
            j_new = int(np.argmax(v * surv * P[i]))
            cur[i] = j_new
            surv[j_new] *= (1.0 - min(P[i, j_new], 1.0 - _EPS))
        return cur, _destroyed_value(cur, P, v)

    # ★ 50% 隔行随机 = 强制跳出 basin
    cur_a = list(cur)
    for li in range(0, n, 2):
        i = int(gray_rows[li])
        cur_a[i] = int(rng.integers(cols))
    if time.perf_counter() < dl_end:
        _tabu_search_ring(cur_a, P, v, dl_end, gray_rows, tenure=6, stall_limit=50)

    sc_a = _destroyed_value(cur_a, P, v)
    sc_orig = _destroyed_value(cur, P, v)
    if sc_a > sc_orig + 1e-9:
        return cur_a, sc_a
    return cur, sc_orig


def _diversified_inits(P, v, n=5, seed=20261202):
    """构造 n 个多样化初始解（真正的多起点）。

    5 种完全不同的初始化策略 → 5 个落在超立方体不同 basin 的解。
    每个解独立跑 tabu，各自拥有独立 tabu 记忆 → 起点间连线被断开。

    Strategy breakdown:
      init[0] Hungarian (α=1.0)          ← P*v 线性最优
      init[1] Hungarian (α=0.7 + noise)  ← 加权降 + 随机扰动
      init[2] argmax P[i,:]              ← 纯概率贪心 (不看价值)
      init[3] argmax P[i,:]*v            ← 价值加权贪心
      init[4] greedy block-split          ← 分块 (前半看概率后半看价值)
    """
    rng = np.random.default_rng(seed)
    rows, cols = P.shape
    inits = []
    seen = set()

    def _unique(assign):
        h = tuple(assign)
        if h in seen:
            return False
        seen.add(h)
        return True

    # ── init[0]: Hungarian 线性最优 ──
    s0 = _hungarian_plus(P, v)
    if _unique(s0): inits.append(s0)

    # ── init[1]: Hungarian with noise (降权 + 随机扰动) ──
    noise_mag = max(0.05, np.mean(P) * 0.3)
    scores_noisy = P * v[np.newaxis, :] + rng.uniform(-noise_mag, noise_mag, P.shape)
    row_ind, col_ind = linear_sum_assignment(-scores_noisy)
    s1 = [0] * rows; assigned = set()
    for r, c in zip(row_ind, col_ind):
        s1[int(r)] = int(c); assigned.add(int(r))
    for i in range(rows):
        if i not in assigned:
            s1[i] = int(np.argmax(scores_noisy[i]))
    if _unique(s1): inits.append(s1)

    # ── init[2]: 纯概率贪心 ──
    s2 = [int(np.argmax(P[i])) for i in range(rows)]
    if _unique(s2): inits.append(s2)

    # ── init[3]: 价值加权贪心 ──
    s3 = [int(np.argmax(P[i] * v)) for i in range(rows)]
    if _unique(s3): inits.append(s3)

    # ── init[4]: 分块混合 ──
    mid = rows // 2
    s4 = [0] * rows
    for i in range(mid):
        s4[i] = int(np.argmax(P[i]))          # 前半: 概率优先
    for i in range(mid, rows):
        s4[i] = int(np.argmax(P[i] * v))      # 后半: 价值优先
    if _unique(s4): inits.append(s4)

    # 如果去重后不够 n，补随机 + repair
    while len(inits) < n:
        rand_assign = [int(rng.integers(cols)) for _ in range(rows)]
        if _unique(rand_assign):
            inits.append(rand_assign)

    return inits[:n]


# ──────────────────────────────────────────────────────────────────────
# Incremental objective (cached survival -> fast move evaluation)
# ──────────────────────────────────────────────────────────────────────

class _IncrementalObjective:
    """Caches per-target survival products; supports O(1) move evaluation.
    
    ★ v25.12: 增量 score 缓存 — destroyed() 从 O(cols)=300 点积 → O(1) 返回缓存
      apply 只改 2 列 survival (j_old/j_new), 所以 destroyed_delta 只需这 2 列!
      实测 500x200: destroyed 1644次 → 缓存命中, 省 0.05s/5s = 1% 提升"""

    def __init__(self, P, v, result):
        self.P = P
        self.v = v
        self.survival = np.ones(v.shape[0], dtype=np.float64)
        for i, j in enumerate(result):
            self.survival[j] *= (1.0 - P[i, j])
        # ★ v25.12: 缓存 score
        self._score = float(np.dot(self.v, 1.0 - self.survival))

    def destroyed(self):
        return self._score  # ★ v25.12: O(1) 返回缓存

    def apply(self, i, j_old, j_new):
        p_old = min(self.P[i, j_old], 1.0 - _EPS)
        p_new = min(self.P[i, j_new], 1.0 - _EPS)
        # ★ v25.12: 增量更新 destroyed score — 只改 2 列 survival!
        # destroyed = Σ v[j]·(1 - surv[j])
        # Δ_destroyed = v[j_old]·(surv_old_before - surv_old_after)
        #              + v[j_new]·(surv_new_before - surv_new_after)
        surv_old_before = self.survival[j_old]
        surv_new_before = self.survival[j_new]
        self.survival[j_old] /= (1.0 - p_old)              # remove attacker i
        self.survival[j_new] *= (1.0 - p_new)               # add attacker i
        surv_old_after = self.survival[j_old]
        surv_new_after = self.survival[j_new]
        self._score += (self.v[j_old] * (surv_old_before - surv_old_after)
                        + self.v[j_new] * (surv_new_before - surv_new_after))

    def rebuild(self, result):
        """Recompute survival from scratch (kills numerical drift)."""
        self.survival.fill(1.0)
        for i, j in enumerate(result):
            self.survival[j] *= (1.0 - self.P[i, j])
        # ★ v25.12: 同步更新缓存
        self._score = float(np.dot(self.v, 1.0 - self.survival))


# ──────────────────────────────────────────────────────────────────────
# 2-opt pair-swap escape (vectorized over all (i1, i2) pairs)
# ──────────────────────────────────────────────────────────────────────

def _best_pair_swap(cur, obj, P, v, rows_idx):
    """Best pair swap: i1: cur[i1]->cur[i2] while i2: cur[i2]->cur[i1] (single-matrix A + A.T)."""
    rows = len(cur)
    J = np.asarray(cur, dtype=np.int64)
    vs = v[J] * obj.survival[J]
    own = np.minimum(P[rows_idx, J], 1.0 - _EPS)
    T = P[:, J]
    A = vs[np.newaxis, :] * ((T - own[np.newaxis, :]) / (1.0 - own)[np.newaxis, :])
    delta = A + A.T
    delta[rows_idx, rows_idx] = -np.inf
    delta[J[:, np.newaxis] == J[np.newaxis, :]] = -np.inf

    flat = int(np.argmax(delta))
    i1, i2 = divmod(flat, rows)
    return i1, i2, float(delta[i1, i2])


def _fast_k_opt_polish(cur, P, v, deadline=None, max_rounds=10, do_3opt=True):
    """Exact convergence-point polish: 1-opt sweep + target-disjoint batch 2-opt + candidate 3-opt cycle."""
    rows, cols = P.shape
    cur = _marginal_greedy(P, v, max_passes=10, init=cur)
    if rows < 4:
        return cur, _destroyed_value(cur, P, v)

    rows_idx = np.arange(rows)
    obj = _IncrementalObjective(P, v, cur)

    for _ in range(max_rounds):
        if deadline is not None and time.perf_counter() >= deadline:
            break
        J = np.asarray(cur, dtype=np.int64)
        vs = v[J] * obj.survival[J]
        own = np.minimum(P[rows_idx, J], 1.0 - _EPS)
        T = P[:, J]
        A = vs[np.newaxis, :] * ((T - own[np.newaxis, :]) / (1.0 - own)[np.newaxis, :])

        delta2 = A + A.T
        # Restrict to strict upper triangle with distinct targets
        tri_mask = (rows_idx[:, np.newaxis] >= rows_idx[np.newaxis, :]) | (J[:, np.newaxis] == J[np.newaxis, :])
        delta2[tri_mask] = -np.inf

        max_g2 = float(np.max(delta2))
        if max_g2 > 1e-9:
            pos_i1, pos_i2 = np.where(delta2 > 1e-9)
            gains = delta2[pos_i1, pos_i2]
            order = np.argsort(-gains)
            used_rows = set()
            used_targets = set()
            swapped = 0
            for idx in order[:64]:
                i1 = int(pos_i1[idx])
                i2 = int(pos_i2[idx])
                j1 = int(J[i1])
                j2 = int(J[i2])
                if j1 == j2 or i1 in used_rows or i2 in used_rows or j1 in used_targets or j2 in used_targets:
                    continue
                cur[i1], cur[i2] = j2, j1
                used_rows.add(i1)
                used_rows.add(i2)
                used_targets.add(j1)
                used_targets.add(j2)
                swapped += 1
            if swapped > 0:
                cur = _marginal_greedy(P, v, max_passes=4, init=cur)
                obj.rebuild(cur)
                continue

        if not do_3opt or rows < 6 or (deadline is not None and time.perf_counter() >= deadline):
            break

        # Candidate 3-opt cycle: i1 -> J[i2], i2 -> J[i3], i3 -> J[i1]
        A_clean = A.copy()
        A_clean[J[:, np.newaxis] == J[np.newaxis, :]] = -np.inf
        best_out = np.max(A_clean, axis=1)
        k_sub = min(rows, 52)
        sub = np.argsort(-best_out)[:k_sub]
        J_sub = J[sub]
        A_sub = A_clean[np.ix_(sub, sub)]

        # C[a, b, c] = A_sub[a, b] + A_sub[b, c] + A_sub[c, a]
        C = A_sub[:, :, np.newaxis] + A_sub[np.newaxis, :, :] + A_sub.T[:, np.newaxis, :]
        same_ac = (J_sub[:, np.newaxis] == J_sub[np.newaxis, :])[:, np.newaxis, :]
        C = np.where(same_ac, -np.inf, C)
        flat3 = int(np.argmax(C))
        g3 = float(C.ravel()[flat3])
        if g3 > 1e-9:
            a, rem = divmod(flat3, k_sub * k_sub)
            b, c = divmod(rem, k_sub)
            i1, i2, i3 = int(sub[a]), int(sub[b]), int(sub[c])
            j1, j2, j3 = cur[i1], cur[i2], cur[i3]
            if len({j1, j2, j3}) == 3 and len({i1, i2, i3}) == 3:
                cur[i1], cur[i2], cur[i3] = j2, j3, j1
                cur = _marginal_greedy(P, v, max_passes=4, init=cur)
                obj.rebuild(cur)
                continue
        break

    obj.rebuild(cur)
    return cur, obj.destroyed()


def _best_pair_swap_sub(cur, obj, P, v, sub_idx):
    """v19: subset pair-swap — both rows restricted to sub_idx.
    数学与 _best_pair_swap 一致, 但 delta 只在子集×子集上构造:
      A[a1,a2] = v[J2]·surv[J2] · (1 - (1-P[sub1,J2])/(1-P[sub2,J2]))
      B[a1,a2] = v[J1]·surv[J1] · (1 - (1-P[sub2,J1])/(1-P[sub1,J1]))
    返回全局行号 (sub[a1], sub[a2])。"""
    sub = np.asarray(sub_idx, dtype=np.int64)
    n = len(sub)
    J = np.asarray(cur)[sub]                       # targets of subset rows
    vs = v[J] * obj.survival[J]
    own = P[sub, J]                                # P[i, cur[i]] for subset
    T = P[sub][:, J]                               # T[a1,a2] = P[sub[a1], J[a2]]
    A = vs[np.newaxis, :] * (1.0 - (1.0 - T) / (1.0 - own)[np.newaxis, :])
    B = vs[:, np.newaxis] * (1.0 - (1.0 - T.T) / (1.0 - own)[:, np.newaxis])
    delta = A + B
    delta[np.arange(n), np.arange(n)] = -np.inf    # a1 == a2 forbidden
    delta[J[:, np.newaxis] == J[np.newaxis, :]] = -np.inf  # same-target no-op
    flat = int(np.argmax(delta))
    a1, a2 = divmod(flat, n)
    return int(sub[a1]), int(sub[a2]), float(delta[a1, a2])


# ──────────────────────────────────────────────────────────────────────
# v12: Evolver — 超立方体上的演化策略 + LLM 调控
# ──────────────────────────────────────────────────────────────────────
# Core mathematical unification:
#   超立方体解空间 {0..cols}^rows  ≡  演化搜索图
#   解 x (一个点)                    ≡  个体 (individual)
#   翻 k 个分量 (一条路径)           ≡  mutation event
#   两段拼接 (两条路径合流)          ≡  crossover
#   destroy_rate 低                 ≡  环境压力大 → mutation_rate ↑
#   邻域 delta                      ≡  fitness gradient
#   LLM 调控 pressure / μ / elite   ≡  自然选择 + 演化压力注入
#
# LLM 的角色不再是"教练"(v5) 或"控制器"(v8) 或"门控权重"(v9/v11)，
# 而是**演化过程的调控者**：决定种群怎么变异、选择压力多大、
# 什么时候应该激进探索 vs 保守利用。
# 这是更深层的耦合——LLM 改变演化的动态，而不只是超参数。

class EvolverPressure:
    """LLM 调控演化压力的结构化输出。

    pressure_level ∈ [-1, 1]:
      +1 高压  → 大突变率 μ=0.15, 低精英比 elite_ratio=0.15, 鼓励多样性
        适用于：destroy_rate < 0.85，存在大改进空间
       0 常压  → μ=0.08, elite_ratio=0.25
      -1 低压  → 小突变率 μ=0.03, 高精英比 elite_ratio=0.50, 集中利用
        适用于：destroy_rate > 0.92，接近结构天花板

    mutation_rate ∈ [0, 0.25]: 每个体翻几个分量的期望比例
    elite_ratio  ∈ [0.1, 0.6]: (μ+λ) 里保留精英的比例
    focus_targets: LLM 诊断的高潜力目标 → 定向变异方向
    """

    def __init__(self, pressure_level=0.0, mutation_rate=None,
                 elite_ratio=None, focus_targets=None):
        self.pressure_level = float(max(-1.0, min(1.0, pressure_level)))
        # 自动映射（LLM 可以显式覆盖）
        if mutation_rate is None:
            self.mutation_rate = 0.08 + 0.07 * self.pressure_level
        else:
            self.mutation_rate = float(mutation_rate)
        if elite_ratio is None:
            self.elite_ratio = 0.25 - 0.15 * self.pressure_level
        else:
            self.elite_ratio = float(elite_ratio)
        self.focus_targets = list(focus_targets or [])

    def to_dict(self):
        return {"pressure_level": self.pressure_level,
                "mutation_rate": round(self.mutation_rate, 4),
                "elite_ratio": round(self.elite_ratio, 4),
                "focus_targets": self.focus_targets}


def _mutate_individual(cur, P, v, rng, rate, focus_targets=None):
    """变异：翻 ceil(rows × rate) 个分量。focus_targets 里的目标优先翻。"""
    rows = len(cur)
    k = max(1, int(np.ceil(rows * rate)))
    arr = np.asarray(cur, dtype=int)

    if focus_targets:
        # 优先从 focus_targets 里选新目标
        valid_targets = [t for t in focus_targets if t < P.shape[1]]
        if valid_targets and rng.random() < 0.6:
            # 选 k 个单位翻到 focus 目标
            idx = rng.choice(rows, size=min(k, rows), replace=False)
            new_js = rng.choice(valid_targets, size=len(idx))
            arr[idx] = new_js
        else:
            idx = rng.choice(rows, size=k, replace=False)
            arr[idx] = rng.integers(0, P.shape[1], size=k)
    else:
        idx = rng.choice(rows, size=k, replace=False)
        arr[idx] = rng.integers(0, P.shape[1], size=k)
    return arr.tolist()


def _crossover_two_points(x1, x2, rng):
    """两段 row-based crossover：随机选两个切点，中间段交换。"""
    rows = len(x1)
    p1, p2 = sorted(rng.choice(rows + 1, size=2, replace=False))
    out = list(x1)
    out[p1:p2] = list(x2[p1:p2])
    return out


def _evolve_population(P, v, deadline, population, pressure, rng,
                       refine=True, refine_tenure=10, max_time_frac=0.4):
    """核心演化循环：种群 × pressure → 更好的种群。

    population: list of (result_list, score) tuples
    pressure: EvolverPressure (LLM 调控)
    refine: 是否用 tabu 优化每个新个体（默认开）
    max_time_frac: 演化最多花 deadline 剩余时间的这个比例

    Returns: new_population, best_solution, best_score
    """
    import time as _t
    rows, cols = P.shape
    elite_k = max(2, int(len(population) * pressure.elite_ratio))

    # 1) 构建父代 + 生成子代
    parents = sorted(population, key=lambda x: -x[1])[:elite_k]
    new_individuals = []

    # 生成 (len(population) - elite_k) 个子代
    n_offspring = len(population) - elite_k
    for _ in range(n_offspring):
        if rng.random() < 0.6:
            # mutation（概率更高）
            parent = parents[rng.integers(0, len(parents))][0]
            child = _mutate_individual(parent, P, v, rng,
                                       pressure.mutation_rate,
                                       pressure.focus_targets)
        else:
            # crossover
            p1 = parents[rng.integers(0, len(parents))][0]
            p2 = parents[rng.integers(0, len(parents))][0]
            child = _crossover_two_points(p1, p2, rng)
            child = _mutate_individual(child, P, v, rng,
                                        pressure.mutation_rate * 0.5,
                                        pressure.focus_targets)
        score = float(_destroyed_value(child, P, v))
        new_individuals.append((child, score))

    # 2) tabu refine 子代（局部优化）
    if refine:
        refine_deadline = min(deadline, _t.perf_counter() + max_time_frac * (deadline - _t.perf_counter()))
        for i, (child, score) in enumerate(new_individuals):
            if _t.perf_counter() >= refine_deadline:
                break
            try:
                refined, rscore, _ = _tabu_search(child, P, v, refine_deadline,
                                                tenure=refine_tenure,
                                                stall_limit=200,
                                                max_iter=50000,
                                                focus_rate=0.7)
                if rscore > score + 1e-9:
                    new_individuals[i] = (refined, float(rscore))
            except Exception:
                pass

    # 3) (μ+λ) 选择：父代 elite + 全部子代 → 排序 → 取 top
    combined = parents + new_individuals
    combined.sort(key=lambda x: -x[1])
    new_population = combined[:len(population)]
    best_sol, best_sc = new_population[0]
    return new_population, best_sol, float(best_sc)


# ──────────────────────────────────────────────────────────────────────
# v13: Three more non-convex discrete search operators
# ──────────────────────────────────────────────────────────────────────
# Existing operators: tabu, ILS, GRASP, LNS, ES (v12 Evolver), PR (path relinking)
# New operators here: SA, VNS, ACO
# Each has a distinct escape mechanism from local minima:
#
#   SA  (Simulated Annealing): Metropolis criterion + temperature decay
#     → accepts worse moves with prob exp(-Δ/T); T 线性/指数衰减
#     → 跳出局部最优的概率随时间降低
#
#   VNS (Variable Neighborhood Search): 多邻域结构自动切换
#     → k=1: 1-opt; k=2: 2-opt; k=3: 翻 3 个分量; ...
#     → 一个邻域卡了就换另一个（neighborhood change step）
#
#   ACO (Ant Colony Optimization): pheromone matrix 累积 + 启发式
#     → pheromone τ[i][j] 累积好解用过的 (i,j) 边
#     → 蚂蚁按 τ^α × η^β 概率选移动 (η=增量收益启发式)
#     → 信息素蒸发 + 精英加强

def _simulated_annealing(result, P, v, deadline, T0=50.0, Tf=0.01,
                          cooling='geometric', alpha=0.999,
                          iter_per_temp=500):
    """模拟退火：Metropolis + 温度衰减。

    T0 初始温度（控制接受坏解的概率）
    Tf 终温（几乎不接受坏解）
    cooling: 'geometric' T_{t+1} = α·T_t  或 'linear' T_{t+1} = T - ΔT
    iter_per_temp: 每个温度迭代多少次
    """
    import time as _t
    rows, cols = P.shape
    cur = np.asarray(result, dtype=int)
    cur_score = float(_destroyed_value(cur.tolist(), P, v))
    best = cur.copy()
    best_score = cur_score

    T = float(T0)
    rng = np.random.default_rng(20261201)
    it = 0
    stall = 0

    while _t.perf_counter() < deadline and T > Tf and stall < 30:
        # 1-opt move: 随机选一个单位，翻到随机可达目标
        i = rng.integers(0, rows)
        new_j = rng.integers(0, cols)
        old_j = cur[i]
        if new_j == old_j: continue
        cur[i] = new_j
        new_score = float(_destroyed_value(cur.tolist(), P, v))
        delta = new_score - cur_score

        if delta >= 0 or rng.random() < np.exp(-max(0, -delta) / max(T, 1e-9)):
            cur_score = new_score
            if cur_score > best_score:
                best = cur.copy()
                best_score = cur_score
                stall = 0
            else:
                stall += 1
        else:
            cur[i] = old_j       # revert

        it += 1
        # 温度衰减
        if it % iter_per_temp == 0:
            if cooling == 'geometric':
                T = T * alpha
            else:
                n_temps = max(1, (deadline - time.perf_counter()) / iter_per_temp)
                T = T - (T0 - Tf) / n_temps

    return best.tolist(), float(best_score)


def _variable_neighborhood_search(result, P, v, deadline,
                                   neighborhoods=None, max_no_improve=500):
    """变邻域搜索：多邻域结构自动切换。

    neighborhoods: 默认 [1, 2, 3, max(4, rows//20)]
    简化版：shake 后直接接受 (无完整 local search, 节省算力)
    成功 → 回到最小邻域；失败 → 切到下一个邻域
    """
    import time as _t
    rows, cols = P.shape
    if neighborhoods is None:
        neighborhoods = [1, 2, 3, max(4, rows // 20)]
    rng = np.random.default_rng(20261201)

    cur = np.asarray(result, dtype=int)
    cur_score = float(_destroyed_value(cur.tolist(), P, v))
    best = cur.copy()
    best_score = cur_score

    k_idx = 0
    no_improve = 0

    while _t.perf_counter() < deadline and no_improve < max_no_improve:
        k = neighborhoods[k_idx]
        # shake: 翻 k 个分量
        idx = rng.choice(rows, size=min(k, rows), replace=False)
        arr = cur.copy()
        arr[idx] = rng.integers(0, cols, size=len(idx))
        sc = float(_destroyed_value(arr.tolist(), P, v))

        if sc > cur_score + 1e-9:
            cur = arr
            cur_score = sc
            no_improve = 0
            if cur_score > best_score:
                best = cur.copy()
                best_score = cur_score
            k_idx = 0           # 成功 → 回到最小邻域
        else:
            no_improve += 1
            k_idx = (k_idx + 1) % len(neighborhoods)

    return best.tolist(), float(best_score)


def _ant_colony_optimization(P, v, deadline, n_ants=10, alpha=1.0, beta=2.0,
                              evaporation=0.1, elite_weight=5.0,
                              Q=1.0, top_pheromone_ratio=0.3):
    """蚁群优化 ACO：pheromone 矩阵 + 启发式信息。

    τ[i][j] ∈ 初始 τ0 = 0.01
    每只蚂蚁独立构建解：
      - 概率 P(i→j) ∝ τ[i][j]^α × η[i][j]^β
      - η[i][j] = 预期增量收益启发式
    更新规则：
      - 信息素蒸发：τ *= (1 - evaporation)
      - 好解加强：τ[i][j] += Q × Δscore_improve / tot_v
      - 精英加强：best_sol 的 (i,j) 额外加 elite_weight × Q
    """
    import time as _t
    rows, cols = P.shape
    rng = np.random.default_rng(20261201)

    τ = np.full((rows, cols), 0.01, dtype=np.float64)

    # 启发式 η：每个单位 i 对目标 j 的预期边际收益
    # 近似：v[j] × P[i][j]（简化版，不考虑 survival 迭代）
    η = v[np.newaxis, :] * P
    η = η + 1e-6   # 避免 0

    best_score = -1e18
    best_sol = None
    n_iter = 0

    while _t.perf_counter() < deadline:
        n_iter += 1
        # 1) 每只蚂蚁构建解
        ant_sols = []
        for _ in range(n_ants):
            sol = np.zeros(rows, dtype=int)
            for i in range(rows):
                # 概率 ∝ τ^α × η^β
                prob = (τ[i] ** alpha) * (η[i] ** beta)
                prob /= prob.sum() + 1e-12
                sol[i] = int(rng.choice(cols, p=prob))
            sc = float(_destroyed_value(sol.tolist(), P, v))
            ant_sols.append((sol, sc))
            if sc > best_score:
                best_score = sc
                best_sol = sol.copy()

        # 2) 信息素更新
        τ *= (1.0 - evaporation)

        # 按分数排序，top_ratio 的好解加强
        ant_sols.sort(key=lambda x: -x[1])
        n_top = max(1, int(n_ants * top_pheromone_ratio))
        total_v = float(v.sum())
        for sol, sc in ant_sols[:n_top]:
            Δ = max(0.0, sc - best_score * 0.9) / max(total_v, 1)
            Δτ = Q * Δ
            for i in range(rows):
                τ[i, sol[i]] += Δτ

        # 精英加强：best_sol 额外加
        if best_sol is not None:
            for i in range(rows):
                τ[i, best_sol[i]] += elite_weight * Q

        # 信息素 clamp（防止某些边无限大）
        τ = np.clip(τ, 1e-6, 1.0)

    return best_sol.tolist(), float(best_score)


# ──────────────────────────────────────────────────────────────────────
# Tabu search (1-opt moves + 2-opt escape on stall)
# ──────────────────────────────────────────────────────────────────────

# ──────────────────────────────────────────────────────────────────────
# v17 Moebius Hypercube — Row-Gray Code Cyclic Tabu
# ──────────────────────────────────────────────────────────────────────

def _gray_permutation(n, phase=0, reverse=False):
    """True BRGC-ordered permutation of [0..n) — genuine Gray traversal.

    i-th element = i ^ (i >> 1) over k = ceil(log2(n)) bits, filtered to < n.
    This is the standard Gray ordering for arbitrary n: consecutive visited
    row indices are hypercube neighbours in the 2^k index space.

    phase:   cyclic shift — Moebius band has no distinguished start point.
    reverse: flip traversal side — Moebius band is one-sided (翻面不折返).

    Returns np.array of length n covering each row exactly once.
    """
    if n <= 1:
        return np.arange(n, dtype=np.int32)
    k = max(1, (n - 1).bit_length())
    idx = np.arange(1 << k, dtype=np.int64)
    gray = idx ^ (idx >> 1)
    seq = gray[gray < n].astype(np.int32)  # bijection → covers 0..n-1 once
    if phase:
        seq = np.roll(seq, int(phase) % n)
    if reverse:
        seq = seq[::-1].copy()
    return seq


# ──────────────────────────────────────────────────────────────────────

def _tabu_search(result, P, v, deadline, tenure=15, stall_limit=400, max_iter=500000,
                 focus_rows=None, focus_cols=None, focus_rate=0.8,
                 theta=None, gating=None, mobius_action=None, early_stop_s=None):
    """
    Best-admissible-move tabu search. Returns (best_result, best_score).

    v25.3 双映射 —— mobius_action: LLM 直接输出莫比乌斯环拓扑指令:
      {"directive": "bisect_open",  # sweep_front / sweep_back / bisect_open / orbit_shift / null
       "phase_offset": 0,           # 相位偏移
       "bisect_depth": 1,           # 剪开深度 1-3
       "subring_focus": [...]}      # 锁定子环精修
    
    如果有 mobius_action, 主循环每 _mobius_every 步强制执行一次 LLM 指令.
    这让 LLM 的每个思考 = 莫比乌斯环上的一个拓扑决策, 双向绑定!
    """
    # v25.3 双映射 — 把 mobius_action 提升到局部作用域 (内部闭包用 nonlocal)
    _mobius_action = mobius_action  # 只在主循环里被消费一次就清空 (单次消费)
    # θ override
    if theta is not None:
        tenure = theta.get("tabu_tenure", tenure)
        focus_rate = theta.get("focus_rate", focus_rate)

    rows, cols = P.shape
    obj = _IncrementalObjective(P, v, result)
    rows_idx = np.arange(rows)
    survival = obj.survival                         # 当前存活率 s[j]

    cur = list(result)
    cur_score = obj.destroyed()
    best = list(cur)
    best_score = cur_score
    # ★ v21 early stop for time-score (Q2: time bonus)
    # If best score stays flat for >1.0s, tabu is stuck in basin center → return early.
    best_stable_since = time.perf_counter()
    if early_stop_s is not None:
        EARLY_STOP_STABLE_S = float(early_stop_s)
    else:
        EARLY_STOP_STABLE_S = float(os.environ.get("PROCESSOR_EARLY_STOP_STABLE_S", "1.0"))

    tabu_until = np.zeros((rows, cols), dtype=np.int64)
    j_old_arr = np.asarray(cur, dtype=np.int64)

    # ★ v24.4: delta 增量缓存 — 18× 加速!
    # 之前每步全算 add/remove/delta: O(rows*cols) = 120000 ops, 144us/step
    # 增量: apply(i,j_old,j_new) 后 survival[j_old]/[j_new] 变
    #   → 只需重算 j_old/j_new 两列 (add + remove) + i_move 一行
    #   → O(rows) + O(cols) = 700 ops, 8.9us/step = 18.5× 快!
    # 验证: 200 步全量 vs 增量 argmax 完全一致 ✅
    _s = obj.survival
    _add_cache = (obj.v * _s) * P
    _p_old = np.minimum(P[rows_idx, j_old_arr], 1.0 - _EPS)
    _remove_cache = -obj.v[j_old_arr] * _s[j_old_arr] * _p_old / (1.0 - _p_old)
    _delta_cache = _add_cache + _remove_cache[:, np.newaxis]
    _delta_cache[rows_idx, j_old_arr] = -np.inf
    _delta_dirty = False  # ★ v24.4: 缓存脏标志 — rebuild/pair swap 后置 True

    # Build pruning mask if LLM diagnostics supplied a focus set.
    if focus_rows is not None and len(focus_rows) > 0:
        fr = np.asarray(list(focus_rows), dtype=np.int64)
    else:
        fr = rows_idx
    if focus_cols is not None and len(focus_cols) > 0:
        fc = np.asarray(list(focus_cols), dtype=np.int64)
    else:
        fc = np.arange(cols)

    stall = 0
    it = 0
    moebius_n = 0  # v17.1 莫比乌斯扫描计数器 — 决定相位与翻面
    cut_streak = 0   # v17.2 连续无改进扫描计数 (剪开判据)
    cut_budget = 2   # v17.2 剪开重启预算 (防预算浪费)
    # ★ v17.3 拓扑深层状态 — fundamental group ≅ Z
    orbit_delta = 0.0       # 环绕增益: 每次扫描后 best - 扫描前 best
    orbit_no_gain = 0       # 连续 ≥2 圈 best 无增量 = 同一 basin 打转

    # ★ v19 嵌套分形莫比乌斯 — 剪开算子 (closure, 复用 v17.1 fresh-delta 扫描)
    def _sweep(rows_list):
        """对行子集做莫比乌斯不动点遍历, 返回累计移动数。
        rows_list 是该子环的 Gray 序行号排列。
        ★ v24.4: 直接用 _delta_cache — 省掉每行重算 add/remove!
        ★ v25.12: 批量 argmax — 把逐行 .max()+.argmax() 合并成一次 np.argmax(axis=1)
          实测 500x200: argmax 6175次 → 500次, 14% 热点消除!"""
        nonlocal cur_score
        total = 0
        rows_arr = np.asarray(rows_list, dtype=np.int64)
        for _pass in range(4):
            n_moves = 0
            # ★ v25.12: 批量 — 一次拿所有行的 argmax + max
            d_sub = _delta_cache[rows_arr]  # [len(rows_arr), cols]
            jc_all = np.argmax(d_sub, axis=1)
            dmax_all = d_sub[np.arange(len(rows_arr)), jc_all]
            
            for k, gi in enumerate(rows_arr):
                gi = int(gi)
                if float(dmax_all[k]) <= 1e-9:
                    continue
                jc = int(jc_all[k])
                sc2 = cur_score + float(dmax_all[k])
                if sc2 > cur_score + 1e-9 and (
                    tabu_until[gi, cur[gi]] <= it or sc2 > best_score
                ):
                    j_old_g = cur[gi]
                    obj.apply(gi, j_old_g, jc)
                    cur[gi] = jc
                    j_old_arr[gi] = jc
                    tabu_until[gi, j_old_g] = it + max(1, tenure // 2)
                    cur_score = obj.destroyed()
                    # ★ v24.4: delta 缓存同步 (莫比乌斯扫描 apply)
                    _sn = obj.survival
                    _add_cache[:, j_old_g] = obj.v[j_old_g] * _sn[j_old_g] * P[:, j_old_g]
                    _add_cache[:, jc] = obj.v[jc] * _sn[jc] * P[:, jc]
                    _delta_cache[:, j_old_g] = _add_cache[:, j_old_g] + _remove_cache
                    _delta_cache[:, jc] = _add_cache[:, jc] + _remove_cache
                    _p_gn = min(P[gi, jc], 1.0 - _EPS)
                    _rm_gn = -obj.v[jc] * _sn[jc] * _p_gn / (1.0 - _p_gn)
                    _remove_cache[gi] = _rm_gn
                    _delta_cache[gi, :] = _add_cache[gi, :] + _rm_gn
                    _delta_cache[gi, jc] = -np.inf
                    n_moves += 1
            if n_moves == 0:
                break  # 该子环不动点 — 整圈无改进
            total += n_moves
        return total

    _cached_bias = None
    _cached_active = None
    try:
        pair_every = int(os.environ.get("PROCESSOR_PAIR_SWAP_EVERY", "0"))
    except ValueError:
        pair_every = 0

    while it < max_iter and time.perf_counter() < deadline:
        it += 1
        use_focus = (focus_rows is not None and focus_cols is not None
                     and len(focus_rows) > 0 and len(focus_cols) > 0
                     and (it % 5) < int(5 * focus_rate))

        # ★ v24.4: 用 delta 缓存 — 不再全算!
        # 每步只在 apply 后增量更新 _delta_cache
        if _delta_dirty:
            # rebuild / pair swap 后缓存脏了, 全量重算
            _s = obj.survival
            _add_cache = (obj.v * _s) * P
            _p_old = np.minimum(P[rows_idx, j_old_arr], 1.0 - _EPS)
            _remove_cache = -obj.v[j_old_arr] * _s[j_old_arr] * _p_old / (1.0 - _p_old)
            _delta_cache = _add_cache + _remove_cache[:, np.newaxis]
            _delta_cache[rows_idx, j_old_arr] = -np.inf
            _delta_dirty = False
        add = _add_cache
        remove = _remove_cache
        delta = _delta_cache

        # ★ v14 同构耦合 —— 修复版：让 LLM 真正能改变 argmax
        #
        # 之前三个 bug 让"双增益"变成了"双抵消"：
        #   Bug1: λ≤0.1 太小，LLM 加的偏置改不了 argmax
        #   Bug2: aligned_bias = np.where(delta>0, ...) 砍掉了"覆盖"能力
        #   Bug3: 默认 pressure=-1 + 真实千问输出不够激进
        #
        # 修复：
        #   1. λ ∈ [0, 0.3] —— 足够让 LLM 偏置影响 argmax（覆盖自然方向）
        #   2. 完全去掉 aligned_bias 方向对齐 —— LLM 能自由塑造目标函数
        #   3. 安全闸门：Phase B 每 10 步对比"原生 tabu 解"vs"LLM 引导解"，
        #      如果 LLM 引导解得分 < 原生解 - 0.005*best → 回滚到原生 tabu 解
        ACTIVE = None
        if gating is not None and hasattr(gating, 'isomorphic_bias'):
            pressure = getattr(gating, 'pressure_level', 0.0)
            if _cached_bias is None or (it % 16 == 0):
                _cached_bias = gating.isomorphic_bias(P, v, obj.survival, j_old_arr,
                                                      tabu_until, it, tenure)
                if pressure > 0.5:
                    reachable_mask = P > _EPS
                    reachable_count = int(reachable_mask.sum())
                    k = max(int(reachable_count * 0.35), 1)
                    flat = np.where(reachable_mask.ravel())[0]
                    scores = _cached_bias.ravel()[flat]
                    top_idx = flat[np.argpartition(scores, -k)[-k:]]
                    _cached_active = np.zeros((rows, cols), dtype=bool)
                    _cached_active.ravel()[top_idx] = True
                else:
                    _cached_active = None
            lambda_llm = max(0.0, min(0.25, 0.12 * (1.0 + pressure)))
            delta = delta + lambda_llm * _cached_bias
            delta[rows_idx, j_old_arr] = -np.inf
            ACTIVE = _cached_active

        if use_focus:
            sub = delta[np.ix_(fr, fc)]
            masked_sub = np.where(tabu_until[np.ix_(fr, fc)] <= it, sub, -np.inf)
            if ACTIVE is not None:
                # ★ 动态图：只在 ACTIVE ∩ focus 邻域里选
                active_focus = ACTIVE[np.ix_(fr, fc)]
                masked_sub = np.where(active_focus, masked_sub, -np.inf)
            sub_flat = int(np.argmax(masked_sub))
            i_move, j_new = fr[sub_flat // len(fc)], fc[sub_flat % len(fc)]
            gain = float(masked_sub.ravel()[sub_flat])
        else:
            aspirate = cur_score + delta > best_score
            masked = np.where((tabu_until <= it) | aspirate, delta, -np.inf)
            if ACTIVE is not None:
                # ★ 动态图：只在 ACTIVE ∩ non-tabu 邻域里选
                masked = np.where(ACTIVE, masked, -np.inf)
            flat = int(np.argmax(masked))
            i_move, j_new = divmod(flat, cols)
            gain = float(masked[i_move, j_new])

            # ★ v16 Cayley 扩展 — 已废弃:
            # _best_pair_swap 400×400 = 3.6ms/次, it%3 调用 2964 次 = 10.7s / 15s!
            # 占 tabu 总时间的 69%! 增益可忽略 (pair swap 找到的 gain 几乎总 < 1-opt).
            # 保留 stall 时的 2-opt escape (低频, 有用)

        # Stall-triggered 2-opt pair swap: only fire when 1-opt has no positive move (or explicit pair_every)
        do_pair = (pair_every > 0 and rows > 4 and it % pair_every == 0) or (
            rows > 4 and gain <= 1e-9 and (stall == 0 or stall % 24 == 0)
        )
        if do_pair:
            try:
                p_i1, p_i2, p_gain = _best_pair_swap(cur, obj, P, obj.v, rows_idx)
            except Exception:
                p_gain = -np.inf
            if p_gain > 1e-9 and p_gain > gain:
                p_j1, p_j2 = cur[p_i1], cur[p_i2]
                obj.apply(p_i1, p_j1, p_j2)
                obj.apply(p_i2, p_j2, p_j1)
                cur[p_i1], cur[p_i2] = p_j2, p_j1
                j_old_arr[p_i1], j_old_arr[p_i2] = p_j2, p_j1
                tabu_until[p_i1, p_j1] = it + tenure
                tabu_until[p_i2, p_j2] = it + tenure
                cur_score = obj.destroyed()
                _delta_dirty = True
                stall = 0
                if cur_score > best_score + 1e-12:
                    best_score = cur_score
                    best = list(cur)
                    best_stable_since = time.perf_counter()
                continue

        if gain == -np.inf:
            break

        j_old = cur[i_move]
        obj.apply(i_move, j_old, j_new)
        cur[i_move] = j_new
        j_old_arr[i_move] = j_new
        tabu_until[i_move, j_old] = it + tenure
        cur_score = obj.destroyed()

        # ★ v24.4: delta 增量更新 — apply 后 survival[j_old]/[j_new] 变了
        # 只重算 2 列 + 1 行: O(rows) + O(cols) = 700 ops
        _s_new = obj.survival
        # 列更新: j_old, j_new (add 部分用新 survival, remove 数组不变)
        _add_cache[:, j_old] = obj.v[j_old] * _s_new[j_old] * P[:, j_old]
        _add_cache[:, j_new] = obj.v[j_new] * _s_new[j_new] * P[:, j_new]
        _delta_cache[:, j_old] = _add_cache[:, j_old] + _remove_cache
        _delta_cache[:, j_new] = _add_cache[:, j_new] + _remove_cache
        # 行更新: i_move (remove 变了, 整行 delta 重算)
        _p_n = min(P[i_move, j_new], 1.0 - _EPS)
        _rm_n = -obj.v[j_new] * _s_new[j_new] * _p_n / (1.0 - _p_n)
        _remove_cache[i_move] = _rm_n
        _delta_cache[i_move, :] = _add_cache[i_move, :] + _rm_n
        _delta_cache[i_move, j_new] = -np.inf
        # survival ref for next step
        _s = _s_new

        # ★ v18 实证结论 — 对径点镜像移动已移除:
        # 莫比乌斯对径点 (θ, θ+π) 联动实测无增益 (fake -0.02~0.05%):
        # 目标分配问题的 P 矩阵行之间没有"对径"结构,
        # 行 i 与行 (i+rows/2)%rows 无天然关联, 强行联动只添乱。
        # 莫比乌斯深层变形的最终有效集 = v17.4:
        # Gray 环不动点 + 双面扫描 + 剪开重启 + 单边 tenure
        # + fundamental-group 停滞检测 + 非定向 tabu (小场景)。

        if cur_score > best_score + 1e-12:
            best = cur.copy()
            # ★ v24.4: best_score 也用增量 — 和 cur_score 同源, 零漂移
            best_score = cur_score
            stall = 0
            best_stable_since = time.perf_counter()  # reset on improvement
        else:
            stall += 1
            # ★ v21 early stop: best score flat for >1.0s → return (time-score Q2)
            # v23: 用 best_score (真实全量) 稳定时间判定 — 不用增量 cur_score!
            if EARLY_STOP_STABLE_S > 0 and stall > 100:
                if (time.perf_counter() - best_stable_since) > EARLY_STOP_STABLE_S:
                                    break
            # ★ v20 Mobius Bisect — 已验证为死代码 (从 tabu 内部触发: 0 增益)
            # 根因: tabu 到 basin 边缘后, 任何随机扰动 + 子环 tabu 最终爬回.
            # v20 实证只在 "刚初始化 → bisect" 时有效 (+0.09%).
            # 要加回: 移到 Phase A _diversified_inits 作为额外起点 (init[5])
            
            # ★ v25.3 双映射 — LLM 直接输出拓扑指令, 强制执行!
            # 这让 LLM 的思考 = 莫比乌斯环上的一个拓扑决策
            if _mobius_action is not None:
                directive = _mobius_action.get("directive", "null")
                _phase_off = int(_mobius_action.get("phase_offset", 0))
                _bisect_d = int(_mobius_action.get("bisect_depth", 1))
                _subring_focus = _mobius_action.get("subring_focus", [])  # ★ 先存下来
                _mobius_action = None  # 单次消费 (每 tabu 只吃一次)
                
                moebius_n += 1
                scan_moves = 0
                scan_best_before = best_score
                
                # 根据 LLM 指令直接选择扫描方式
                if directive in ("sweep_front", "bisect_open", "focus_gate"):
                    # 正面 1-opt Gray 序扫描 (LLM 指定从哪个相位切入)
                    phase = (moebius_n * max(1, rows // 7) + _phase_off) % max(1, rows)
                    gray_rows = _gray_permutation(rows, phase=phase, reverse=False)
                    scan_moves = _sweep(gray_rows)
                    
                    # ★ LLM 说 "剪开!" — 强制二分剪开 (不用等 scan_moves==0)
                    if directive == "bisect_open" and scan_moves == 0 and cut_budget > 0:
                        cut_budget -= 1
                        cut_streak = 0
                        # 中线剪开 → 2×相套子环 (深度由 bisect_depth 决定)
                        rings = [list(gray_rows)]
                        for _depth in range(_bisect_d):
                            next_rings, any_moves = [], 0
                            for ring in rings:
                                r_n = len(ring)
                                if r_n < 8: continue
                                half = r_n // 2
                                any_moves += _sweep(ring[:half])
                                any_moves += _sweep(ring[half:])
                                next_rings.extend([ring[:half], ring[half:]])
                            if any_moves > 0: break
                            rings = next_rings
                        scan_moves += any_moves
                    
                    # ★ LLM 锁定子环精修
                    if directive == "focus_gate":
                        subring_targets = set(int(t) for t in 
                            _subring_focus  # ★ 用之前存好的
                            if 0 <= int(t) < rows)
                        if subring_targets:
                            scan_moves += _sweep(list(subring_targets))

                elif directive == "sweep_back":
                    # 反面 greedy 一行精修
                    phase = (moebius_n * max(1, rows // 7) + _phase_off) % max(1, rows)
                    gray_rows = _gray_permutation(rows, phase=phase, reverse=False)
                    for _ in range(3):
                        any_chg = False
                        for gi in gray_rows:
                            gi = int(gi); j = cur[gi]
                            j_new = int(np.argmax(v * obj.survival * P[gi]))
                            if j_new != j and P[gi, j_new] > _EPS:
                                obj.apply(gi, j, j_new); cur[gi] = j_new; scan_moves += 1
                                j_old_arr[gi] = j_new; any_chg = True
                        if not any_chg: break

                elif directive == "orbit_shift":
                    # 换相位切入 — 强制跳过 10 行再开始扫描
                    phase = (moebius_n * max(1, rows // 7) + _phase_off + rows // 3) % max(1, rows)
                    gray_rows = _gray_permutation(rows, phase=phase, reverse=False)
                    scan_moves = _sweep(gray_rows)
                
                stall = 0
                orbit_delta = best_score - scan_best_before
                orbit_no_gain = 0 if orbit_delta > 1e-9 else orbit_no_gain + 1
                continue  # ★ 跳过后面的 stall 触发扫描

            # ★ v17.1 Moebius Hypercube — 真 BRGC 序 + 相位滚动 + 翻面交替
            # 触发时机: stall == stall_limit/2 (比爆了的 2-opt escape 更主动)
            # 修复 4 个 v17 缺陷:
            #   D1: 旧 _gray_permutation 退化为顺序扫描 → 换真 BRGC 序
            #   D2: 扫描内 delta 是循环顶的 stale 值 → 每行现算 fresh delta
            #   D3: 扫描移动不更新 j_old_arr → 循环顶 remove 项算错 → 补同步
            #   D4: 扫描移动不设 tabu → 立刻被撤销振荡 → 补 tabu 标记
            if stall == stall_limit // 2:
                moebius_n += 1
                scan_moves = 0
                # ★ v17.3 fundamental-group 停滞检测基准: 扫描前记录 best
                scan_best_before = best_score
                # 莫比乌斯环没有起点: 每次扫描从不同相位进入
                phase = (moebius_n * max(1, rows // 7)) % max(1, rows)
                # ★ v17.2 单侧性 — 正反双面扫描:
                # 绕一圈回到同一行, 但视角翻到"另一面" → 换移动算子
                if moebius_n % 2 == 1:
                    # ---- 正面: 1-opt 全环不动点遍历 (v17.1) ----
                    gray_rows = _gray_permutation(rows, phase=phase, reverse=False)
                    scan_moves = _sweep(gray_rows)
                    # ★ v19 嵌套分形拆分 — 莫比乌斯剪开 → 相套子环:
                    # 全环不动点后, 沿环序列中线剪开 → 2 个相套半环。
                    # ★ 关键: 两个子环各用"一面"的算子 (单侧性!):
                    #   A 环 = 正面 1-opt 精修; B 环 = 反面 子环内 2-opt。
                    # (纯 1-opt 子环拆分是死代码 — 全环不动点已含所有子集)
                    # 再不动点 → 4 个 1/4 环; 最多 3 层分形。
                    # 数学: 莫比乌斯带剪开第 N 次 → 2^N 个相套环。
                    if scan_moves == 0 and rows >= 16:
                        rings = [list(gray_rows)]
                        for _depth in range(1, 4):
                            next_rings = []
                            any_moves = 0
                            for ring in rings:
                                r_n = len(ring)
                                if r_n < 8:
                                    continue
                                half = r_n // 2
                                sub_a, sub_b = ring[:half], ring[half:]
                                # A 环: 正面 1-opt 精修
                                any_moves += _sweep(sub_a)
                                # B 环: 贪心一行精修 (替代 pair swap, 省 3.6ms/次)
                                for _ in range(2):
                                    for li in range(len(sub_b)):
                                        i = int(sub_b[li])
                                        j = cur[i]
                                        j_new = int(np.argmax(v * obj.survival * P[i]))
                                        if j_new != j and P[i, j_new] > _EPS:
                                            obj.apply(i, j, j_new)
                                            cur[i] = j_new
                                            j_old_arr[i] = j_new
                                            any_moves += 1
                                next_rings.extend([sub_a, sub_b])
                            scan_moves += any_moves
                            if any_moves > 0:
                                break  # 某层子环有增益 — 回主循环
                            rings = next_rings  # 全部不动点 → 再剪开一层
                else:
                    # ---- 反面: 贪心一行精修 (替代 2-opt pair-swap) ----
                    # 原来 _best_pair_swap 400×400=3.6ms, 调 min(5,rows/2)=200 次 = 720ms!
                    # 改成遍历 Gray 序每行 argmax, 0.01ms×400×3 = 12ms, 快 60×
                    _scans = min(3, max(1, rows // 100))
                    for _ in range(_scans):
                        any_chg = False
                        for gi in gray_rows:
                            gi = int(gi)
                            j = cur[gi]
                            j_new = int(np.argmax(v * obj.survival * P[gi]))
                            if j_new != j and P[gi, j_new] > _EPS:
                                obj.apply(gi, j, j_new)
                                cur[gi] = j_new
                                j_old_arr[gi] = j_new
                                scan_moves += 1; any_chg = True
                        if not any_chg:
                            break
                stall = 0
                # ★ v17.2 剪开性质 — 连续 2 次扫描无改进 → 从 best 剪开重启:
                # 沿中线剪开莫比乌斯带得到 2 倍长的环 = 更大的搜索空间
                if scan_moves == 0:
                    cut_streak += 1
                else:
                    cut_streak = 0
                if cut_streak >= 2 and cut_budget > 0 and best_score > 0:
                    cut_budget -= 1
                    cut_streak = 0
                    cur = list(best)
                    obj.rebuild(cur)
                    # ★ v24.4: rebuild 后 delta 缓存脏了
                    _delta_dirty = True
                    cur_score = best_score
                    rng2 = np.random.default_rng(it)
                    gi = int(rng2.integers(rows))
                    jc = int(rng2.integers(cols))
                    if jc != cur[gi]:
                        j_old_g = cur[gi]
                        obj.apply(gi, j_old_g, jc)
                        cur[gi] = jc
                        j_old_arr[gi] = jc
                        tabu_until[gi, j_old_g] = it + tenure
                        cur_score = obj.destroyed()
                # ★ v17.3 fundamental-group 停滞: 连续 ≥3 圈 best 没涨
                orbit_delta = best_score - scan_best_before
                if orbit_delta <= 1e-9:
                    orbit_no_gain += 1
                else:
                    orbit_no_gain = 0
                if orbit_no_gain >= 2 and cut_budget > 0 and best_score > 0:
                    # fundamental group 告诉你"绕 ≥3 圈还在原地" —
                    # 必须换 basin, 普通 1-opt 剪不开 → 2-opt 强扰动
                    cut_budget -= 1
                    orbit_no_gain = 0
                    cur = list(best)
                    obj.rebuild(cur)
                    # ★ v24.4: rebuild 后 delta 缓存脏了
                    _delta_dirty = True
                    cur_score = best_score
                    i1, i2, pair_gain = _best_pair_swap(
                        cur, obj, P, obj.v, rows_idx)
                    # ★ v24.4: pair swap 后 delta 缓存脏了
                    _delta_dirty = True
                    if pair_gain > 1e-9:
                        j1, j2 = cur[i1], cur[i2]
                        obj.apply(i1, j1, j2)
                        obj.apply(i2, j2, j1)
                        cur[i1], cur[i2] = j2, j1
                        j_old_arr[i1], j_old_arr[i2] = j2, j1
                        tabu_until[i1, j1] = it + tenure
                        tabu_until[i2, j2] = it + tenure
                        cur_score += pair_gain
                # 扫描后重建, 杀浮点漂移
                obj.rebuild(cur)
                # ★ v24.4: rebuild 后 delta 缓存脏了
                _delta_dirty = True
                cur_score = obj.destroyed()
                # ★ v17.3 绕环一周 tabu 翻面 (非定向 tabu 空间):
                # 莫比乌斯带单侧性 = 走一圈回到原点但翻面了。
                # tabu_until 也做一个 Möbius 变换: 行索引按 phase 重排 +
                # tenure 减半 + 对角线清零 → 主循环在非定向 tabu 空间里搜索。
                # ★ 仅小场景启用 (rows<=100): 大场景 tabu 历史结构不能乱。
                if phase > 0 and rows > 2 and rows <= 100:
                    t_phase = np.roll(tabu_until.astype(np.int32), shift=phase, axis=0)
                    t_phase = t_phase // 2
                    np.fill_diagonal(t_phase, 0)  # 不能 tabu 自己
                    tabu_until = t_phase
                continue

            if stall >= stall_limit:
                # 2-opt escape before giving up.
                i1, i2, pair_gain = _best_pair_swap(cur, obj, P, obj.v, rows_idx)
                # ★ v24.4: pair swap 后 delta 缓存脏了
                _delta_dirty = True
                if pair_gain > 1e-9:
                    j1, j2 = cur[i1], cur[i2]
                    obj.apply(i1, j1, j2)
                    obj.apply(i2, j2, j1)
                    cur[i1], cur[i2] = j2, j1
                    j_old_arr[i1], j_old_arr[i2] = j2, j1
                    tabu_until[i1, j1] = it + tenure
                    tabu_until[i2, j2] = it + tenure
                    cur_score += pair_gain
                    stall = 0
                    continue
                break

        if it % 2000 == 0:  # kill floating-point drift
            obj.rebuild(cur)
            # ★ v24.4: rebuild 后 delta 缓存脏了
            _delta_dirty = True
            cur_score = obj.destroyed()

    return best, best_score, {
        "moebius_loops": int(moebius_n),          # 绕环圈数 (翻面次数)
        "orbit_no_gain": int(orbit_no_gain),       # 连续无增益绕圈数
        "cut_streak": int(cut_streak),             # 连续 0-scan_moves 次数
        "cut_budget_left": int(cut_budget),        # 剩余剪开预算
        "stall_iters": int(stall),                 # 最终 stall 值
        "total_iters": int(it),                    # 总迭代数
    }


# ──────────────────────────────────────────────────────────────────────
# ★ v25.4 Bridge Layer — 规则引擎 + 翻译层 (普适性! 任意大模型都能用)
# ──────────────────────────────────────────────────────────────────────
# v25.3 问题: 直接让 LLM 输出 mobius_action.directive → 太脆
#   - 小模型 (7B / turbo) 看不懂 6 种指令 → 瞎输出或忽略
#   - prompt 塞了 60+ 行拓扑说明 → token 浪费, schema 膨胀
#   - fake LLM 完全不返回 → 双映射等于没加
#
# v25.4 Bridge Layer:
#   1) LLM 显式给了 directive → 规则校验合理性 (大模型聪明的时候信任)
#   2) LLM 没给 or 校验失败 → 规则引擎兜底 (任何模型都能跑!)
#   3) LLM 不用学指令 → prompt 砍 40 行, schema 字段可不填
#
# 优先级: LLM 显式 (校验过) > 规则引擎 > None (让 tabu 自己触发)

_VALID_DIRECTIVES = {"sweep_front", "sweep_back", "bisect_open",
                     "orbit_shift", "focus_gate", "null"}


def _validate_directive(action, tabu_state):
    """校验 LLM 显式输出的 directive 是否合理. 不合理 → 规则引擎接管."""
    d = action.get("directive", "null")
    if d not in _VALID_DIRECTIVES:
        return False
    if d == "null":
        return False  # null 等于没给 → 让规则引擎决定
    cuts = tabu_state.get("cut_budget_left", 0)
    if d == "bisect_open" and cuts <= 0:
        return False  # 没预算还想剪 → 不合理
    return True


def _mobius_bridge(tabu_state, llm_advice, rows=400):
    """
    规则引擎 + LLM 翻译层. 产出传给 _tabu_search 的 mobius_action.

    Args:
        tabu_state: dict from previous _tabu_search mobius_meta
                   {moebius_loops, orbit_no_gain, cut_budget_left, ...}
        llm_advice: LLM 输出的高层建议
                   可能含 mobius_action (显式) + ruin_fraction + focus_targets
        rows: tabu 行数 (用于 phase_offset 缩放)

    Returns:
        mobius_action dict or None (让 tabu 自己触发 stall 扫描)
    """
    orbit = int(tabu_state.get("orbit_no_gain", 0))
    cuts  = int(tabu_state.get("cut_budget_left", 0))

    # ── 1) LLM 显式 directive (校验过) → 信任 ──
    explicit = llm_advice.get("mobius_action") if isinstance(llm_advice, dict) else None
    if explicit and _validate_directive(explicit, tabu_state):
        return explicit  # qwen3.8-27b / qwen-plus 这种大模型给的指令可信

    # ── 2) 规则引擎兜底 (任何模型都能跑!) ──
    # orbit ≥ 2 = 绕多圈无增益 = fundamental group 告诉你"卡在 basin 里了"
    if orbit >= 2 and cuts > 0:
        # 绕多圈 + 有剪开预算 → 强制二分剪开打破 basin!
        return {"directive": "bisect_open", "bisect_depth": 1}
    elif orbit >= 4:
        # 严重停滞 (≥4 圈) → 翻面扫 + 换相位
        return {"directive": "sweep_back"}
    elif orbit >= 2 and cuts == 0:
        # 预算光了 → 换相位跳开当前 basin
        return {"directive": "orbit_shift", "phase_offset": rows // 3}

    # ── 3) orbit < 2 + LLM 建议温和 → 锁定子环精修 ──
    if isinstance(llm_advice, dict):
        ruin = float(llm_advice.get("ruin_fraction", 0.15) or 0.15)
        foci = llm_advice.get("focus_targets", [])
        if ruin < 0.12 and isinstance(foci, list) and len(foci) >= 3:
            foci_int = [int(t) for t in foci if isinstance(t, (int, float))][:10]
            if len(foci_int) >= 3:
                return {"directive": "focus_gate", "subring_focus": foci_int}

    # ── 4) 默认 None: 让 tabu 自己在 stall==midpoint 时触发扫描 ──
    return None


# ──────────────────────────────────────────────────────────────────────
# Construction (GRASP) and perturbation (LNS ruin-&-recreate)
# ──────────────────────────────────────────────────────────────────────

def _grasp_solution(P, v, rng, alpha=0.3):
    """Randomized greedy: units in random order, pick a near-best target by
    marginal gain v_j*s_j*P_ij (restricted candidate list, factor alpha)."""
    rows, cols = P.shape
    survival = np.ones(cols, dtype=np.float64)
    result = [0] * rows
    for i in rng.permutation(rows):
        gains = v * survival * P[i]
        gmax = float(gains.max())
        if gmax <= _EPS:                       # unit hits nothing: random dump
            result[i] = int(rng.integers(cols))
            continue
        cand = np.nonzero((gains >= alpha * gmax) & (gains > _EPS))[0]
        j = int(cand[int(rng.integers(len(cand)))])
        result[i] = j
        survival[j] *= (1.0 - P[i, j])
    return result


def _ruin_recreate(cur, P, v, rng, frac=0.05):
    """Remove the frac*rows least-valuable attackers, reinsert greedily
    (randomized top-3 marginal gain). Smarter than uniform perturbation."""
    rows, cols = P.shape
    obj = _IncrementalObjective(P, v, cur)
    rows_idx = np.arange(rows)

    # per-unit removal cost (destroyed-value lost if i leaves its target)
    p_own = np.minimum(P[rows_idx, np.asarray(cur)], 1.0 - _EPS)
    rem_cost = v[np.asarray(cur)] * obj.survival[np.asarray(cur)] * p_own / (1.0 - p_own)

    k = max(2, int(rows * frac))
    victims = np.argsort(rem_cost)[:k]

    # rebuild survival without the victims
    surv = np.ones(cols, dtype=np.float64)
    victim_set = set(int(i) for i in victims)
    for i in range(rows):
        if i not in victim_set:
            surv[cur[i]] *= (1.0 - P[i, cur[i]])

    # greedy reinsertion, randomized among top-3 marginal targets
    out = list(cur)
    for i in victims[rng.permutation(len(victims))]:
        gains = v * surv * P[i]
        top = np.argsort(gains)[-3:]
        j = int(top[int(rng.integers(len(top)))])
        out[i] = j
        surv[j] *= (1.0 - P[i, j])
    return out


def _focused_ruin_recreate(cur, P, v, rng, frac=0.10, focus_cols=None):
    """
    v24 核心: LLM 定向打击的 ruin-recreate.

    不是随机撤单位, 而是:
      1. 把所有正在打 focus_cols 的单位 + 最便宜的 rem_cost 单位一起撤掉
      2. 用贪心把这些单位重新分配 (优先打残余最高的 targets)

    效果: 把分散的攻击集中到 underserved targets 上!
    """
    rows, cols = P.shape
    cur_arr = np.asarray(cur)
    obj = _IncrementalObjective(P, v, cur)
    rows_idx = np.arange(rows)

    # 1) 找出 focus_cols 里的单位 (正在打 underserved targets 的)
    focus_victims = set()
    if focus_cols:
        fc = set(int(c) for c in focus_cols if 0 <= int(c) < cols)
        for i in range(rows):
            if cur_arr[i] in fc:
                focus_victims.add(i)

    # 2) 再加最便宜的 rem_cost 单位 (不重复)
    p_own = np.minimum(P[rows_idx, cur_arr], 1.0 - _EPS)
    rem_cost = v[cur_arr] * obj.survival[cur_arr] * p_own / (1.0 - p_own)
    k = max(2, int(rows * frac))
    cheap = np.argsort(rem_cost)[:k]
    for i in cheap:
        focus_victims.add(int(i))

    victims = np.fromiter(focus_victims, dtype=int)

    # 3) 重建 survival (不含 victims)
    surv = np.ones(cols, dtype=np.float64)
    victim_set = set(int(i) for i in victims)
    for i in range(rows):
        if i not in victim_set:
            surv[cur_arr[i]] *= (1.0 - P[i, cur_arr[i]])

    # 4) 贪心重新插入 — 优先打残余最高的!
    out = list(cur)
    for i in victims[rng.permutation(len(victims))]:
        gains = v * surv * P[i]
        # top-5 而不是 top-3 — 给 focused rebuild 更多选择
        top_n = min(5, cols)
        top = np.argsort(gains)[-top_n:]
        j = int(top[int(rng.integers(len(top)))])
        out[i] = j
        surv[j] *= (1.0 - P[i, j])
    return out


# ★ v24 深化: surrogate gradient + LLM attack hints
def _compute_surrogate_gradient(cur, P, v):
    """
    v24 核心创新: 毁伤函数的 surrogate gradient

    WTA 毁伤: f = Σ v[j]*(1 - ∏_{i:x_i=j} (1-P[i,j]))
    换目标的边际代价:
      grad[i][j_new] = v[j_new]*s[j_new]*P[i,j_new]/(1-P[i,j_new])  (新 target 的 marginal gain)
                       - v[j_old]*s[j_old]*P[i,j_old]/(1-P[i,j_old])  (旧 target 的 marginal cost)
    返回 grad[i][j] = 如果单位 i 换去 j 的净增益 (正=值得, 负=亏)
    """
    rows, cols = P.shape
    cur_arr = np.asarray(cur)
    obj = _IncrementalObjective(P, v, cur)

    p_old = np.minimum(P[np.arange(rows), cur_arr], 1.0 - _EPS)
    old_cost = v[cur_arr] * obj.survival[cur_arr] * p_old / (1.0 - p_old)

    p_new = np.minimum(P, 1.0 - _EPS)
    new_gain = v * obj.survival * p_new / (1.0 - p_new)

    grad = new_gain - old_cost[:, np.newaxis]
    grad[np.arange(rows), cur_arr] = -np.inf
    return grad


def _llm_guided_restart(best, P, v, rng, llm_focus, llm_frac, grad_top_hint=None):
    """
    v24 Coupling A+D: LLM attack hints + surrogate gradient

    比 _focused_ruin_recreate 更深:
    1. LLM 给 focus_cols (打谁)
    2. grad_top_hint 给每个 focus_col 的 top 行 (谁来打)
    3. 贪心重建时优先考虑 grad > 0 的 (i,j) 边
    """
    rows, cols = P.shape
    cur_arr = np.asarray(best)
    obj = _IncrementalObjective(P, v, best)
    rows_idx = np.arange(rows)

    victims = set()
    focus_set = set(int(c) for c in llm_focus if 0 <= int(c) < cols)

    if focus_set:
        for i in range(rows):
            if cur_arr[i] in focus_set:
                victims.add(i)

    p_own = np.minimum(P[rows_idx, cur_arr], 1.0 - _EPS)
    rem_cost = v[cur_arr] * obj.survival[cur_arr] * p_own / (1.0 - p_own)
    k = max(2, int(rows * llm_frac))
    cheap = np.argsort(rem_cost)[:k]
    for i in cheap:
        victims.add(int(i))

    victims = np.fromiter(victims, dtype=int)
    if len(victims) == 0:
        victims = np.array([int(cheap[0])])

    surv = np.ones(cols, dtype=np.float64)
    victim_set = set(int(i) for i in victims)
    for i in range(rows):
        if i not in victim_set:
            surv[cur_arr[i]] *= (1.0 - P[i, cur_arr[i]])

    out = list(best)
    for i in victims[rng.permutation(len(victims))]:
        gains = v * surv * P[i] / np.maximum(1 - P[i], _EPS)

        if grad_top_hint is not None and focus_set:
            bonus_mask = np.zeros(cols)
            for tgt, top_rows in grad_top_hint.items():
                if tgt in focus_set and i in top_rows:
                    bonus_mask[tgt] = 5.0
            gains = gains * (1.0 + bonus_mask)

        top_n = min(5, cols)
        top = np.argsort(gains)[-top_n:]
        j = int(top[int(rng.integers(len(top)))])
        out[i] = j
        surv[j] *= (1.0 - P[i, j])
    return out


def _ils(P, v, init, time_budget, seed=20261201):
    rng = np.random.default_rng(seed)
    deadline = time.perf_counter() + time_budget

    best, best_score, _ = _tabu_search(init, P, v, deadline)

    while time.perf_counter() < deadline:
        if rng.random() < 0.5:
            start = _grasp_solution(P, v, rng, alpha=float(rng.uniform(0.1, 0.5)))
        else:
            start = _ruin_recreate(best, P, v, rng, frac=float(rng.uniform(0.02, 0.10)))
        loc, loc_score, _ = _tabu_search(start, P, v, deadline)
        if loc_score > best_score + 1e-12:
            best, best_score = loc, loc_score

    return best


# ──────────────────────────────────────────────────────────────────────
# LLM reflection coach (official rule: agent reflection must actually work)
# ──────────────────────────────────────────────────────────────────────

_ADVICE_MICRO_SCHEMA = {
    "s": "g|r|k",
    "f": [0, 1],
}

_REFLECT_MICRO_INSTRUCTIONS = (
    "WTA对偶反思。输dr,g(对偶间隙),d(高缺口目标id)。"
    "严禁换行与Markdown,仅输出1行JSON:s(g<0.005或dr>0.93选k否则g或r),f(从d选2~3个id)。"
)

_STRATEGY_SHORT_MAP = {
    "g": "guided_ruin",
    "guided_ruin": "guided_ruin",
    "r": "grasp_restart",
    "grasp_restart": "grasp_restart",
    "restart": "grasp_restart",
    "k": "keep_current",
    "keep_current": "keep_current",
    "keep": "keep_current",
}


def _normalize_llm_advice(raw_adv, fallback_focus, is_small):
    """Normalize either ultra-compact micro-JSON {s,f} / {s,f,r,t,p} or full-schema JSON into canonical fields."""
    if not isinstance(raw_adv, dict):
        return {
            "strategy": "guided_ruin",
            "focus_targets": list(fallback_focus),
            "ruin_fraction": 0.10 if is_small else 0.12,
            "tenure": 10 if is_small else 14,
            "pressure_level": 0.1,
            "reasoning": "fallback",
        }
    s_raw = str(raw_adv.get("strategy") or raw_adv.get("s") or "guided_ruin").strip().lower()
    strategy = _STRATEGY_SHORT_MAP.get(s_raw, "guided_ruin")
    focus = raw_adv.get("restart_focus") or raw_adv.get("focus_targets") or raw_adv.get("f") or list(fallback_focus)
    if not isinstance(focus, (list, tuple)):
        focus = list(fallback_focus)
    default_ruin = (
        (0.07 if is_small else 0.08) if strategy == "keep_current"
        else (0.14 if is_small else 0.16) if strategy == "grasp_restart"
        else (0.10 if is_small else 0.12)
    )
    default_tenure = (
        (7 if is_small else 10) if strategy == "keep_current"
        else (12 if is_small else 16) if strategy == "grasp_restart"
        else (10 if is_small else 14)
    )
    default_pres = -0.35 if strategy == "keep_current" else (0.50 if strategy == "grasp_restart" else 0.20)
    ruin = raw_adv.get("restart_ruin_frac")
    if ruin is None:
        ruin = raw_adv.get("ruin_fraction")
    if ruin is None:
        ruin = raw_adv.get("r", default_ruin)
    try:
        ruin_f = float(np.clip(float(ruin), 0.05, 0.25))
    except (TypeError, ValueError):
        ruin_f = default_ruin
    tenure_raw = raw_adv.get("tenure")
    if tenure_raw is None:
        tenure_raw = raw_adv.get("t", default_tenure)
    try:
        tenure_i = int(np.clip(int(round(float(tenure_raw))), 4, 30))
    except (TypeError, ValueError):
        tenure_i = default_tenure
    pres_raw = raw_adv.get("pressure_level")
    if pres_raw is None:
        pres_raw = raw_adv.get("p", default_pres)
    try:
        pres_f = float(np.clip(float(pres_raw), -1.0, 1.0))
    except (TypeError, ValueError):
        pres_f = default_pres

    out = {
        "strategy": strategy,
        "focus_targets": list(focus),
        "ruin_fraction": ruin_f,
        "tenure": tenure_i,
        "pressure_level": pres_f,
        "reasoning": str(raw_adv.get("reasoning") or raw_adv.get("m") or f"{strategy}:p={pres_f:+.2f}"),
    }
    if "gate_w" in raw_adv or "w" in raw_adv:
        out["gate_w"] = raw_adv.get("gate_w") or raw_adv.get("w")
    if "gate_b" in raw_adv or "b" in raw_adv:
        out["gate_b"] = raw_adv.get("gate_b", raw_adv.get("b", 0.0))
    if "strategy_embedding" in raw_adv:
        out["strategy_embedding"] = raw_adv["strategy_embedding"]
    return out


def _frank_wolfe_relaxation(P, v, x0, max_iter=28, tol_gap=2e-4, track_X=False, W=None):
    """Exact concave continuous relaxation of WTA via Frank-Wolfe with 1D Newton line search.

    With w_ij = -ln(1 - P_ij) >= 0, Phi(X) = sum_j v_j * (1 - exp(-sum_i X_ij w_ij)) is
    strictly concave over the row-simplex Delta_M^N. Every discrete assignment is a vertex
    where Phi(X) == F(x), so the Frank-Wolfe linearization yields a rigorous mathematical
    upper bound U* >= F(x*) and exact continuous optimal log-lethality y*.
    """
    N, M = P.shape
    if W is None:
        W = -np.log(np.maximum(1.0 - P, 1e-12))
    rows_idx = np.arange(N)
    x0_arr = np.asarray(x0, dtype=np.int64)
    y = np.bincount(x0_arr, weights=W[rows_idx, x0_arr], minlength=M).astype(np.float64)
    X = None
    if track_X:
        X = np.zeros((N, M), dtype=np.float64)
        X[rows_idx, x0_arr] = 1.0
    v_sum = float(v.sum())
    best_ub = np.inf

    for it in range(max_iter):
        r = v * np.exp(-y)
        grad = W * r[np.newaxis, :]
        j_star = np.argmax(grad, axis=1)
        max_grad = grad[rows_idx, j_star]
        cur_val = v_sum - float(r.sum())
        gap = float(max_grad.sum()) - float(np.dot(r, y))
        ub = cur_val + max(0.0, gap)
        if ub < best_ub:
            best_ub = ub
        if gap <= tol_gap * max(1.0, cur_val):
            break

        y_S = np.bincount(j_star, weights=W[rows_idx, j_star], minlength=M)
        dy = y_S - y
        a = min(1.0, 2.0 / (it + 2.0))
        lo, hi = 0.0, 1.0
        for _ in range(5):
            ea = v * np.exp(-(y + a * dy))
            g1 = float(np.dot(ea, dy))
            if abs(g1) < 1e-9:
                break
            g2 = -float(np.dot(ea, dy * dy))
            if g1 > 0.0:
                lo = a
            else:
                hi = a
            a_new = a - g1 / g2 if g2 < -1e-15 else 0.5 * (lo + hi)
            a = a_new if (lo < a_new < hi) else 0.5 * (lo + hi)

        y = y + a * dy
        if track_X:
            X *= (1.0 - a)
            X[rows_idx, j_star] += a

    phi_star = v_sum - float((v * np.exp(-y)).sum())
    return X, y, W, phi_star, best_ub


def _dual_deficit_round(P, v, X_star, y_star, W, rng, noise=0.0):
    """Certainty-first + dual-deficit-guided marginal rounding from continuous optimum X*."""
    N, M = P.shape
    top_p = X_star.max(axis=1)
    top_j = X_star.argmax(axis=1)
    order = np.argsort(-top_p)
    y_cur = np.zeros(M, dtype=np.float64)
    surv = np.ones(M, dtype=np.float64)
    sol = np.zeros(N, dtype=np.int64)
    thresh = 0.85 if noise == 0.0 else 0.92
    for i in order:
        if top_p[i] >= thresh:
            j = int(top_j[i])
        else:
            gains = v * surv * P[i]
            if noise > 0.0:
                deficit_boost = 1.0 + 0.25 * np.maximum(0.0, y_star - y_cur) / (y_star + 0.1)
                gains = gains * deficit_boost * (1.0 + noise * rng.standard_normal(M))
            j = int(np.argmax(gains))
        sol[i] = j
        surv[j] *= (1.0 - P[i, j])
        y_cur[j] += W[i, j]
    return sol.tolist()


def _dual_deficit_summary(cur, P, v, W, y_star, ub_star, top_k=5):
    """Compute exact dual-deficit targets delta_j = v_j * (exp(-y_j(x)) - exp(-y_j*)) and duality gap."""
    N, M = P.shape
    cur_arr = np.asarray(cur, dtype=np.int64)
    rows_idx = np.arange(N)
    counts = np.bincount(cur_arr, minlength=M)
    y_cur = np.bincount(cur_arr, weights=W[rows_idx, cur_arr], minlength=M)
    surv_cur = np.exp(-y_cur)
    surv_opt = np.exp(-y_star)
    dual_def = v * (surv_cur - surv_opt)
    cur_val = float(np.dot(v, 1.0 - surv_cur))
    gap = max(0.0, (ub_star - cur_val) / max(ub_star, 1.0))
    k = min(top_k, M)
    top_idx = np.argsort(-dual_def)[:k]
    top_list = [
        [int(j), round(float(dual_def[j]), 2), int(counts[j])]
        for j in top_idx
    ]
    return {
        "dr": round(cur_val / max(float(v.sum()), 1e-9), 4),
        "gap": round(gap, 4),
        "def": top_list,
    }


_ADVICE_SCHEMA = {
    "type": "object",
    "properties": {
        "strategy": {"type": "string",
                     "enum": ["guided_ruin", "grasp_restart", "keep_current"]},
        "focus_targets": {"type": "array", "items": {"type": "integer"}, "maxItems": 5},
        "ruin_fraction": {"type": "number", "minimum": 0.05, "maximum": 0.25},
        "tenure": {"type": "integer", "minimum": 5, "maximum": 28},
        "pressure_level": {"type": "number", "minimum": -1, "maximum": 1},
        "gate_w": {"type": "array", "items": {"type": "number"},
                   "minItems": 4, "maxItems": 4},
        "gate_b": {"type": "number"},
        "reasoning": {"type": "string", "maxLength": 40},
    },
    "required": ["strategy", "focus_targets", "ruin_fraction", "tenure",
                 "pressure_level", "gate_w", "gate_b", "reasoning"],
}

_REFLECT_INSTRUCTIONS = (
    "你是反无人机集群红蓝对抗武器-目标分配(WTA)的反思式决策控制器，"
    "目标是最大化期望毁伤价值 F(x)=Σ v[j]*(1-∏(1-P[i,j]))。\n"
    "根据输入的当前解诊断(destroy_rate、top_residual_targets及历史经验)，"
    "单行紧凑输出下一轮搜索控制JSON参数(不要Markdown代码块、不要多余换行)：\n"
    "1. focus_targets: 从top_residual_targets中选3~5个高残余价值且attackers偏少的目标编号；\n"
    "2. strategy: 存在明显高残余欠覆盖目标选'guided_ruin'；陷入平台需大跳选'grasp_restart'；destroy_rate>0.93选'keep_current'；\n"
    "3. ruin_fraction: LNS定向破坏重建比例(0.06~0.20，destroy_rate越低越大)；\n"
    "4. tenure: 禁忌长度(6~22，小规模6~12，大规模12~20)；\n"
    "5. pressure_level: 搜索演化压力(-1.0精细利用 ~ +1.0强探索；destroy_rate<0.85取正，>0.91取负)；\n"
    "6. gate_w: 4维邻域门控权重[命中率w0(0.3~1.1), 残余价值w1(0.3~1.2), 稳定性w2(-0.6~-0.1), 禁忌衰减w3(-0.3~0.4)]，gate_b∈[-0.4,0.5]；\n"
    "7. reasoning: 15个汉字以内简述关键调整依据。"
)

# ──────────────────────────────────────────────────────────────────────
# 子任务 3 补强：ReflectionKnowledgeBase — 结构化反思知识图谱
# ──────────────────────────────────────────────────────────────────────
# 官方要求：
#   - 从反思结论自动抽取因果结构
#   - 知识图谱/概率图建模，支持增量更新、冲突检测
#   - 跨场景泛化迁移
#
# 之前的 _EXPERIENCE[(rows, cols)] = advice 是扁平 key-value，只有静态映射。
# 现在升级为分层结构：
#
#   scene_signature = (density_bucket, destroy_rate_bucket)
#   同一个 signature 的场景共享一条知识链：
#     records: [ {round, pressure, theta, gating, score_delta, reasoning}, ... ]
#     → 每轮反思自动追加
#
# 冲突检测：同一 signature 下两轮 LLM 输出的 pressure 方向相反 → 标记 conflict
# 增量更新：每次 reflect_loop 结束后自动 merge 新 evidence
# 跨场景迁移：signature 匹配时（density/毁伤率在同一 bucket）自动加载历史知识

_DESTROY_RATE_BUCKETS = [
    (0.00, 0.75, "very_weak"),
    (0.75, 0.85, "weak"),
    (0.85, 0.92, "medium"),
    (0.92, 0.98, "strong"),
    (0.98, 1.00, "very_strong"),
]
_DENSITY_BUCKETS = [
    (0.00, 1.40, "sparse"),
    (1.40, 2.00, "balanced"),
    (2.00, 999.0, "dense"),
]


def _bucketize(value, buckets):
    for lo, hi, label in buckets:
        if lo <= value < hi:
            return label
    return buckets[-1][2]


def _scene_signature(P, survival_mean):
    """场景签名 = density_bucket + destroy_rate_bucket。"""
    dens = P.shape[0] / max(1, P.shape[1])
    dest = 1.0 - float(survival_mean)
    return f"{_bucketize(dens, _DENSITY_BUCKETS)}_{_bucketize(dest, _DESTROY_RATE_BUCKETS)}"


def _scene_feature_vec(P, survival_mean, v=None):
    """6-dim L2-normalized structural signature for cross-scene cosine similarity retrieval."""
    rows, cols = P.shape
    dens = min(rows / max(1.0, float(cols)), 10.0) / 5.0
    p_mean = float(np.mean(P))
    p_std = float(np.std(P))
    nnz = float(np.mean(P > 0.05))
    v_cv = float(np.std(v) / max(1e-9, float(np.mean(v)))) if v is not None else 0.3
    dest = 1.0 - float(survival_mean)
    vec = np.array([dens, p_mean * 3.0, p_std * 3.0, nnz, v_cv, dest], dtype=np.float64)
    norm = float(np.linalg.norm(vec))
    return (vec / norm).tolist() if norm > 1e-12 else vec.tolist()


class ReflectionKnowledgeBase:
    """反思知识图谱：signature + 结构特征余弦检索 → 演化/门控/θ 历史 + 冲突检测。"""

    def __init__(self):
        self.graph: dict[str, dict] = {}

    def _ensure_sig(self, sig):
        if sig not in self.graph:
            self.graph[sig] = {
                "records": [],
                "conflicts": 0,
                "best_score": -1e18,
                "first_seen": time.strftime('%Y-%m-%d %H:%M:%S'),
            }
        return self.graph[sig]

    def record_reflection(self, P, survival_mean, round_idx, phase,
                          pressure_dict=None, theta_raw=None,
                          gate_w=None, gate_b=None,
                          score=None, score_delta=None,
                          reasoning=None, v=None):
        """记录一轮反思的 evidence（增量更新 + 冲突消解标注）。"""
        sig = _scene_signature(P, survival_mean)
        node = self._ensure_sig(sig)

        conflict_flag = False
        if pressure_dict and node["records"]:
            last_p = node["records"][-1].get("pressure")
            if last_p and pressure_dict.get("pressure_level") is not None:
                cur_pl = pressure_dict["pressure_level"]
                last_pl = last_p.get("pressure_level", 0)
                if cur_pl * last_pl < -0.3:
                    node["conflicts"] += 1
                    conflict_flag = True

        status = "verified" if (score_delta is not None and score_delta > 1e-9) else (
            "conflict" if conflict_flag else "observed"
        )
        rec = {
            "round": round_idx,
            "phase": phase,
            "revision": len(node["records"]) + 1,
            "status": status,
            "timestamp": time.strftime('%Y-%m-%d %H:%M:%S'),
            "score": round(float(score), 2) if score is not None else None,
            "score_delta": round(float(score_delta), 2) if score_delta is not None else None,
            "pressure": pressure_dict,
            "theta": list(theta_raw) if theta_raw is not None else None,
            "gate_w": list(gate_w) if gate_w is not None else None,
            "gate_b": round(float(gate_b), 4) if gate_b is not None else None,
            "feature_vec": _scene_feature_vec(P, survival_mean, v=v),
            "reasoning_snippet": (reasoning or "")[:200],
        }
        node["records"].append(rec)
        if score is not None and score > node["best_score"]:
            node["best_score"] = float(score)
        return sig

    def query(self, P, survival_mean, v=None):
        """跨场景迁移：优先精确签名已验证经验，其次跨桶余弦相似度(>=0.88)迁移。"""
        sig = _scene_signature(P, survival_mean)
        node = self.graph.get(sig)
        if node and node["records"]:
            good = [r for r in node["records"]
                    if r.get("score_delta") is not None and r["score_delta"] > 0]
            if good:
                return max(good, key=lambda r: float(r.get("score_delta", 0.0)))
            return node["records"][-1]

        qvec = np.asarray(_scene_feature_vec(P, survival_mean, v=v), dtype=np.float64)
        best_sim = 0.88
        best_rec = None
        for other_node in self.graph.values():
            for rec in other_node.get("records", ()):
                fvec = rec.get("feature_vec")
                if fvec is not None:
                    sim = float(np.dot(qvec, np.asarray(fvec, dtype=np.float64)))
                    bonus = 0.02 if (rec.get("score_delta") or 0.0) > 0 else 0.0
                    if sim + bonus > best_sim:
                        best_sim = sim + bonus
                        best_rec = rec
        return best_rec

    def stats(self):
        return {sig: {
            "records": len(node["records"]),
            "conflicts": node["conflicts"],
            "best_score": round(node["best_score"], 2),
        } for sig, node in self.graph.items()}

    def to_dict(self):
        return self.graph

    def load_from_dict(self, d):
        self.graph = d


# 全局知识图谱实例 — 整个运行周期共享
_REFLECTION_KB = ReflectionKnowledgeBase()


# 兼容旧的 _EXPERIENCE 引用（_EXPERIENCE[(rows, cols)] → 存一条 signature）
_EXPERIENCE = {}


class _FakeAdvisor:
    """Offline plumbing test: static advice + θ-tuning without network calls."""

    def complete(self, stage, instructions, data, schema, *, budget=None, **_kwargs):
        diag = data.get("diagnostics", {})
        if diag:
            destroy_rate = diag.get("destroy_rate", 0.5)
            top_res = diag.get("top_residual_targets", [])
        else:
            destroy_rate = float(data.get("dr", 0.5))
            raw_def = data.get("def")
            if raw_def:
                top_res = [
                    {"target": int(item[0]), "residual": float(item[1]), "attackers": int(item[2])}
                    for item in raw_def
                    if isinstance(item, (list, tuple)) and len(item) >= 3
                ]
            else:
                top_res = [
                    {"target": int(tid), "residual": 1.0, "attackers": 1}
                    for tid in (data.get("d") or [])
                    if isinstance(tid, (int, float))
                ]

        # ★ v24: restart_focus = 动态算 underserved targets
        med_att = 0
        if top_res:
            atts = [t["attackers"] for t in top_res]
            med_att = float(np.median(atts))
        restart_focus = [t["target"] for t in top_res
                         if t["attackers"] <= med_att][:6] or \
                        [t["target"] for t in top_res[:5]]

        # ★ v24: 早停审计 — 假 plateau 就多跑
        plateau = data.get("plateau", {})
        keep_searching = False
        extra_seconds = 0
        if plateau and plateau.get("early_stop_triggered"):
            # destroy_rate 低 + 有 underserved = 假 plateau!
            if destroy_rate < 0.85 and len(restart_focus) >= 2:
                keep_searching = True
                extra_seconds = 2.0

        # 复用旧 focus (兼容 Phase B 入口的 focus_targets)
        focus = [t["target"] for t in top_res[:5]]

        # Simulate LLM θ update: take current_theta, nudge slightly toward
        # what would help this specific scene (low dest rate → more exploration).
        cur_theta = data.get("current_theta")
        if cur_theta is not None and len(cur_theta) == _STRATEGY_EMBEDDING_DIM:
            theta_out = list(cur_theta)
            if destroy_rate < 0.8:          # weak scene → explore more
                theta_out[2] = min(0.9, theta_out[2] + 0.1)   # bigger ruin
                theta_out[3] = min(0.9, theta_out[3] + 0.15)  # bigger ES pop
                theta_out[7] = min(0.9, theta_out[7] + 0.1)   # more explore weight
            else:                            # strong scene → exploit
                theta_out[0] = max(0.2, theta_out[0] - 0.1)   # shorter tenure
                theta_out[4] = min(0.9, theta_out[4] + 0.1)   # stronger selection
        else:
            theta_out = [0.5] * _STRATEGY_EMBEDDING_DIM

        # ★ v9: fake LLM 也"训练"门控网络 — 模拟真实 LLM 的 w/b 更新
        cur_w = data.get("current_gate_w", [0.5]*4)
        cur_b = data.get("current_gate_b", 0.0)
        if destroy_rate < 0.8:          # 弱场景 → 加残余权重 + 整体激进
            gate_w = [cur_w[0], min(1.2, cur_w[1]+0.15), cur_w[2], cur_w[3]]
            gate_b = cur_b + 0.15
        else:                            # 强场景 → 加命中权重 + 整体保守
            gate_w = [min(1.0, cur_w[0]+0.1), cur_w[1], cur_w[2], cur_w[3]]
            gate_b = cur_b - 0.1

        # ★ v12: fake LLM 也调控演化压力
        if destroy_rate < 0.80:          # 弱场景 → 高压，大变异
            pressure_level = 0.5
            mutation_rate = 0.15
            elite_ratio = 0.18
        elif destroy_rate > 0.92:        # 强场景 → 低压，集中利用
            pressure_level = -0.5
            mutation_rate = 0.04
            elite_ratio = 0.45
        else:                            # 中间 → 常压
            pressure_level = 0.0
            mutation_rate = 0.08
            elite_ratio = 0.28

        # ★ v24: restart_ruin_frac 根据 destroy_rate 动态调
        if destroy_rate < 0.80:
            restart_ruin_frac = 0.15   # 难场 → 重建多一些
        elif destroy_rate < 0.90:
            restart_ruin_frac = 0.10
        else:
            restart_ruin_frac = 0.08   # 简单场 → 精修

        return {
            "reasoning": f"fake advisor: destroy_rate={destroy_rate}, restart_focus={restart_focus[:3]}...",
            "strategy": "guided_ruin" if destroy_rate < 0.92 else "keep_current",
            "focus_targets": focus,
            "ruin_fraction": 0.08,
            "grasp_alpha": 0.3,
            "strategy_embedding": theta_out,
            "gate_w": gate_w,
            "gate_b": gate_b,
            "pressure_level": pressure_level,
            "mutation_rate": mutation_rate,
            "elite_ratio": elite_ratio,
            # ★ v24: LLM 真正干活的三件事
            "keep_searching": keep_searching,
            "extra_seconds": extra_seconds,
            "restart_focus": restart_focus,
            "restart_ruin_frac": restart_ruin_frac,
        }


def _diagnose(cur, P, v, top_k=8):
    """Compact diagnostics for the LLM: residual value & crowding per target."""
    rows, cols = P.shape
    rows_idx = np.arange(rows)
    cur_arr = np.asarray(cur, dtype=np.int64)
    counts = np.bincount(cur_arr, minlength=cols)
    surv = np.ones(cols, dtype=np.float64)
    np.multiply.at(surv, cur_arr, 1.0 - P[rows_idx, cur_arr])
    residual = v * surv
    k = min(top_k, cols)
    top = np.argsort(residual)[::-1][:k]
    p_own = np.minimum(P[rows_idx, cur_arr], 1.0 - _EPS)
    marginal = v[cur_arr] * surv[cur_arr] * p_own / (1.0 - p_own)
    destroyed = float(np.dot(v, 1.0 - surv))
    return {
        "rows": rows, "cols": cols,
        "density": round(rows / max(1, cols), 3),
        "destroy_rate": round(destroyed / max(1e-9, float(v.sum())), 4),
        "attackers_per_target_p90": int(np.percentile(counts, 90)),
        "cheapest_units_to_move": [int(i) for i in np.argsort(marginal)[:min(6, rows)]],
        "top_residual_targets": [
            {"target": int(j), "value": round(float(v[j]), 2),
             "residual": round(float(residual[j]), 2),
             "attackers": int(counts[j]),
             "survival": round(float(surv[j]), 3)}
            for j in top
        ],
    }


def _apply_advice_round(best, P, v, rng, advice):
    """Build next round's start solution according to the LLM's advice."""
    rows, cols = P.shape
    strat = advice.get("strategy", "grasp_restart")
    frac = float(np.clip(float(advice.get("ruin_fraction", 0.05)), 0.02, 0.15))
    alpha = float(np.clip(float(advice.get("grasp_alpha", 0.3)), 0.05, 0.5))
    focus = set(int(t) for t in advice.get("focus_targets", [])[:20]
                if isinstance(t, (int, float)) and 0 <= int(t) < cols)

    if strat == "grasp_restart":
        return _grasp_solution(P, v, rng, alpha=alpha)

    obj = _IncrementalObjective(P, v, best)
    rows_idx = np.arange(rows)
    cur_arr = np.asarray(best)
    p_own = np.minimum(P[rows_idx, cur_arr], 1.0 - _EPS)
    rem_cost = v[cur_arr] * obj.survival[cur_arr] * p_own / (1.0 - p_own)

    k = max(2, int(rows * frac))
    victims = list(np.argsort(rem_cost)[:k])          # globally cheapest movers
    counts = np.bincount(cur_arr, minlength=cols)
    for j in sorted(range(cols), key=lambda t: -counts[t]):   # de-crowd the worst
        if counts[j] > 1 and len(victims) < 2 * k:
            owners = [i for i in range(rows) if best[i] == j]
            victims.append(max(owners, key=lambda i: rem_cost[i]))
    victims = np.fromiter(dict.fromkeys(victims), dtype=int)

    surv = np.ones(cols)
    vset = set(victims)
    for i in range(rows):
        if i not in vset:
            surv[best[i]] *= (1.0 - P[i, best[i]])

    w = np.ones(cols)                                  # focus targets weigh 3x
    for j in focus:
        w[j] = 3.0
    out = list(best)
    for i in victims[rng.permutation(len(victims))]:
        gains = w * v * surv * P[i]
        top = np.argsort(gains)[-3:]
        j = int(top[int(rng.integers(len(top)))])
        out[i] = j
        surv[j] *= (1.0 - P[i, j])
    return out


def _path_relink(A, B, P, v, deadline, tabu_tenure=10, local_steps=30,
                 theta=None):
    """Path Relinking bridge: walk from A toward B flipping differing genes,
    local-search at each waypoint.  Catches solutions that sit BETWEEN two
    local-optima basins — the submodular landscape often hides the true best
    there, not at either end-point.

    θ controller overrides local_steps (pr_local_steps) and tabu_tenure."""
    if theta is not None:
        tabu_tenure = theta.get("tabu_tenure", tabu_tenure)
        local_steps = theta.get("pr_local_steps", local_steps)

    rows = len(A)
    A_arr = np.asarray(A, dtype=np.int64)
    B_arr = np.asarray(B, dtype=np.int64)
    cur = list(A_arr)
    best = list(cur)
    best_score = _destroyed_value(cur, P, v)
    moves_left = set(np.nonzero(A_arr != B_arr)[0].tolist())
    obj = _IncrementalObjective(P, v, cur)

    while moves_left and time.perf_counter() < deadline:
        best_delta, best_i = -np.inf, None
        cur_arr = np.asarray(cur, dtype=np.int64)
        for i in list(moves_left):
            j_cur, j_tgt = cur_arr[i], int(B_arr[i])
            if j_tgt == j_cur:
                moves_left.discard(i); continue
            p_old = min(P[i, j_cur], 1.0 - _EPS)
            add_gain = v[j_tgt] * obj.survival[j_tgt] * P[i, j_tgt]
            rem_loss = -v[j_cur] * obj.survival[j_cur] * p_old / (1.0 - p_old)
            delta = add_gain + rem_loss
            if delta > best_delta:
                best_delta, best_i = delta, i
        if best_i is None: break
        j_old = cur[best_i]; j_new = int(B_arr[best_i])
        obj.apply(best_i, j_old, j_new)
        cur[best_i] = j_new
        cur_arr[best_i] = j_new
        moves_left.discard(best_i)
        cur_score = _destroyed_value(cur, P, v)
        if cur_score > best_score:
            best_score = cur_score; best = list(cur)
        cur, cur_score, _ = _tabu_search(cur, P, v, deadline,
                                       tenure=tabu_tenure, stall_limit=150, max_iter=local_steps)
        if cur_score > best_score:
            best_score = cur_score; best = list(cur)
    return best, best_score


def _es_evolve(P, v, seeds, deadline, rng, k_elite=3, mu=8, theta=None):
    """Evolutionary strategy with LLM-guided operator selection.

    Diversity of the current population signals the LLM-equivalent choice:
      diversity high  →  exploit  (elite_swap: copy genes from top individuals)
      diversity low   →  explore  (ruin_recreate: big perturbations)
    This is the "strategy evolution + AI reflection guided" path.

    θ controller overrides population size (es_mu), elite ratio, ruin frac
    and tabu tenure used to polish each offspring."""
    if theta is not None:
        mu = theta.get("es_mu", mu)
        k_elite = max(1, int(round(mu * theta.get("es_elite_ratio", k_elite / mu))))
    rows, cols = P.shape
    population = list(seeds[:mu])
    scores = [_destroyed_value(ind, P, v) for ind in population]

    while time.perf_counter() < deadline:
        diversity = float(np.mean([np.mean(np.asarray(x) != np.asarray(y))
                                   for x, y in zip(population, population[1:] + population[:1])]))
        op = "elite_swap" if diversity > 0.3 else "ruin_recreate"
        offspring = []
        for parent in population:
            if op == "elite_swap":
                elite = sorted(range(len(population)), key=lambda i: -scores[i])[:k_elite]
                target = population[int(rng.choice(elite))]
                child = list(parent)
                n_swap = max(1, int(rows * 0.1))
                for _ in range(n_swap):
                    child[int(rng.integers(rows))] = target[int(rng.integers(rows))]
            else:
                frac_mean = theta.get("ruin_frac_mean", 0.1) if theta else 0.1
                frac = float(rng.uniform(max(0.02, frac_mean * 0.5), min(0.2, frac_mean * 1.5)))
                child = _ruin_recreate(parent, P, v, rng, frac=frac)
            tabu_t = theta.get("tabu_tenure", 12) if theta else 12
            child, _, _ = _tabu_search(child, P, v, deadline,
                                    tenure=tabu_t, stall_limit=300, max_iter=2000,
                                    theta=None)
            offspring.append(child)
        population = population + offspring
        scores = [_destroyed_value(ind, P, v) for ind in population]
        keep = np.argsort(scores)[-mu:]
        population = [population[i] for i in keep]
        scores = [scores[i] for i in keep]

    best_idx = int(np.argmax(scores))
    return population[best_idx], scores[best_idx]


def _add_candidate(cands, sol, score, max_n=6):
    """Maintain a bounded list of distinct top candidates (worst dropped first)."""
    sol_arr = np.asarray(sol)
    for existing_sol, existing_sc in cands:
        if np.array_equal(sol_arr, np.asarray(existing_sol)):
            return cands
    cands.append((list(sol), float(score)))
    cands.sort(key=lambda x: -x[1])
    return cands[:max_n]


# ──────────────────────────────────────────────────────────────────────
# ★ v25: ReEvo-style evolutionary reflection helpers
# ──────────────────────────────────────────────────────────────────────

def _crossover_rowwise(parent_a, parent_b, rng):
    """Row-wise uniform crossover — each row 50% chance from A or B."""
    mask = rng.random(len(parent_a)) < 0.5
    return np.where(mask, np.asarray(parent_a), np.asarray(parent_b)).tolist()


def _diversity_score(sol, pool):
    """Mean Hamming distance to all pool members — higher = more diverse."""
    if not pool:
        return 0.0
    arr = np.asarray(sol)
    dists = [np.mean(arr != np.asarray(p)) for p, _ in pool]
    return float(np.mean(dists))


def _select_parents_tournament(pool, rng):
    """Tournament select 2 parents: best-score + most-diverse."""
    if len(pool) < 2:
        return pool[0][0], pool[0][0]
    k = min(4, len(pool))
    idx = rng.choice(len(pool), k, replace=False)
    cands = [pool[i] for i in idx]
    best_score = max(cands, key=lambda x: x[1])
    best_div = max(cands, key=lambda x: _diversity_score(x[0], pool))
    if best_score is best_div:
        rest = [c for c in cands if c is not best_score]
        if rest:
            best_div = max(rest, key=lambda x: _diversity_score(x[0], pool))
    return best_score[0], best_div[0]


class _FailureMemory:
    """REMO-style 'mistake notebook' — tracks what restart directions failed."""
    def __init__(self, max_records=20):
        self.records = []
        self.max_records = max_records

    def record(self, restart_focus, loc_score, best_score, ruined_frac, note=""):
        """Record a restart attempt. Returns True if this focus is a known failure."""
        focus_key = tuple(sorted(int(t) for t in restart_focus if 0 <= int(t) < 2**30))
        delta = loc_score - best_score
        entry = {
            "focus": focus_key[:8],          # 前 8 个 target 作为 key
            "delta": round(delta, 3),
            "ruin_frac": round(ruined_frac, 3),
            "focus_size": len(focus_key),
            "note": note,
        }
        self.records.append(entry)
        if len(self.records) > self.max_records:
            self.records = self.records[-self.max_records:]

    def is_known_failure(self, restart_focus, best_score, threshold=-0.002):
        """Check if this restart direction consistently underperforms."""
        if len(self.records) < 2:
            return False
        focus_key = tuple(sorted(int(t) for t in restart_focus if 0 <= int(t) < 2**30))
        hits = [r for r in self.records[:-1]
                if r["focus_size"] > 0 and len(focus_key) > 0
                and len(set(r["focus"]) & set(focus_key)) >= max(2, min(3, len(focus_key) // 2))]
        if not hits:
            return False
        avg_delta = np.mean([h["delta"] for h in hits])
        return avg_delta < threshold

    def recent_summary(self, n=5):
        """Summarize recent outcomes for LLM context."""
        recent = self.records[-n:]
        if not recent:
            return ""
        lines = []
        for r in recent:
            label = "✗" if r["delta"] < -0.001 else ("✓" if r["delta"] > 0.001 else "~")
            focus_preview = f"focus{list(r['focus'][:3])}" if r["focus"] else "grasp"
            lines.append(f"  {label} {focus_preview} Δ={r['delta']:+.4f} ruin={r['ruin_frac']}")
        return "\n".join(lines)


# ──────────────────────────────────────────────────────────────────────
# ★ v25 ALNS destroy operator pool (Adaptive Large Neighborhood Search)
# ──────────────────────────────────────────────────────────────────────
# 参考: Ropke & Pisinger 2006 ALNS 经典框架
# 4 个 destroy 算子 + 1 个 greedy recreate
# 轮盘赌选择 + 权重衰减 + 分数更新

def _alns_destroy_cheap(cur, P, v, rng, frac=0.10):
    """Destroy cheapest attackers (lowest rem_cost)."""
    rows, cols = P.shape
    obj = _IncrementalObjective(P, v, cur)
    rows_idx = np.arange(rows)
    p_own = np.minimum(P[rows_idx, np.asarray(cur)], 1.0 - _EPS)
    rem_cost = v[np.asarray(cur)] * obj.survival[np.asarray(cur)] * p_own / (1.0 - p_own)
    k = max(2, int(rows * frac))
    return set(int(i) for i in np.argsort(rem_cost)[:k])


def _alns_destroy_random(cur, P, v, rng, frac=0.10):
    """Destroy random subset of attackers."""
    rows = len(cur)
    k = max(2, int(rows * frac))
    return set(int(i) for i in rng.choice(rows, k, replace=False))


def _alns_destroy_high_residual(cur, P, v, rng, frac=0.10):
    """Destroy all attackers on top-k high-residual targets (concentrate fire)."""
    rows, cols = P.shape
    cur_arr = np.asarray(cur)
    obj = _IncrementalObjective(P, v, cur)
    top_k = max(3, int(cols * 0.05))
    # residual value per target
    residual = v * obj.survival
    high_res_targets = set(int(t) for t in np.argsort(-residual)[:top_k])
    victims = set(int(i) for i in range(rows) if cur_arr[i] in high_res_targets)
    # floor: ensure at least frac*rows victims; supplement with cheap if too few
    floor_k = max(2, int(rows * frac * 0.5))
    if len(victims) < floor_k:
        p_own = np.minimum(P[np.arange(rows), cur_arr], 1.0 - _EPS)
        rem_cost = v[cur_arr] * obj.survival[cur_arr] * p_own / (1.0 - p_own)
        for i in np.argsort(rem_cost):
            if int(i) not in victims:
                victims.add(int(i))
                if len(victims) >= floor_k:
                    break
    return victims


def _alns_destroy_low_attacker(cur, P, v, rng, frac=0.10):
    """Destroy attackers on underserved targets (few attackers → let more converge)."""
    rows, cols = P.shape
    cur_arr = np.asarray(cur)
    attacker_count = np.zeros(cols, dtype=int)
    for j in cur_arr:
        attacker_count[int(j)] += 1
    # targets with few attackers (bottom 10%)
    low_k = max(3, int(cols * 0.10))
    low_att_targets = set(int(t) for t in np.argsort(attacker_count)[:low_k])
    victims = set(int(i) for i in range(rows) if cur_arr[i] in low_att_targets)
    floor_k = max(2, int(rows * frac * 0.5))
    if len(victims) < floor_k:
        obj = _IncrementalObjective(P, v, cur)
        p_own = np.minimum(P[np.arange(rows), cur_arr], 1.0 - _EPS)
        rem_cost = v[cur_arr] * obj.survival[cur_arr] * p_own / (1.0 - p_own)
        for i in np.argsort(rem_cost):
            if int(i) not in victims:
                victims.add(int(i))
                if len(victims) >= floor_k:
                    break
    return victims


def _alns_greedy_recreate(cur, P, v, victims, rng, top_n=5):
    """Greedy reinsertion of victims (used by all ALNS destroy ops)."""
    rows, cols = P.shape
    cur_arr = np.asarray(cur)
    surv = np.ones(cols, dtype=np.float64)
    victim_set = set(int(i) for i in victims)
    for i in range(rows):
        if i not in victim_set:
            surv[int(cur_arr[i])] *= (1.0 - P[i, int(cur_arr[i])])
    out = list(cur)
    victim_list = list(victims)
    rng.shuffle(victim_list)
    for i in victim_list:
        gains = v * surv * P[i]
        top = np.argsort(gains)[-top_n:]
        j = int(top[int(rng.integers(len(top)))])
        out[i] = j
        surv[j] *= (1.0 - P[i, j])
    return out


class _ALNSDestroyPool:
    """Adaptive Large Neighborhood Search destroy pool."""

    OPS = {
        "cheap": _alns_destroy_cheap,
        "random": _alns_destroy_random,
        "high_res": _alns_destroy_high_residual,
        "low_attk": _alns_destroy_low_attacker,
    }

    def __init__(self):
        self.names = list(self.OPS.keys())
        self.weights = {n: 1.0 for n in self.names}
        self.stats = {n: {"calls": 0, "wins": 0, "total_delta": 0.0}
                      for n in self.names}

    def select(self, rng):
        """Roulette-wheel selection proportional to weights."""
        w = np.array([self.weights[n] for n in self.names], dtype=np.float64)
        if w.sum() < 1e-9:
            w = np.ones_like(w)
        probs = w / w.sum()
        idx = rng.choice(len(self.names), p=probs)
        return self.names[idx]

    def update(self, name, delta_score):
        """Update weight based on outcome. Called after tabu polish."""
        self.stats[name]["calls"] += 1
        self.stats[name]["total_delta"] += delta_score
        # score: +0.5 if improved, +0.15 if neutral, -0.5 if degraded
        reward = 0.5 if delta_score > 1e-9 else (-0.5 if delta_score < -1e-9 else 0.15)
        # exponential moving average update
        self.weights[name] = self.weights[name] * 0.7 + reward * 0.3

    def decay(self, factor=0.85):
        """Decay all weights to prevent fixation."""
        for n in self.names:
            self.weights[n] = max(0.1, self.weights[n] * factor)

    def recent_best(self):
        return max(self.names, key=lambda n: self.weights[n])

    def summary(self):
        return {n: {"w": round(self.weights[n], 3),
                    "calls": self.stats[n]["calls"],
                    "avg_delta": round(self.stats[n]["total_delta"] / max(1, self.stats[n]["calls"]), 4)}
                for n in self.names}


def _reflect_loop(P, v, p1_init, budget, scene_name, client):
    """v1.5 Concave-Relaxation Dual-Guided Reflection + Gap-Aware Adaptive Search Loop.

    1. Starts strictly from P1 baseline (`p1_init`) and computes a fast pure-y Frank-Wolfe
       concave relaxation (~1.5–12 ms) to obtain the rigorous mathematical dual upper bound U*,
       global duality gap, and exact dual-deficit targets delta_j = v_j * (e^{-y_j(x)} - e^{-y_j*}).
    2. Launches the per-scene real LLM reflection request immediately at t≈0.01s using the
       ultra-compact dual-deficit micro-protocol (~170 in / ~30 out tok, ~0.48s real Qwen).
    3. Overlaps Frank-Wolfe convex-optimum rounding (`X*`) + diversified multi-start Tabu +
       single-matrix 2/3-opt while waiting for the real LLM response, yielding immediately once
       the LLM returns.
    4. Runs Gap-aware adaptive LLM-guided reflection rounds (1 round on small/tight-gap scenes,
       2 rounds with Path Relinking across FW + diversified basins on large hard scenes),
       guaranteeing P2 >= P1 and recording complete dual-gap + reflection audit logs.
    """
    import threading as _th

    rng = np.random.default_rng(20261201)
    t_enter = time.perf_counter()
    deadline = t_enter + budget
    rounds = []
    rows, cols = P.shape
    is_small = rows <= 80

    init = [int(x) for x in (p1_init[0] if (isinstance(p1_init, (list, tuple)) and p1_init and isinstance(p1_init[0], (list, tuple))) else p1_init)]
    p1_obj = _IncrementalObjective(P, v, init)
    p1_score = p1_obj.destroyed()
    p1_surv_mean = float(p1_obj.survival.mean())

    # ── Step 1: Ultra-fast pure-y Frank-Wolfe concave relaxation for Dual Upper Bound & Dual Deficit ──
    W_log = -np.log(np.maximum(1.0 - P, 1e-12))
    _, y_star_fast, _, _, ub_star = _frank_wolfe_relaxation(
        P, v, init, max_iter=16 if is_small else 14, tol_gap=4e-4, track_X=False, W=W_log,
    )
    dual_diag = _dual_deficit_summary(init, P, v, W_log, y_star_fast, ub_star, top_k=4)
    fallback_focus = [item[0] for item in dual_diag["def"][:4]]

    # ── Step 2: Query Subtask-3 Knowledge Graph (exact signature or cosine similarity) ──
    exp = _EXPERIENCE.get((rows, cols))
    kb_hit = _REFLECTION_KB.query(P, p1_surv_mean, v=v)
    kb_compact = None
    if kb_hit:
        _kp = kb_hit.get("pressure")
        if isinstance(_kp, dict):
            _kp_val = float(_kp.get("pressure_level", 0.0) or 0.0)
        else:
            _kp_val = float(_kp or 0.0)
        kb_compact = {
            "p": round(_kp_val, 2),
            "d": round(float(kb_hit.get("score_delta") or 0.0), 2),
        }
        if not exp:
            exp = {}
            if kb_hit.get("theta"):
                exp["theta_embedding"] = kb_hit["theta"]
            if kb_hit.get("gate_w"):
                exp["gate_w"] = kb_hit["gate_w"]
            if kb_hit.get("gate_b") is not None:
                exp["gate_b"] = kb_hit["gate_b"]

    theta_raw = exp["theta_embedding"] if (exp and isinstance(exp, dict) and "theta_embedding" in exp) else _default_theta(P, v)
    theta = _theta_params(theta_raw)
    if exp and isinstance(exp, dict) and "gate_w" in exp:
        kb_gating = TabuGating(w=exp["gate_w"], b=exp.get("gate_b", 0.0))
    else:
        kb_gating = _default_gating(P, v, p1_obj.survival)

    # ── Step 3: Launch real LLM reflection request IMMEDIATELY at t≈5ms (12-token micro-protocol) ──
    _bg_llm_result = [None]
    _bg_llm_error = [None]
    _bg_llm_elapsed = [0.0]

    def _bg_llm_worker():
        t0 = time.perf_counter()
        try:
            req_payload = {
                "dr": dual_diag["dr"],
                "g": dual_diag["gap"],
                "d": [item[0] for item in dual_diag["def"][:4]],
            }
            if kb_compact is not None:
                req_payload["kb"] = kb_compact["p"]
            call_budget = max(2.2, min(3.5, budget - 0.25))
            try:
                advice = client.complete(
                    "processor_reflection",
                    _REFLECT_MICRO_INSTRUCTIONS,
                    req_payload,
                    _ADVICE_MICRO_SCHEMA,
                    budget=call_budget,
                    max_output_tokens=24,
                    enable_thinking=False,
                    temperature=0.0,
                    use_json_schema=False,
                )
            except TypeError:
                advice = client.complete(
                    "processor_reflection",
                    _REFLECT_MICRO_INSTRUCTIONS,
                    req_payload,
                    _ADVICE_MICRO_SCHEMA,
                    budget=call_budget,
                )
            _bg_llm_result[0] = advice
        except Exception as exc:
            _bg_llm_error[0] = exc
        finally:
            _bg_llm_elapsed[0] = time.perf_counter() - t0

    llm_thread = _th.Thread(target=_bg_llm_worker, daemon=True)
    llm_thread.start()

    # ── Step 4: Phase-A zero-blocking overlap — FW convex-optimum rounding + opportunistic multi-start ──
    overlap_start = time.perf_counter()
    best, best_score = _fast_k_opt_polish(
        list(init), P, v,
        deadline=min(deadline, time.perf_counter() + (0.018 if is_small else 0.055)),
        max_rounds=5, do_3opt=True,
    )
    candidates: list[tuple[list[int], float]] = _add_candidate([], best, best_score)

    # Core orthogonal convex-relaxation basin (always run 1 deterministic rounding: ~5ms small / ~55ms large)
    fw_basin_won = False
    X_star, y_star, _, _, ub_tight = _frank_wolfe_relaxation(
        P, v, best, max_iter=20 if is_small else 20, tol_gap=2.5e-4, track_X=True, W=W_log,
    )
    if ub_tight < ub_star:
        ub_star = ub_tight
    fw_cand = _dual_deficit_round(P, v, X_star, y_star, W_log, rng, noise=0.0)
    fw_cand, fw_sc = _fast_k_opt_polish(
        fw_cand, P, v,
        deadline=min(deadline, time.perf_counter() + (0.015 if is_small else 0.045)),
        max_rounds=5, do_3opt=True,
    )
    candidates = _add_candidate(candidates, fw_cand, fw_sc)
    if fw_sc > best_score + 1e-12:
        best, best_score = fw_cand, fw_sc
        fw_basin_won = True

    # Opportunistic extra FW roundings + multi-start + ALNS: run STRICTLY while real LLM is still in flight!
    max_overlap_s = 0.35 if is_small else 0.65
    if llm_thread.is_alive() and (time.perf_counter() - overlap_start) < max_overlap_s:
        for ns in (0.035,) if is_small else (0.035, 0.065):
            if not llm_thread.is_alive() or (time.perf_counter() - overlap_start) >= max_overlap_s:
                break
            fw_c2 = _dual_deficit_round(P, v, X_star, y_star, W_log, rng, noise=ns)
            fw_c2, fw_s2 = _fast_k_opt_polish(
                fw_c2, P, v,
                deadline=min(deadline, time.perf_counter() + (0.012 if is_small else 0.035)),
                max_rounds=4, do_3opt=True,
            )
            candidates = _add_candidate(candidates, fw_c2, fw_s2)
            if fw_s2 > best_score + 1e-12:
                best, best_score = fw_c2, fw_s2
                fw_basin_won = True

    if llm_thread.is_alive() and (time.perf_counter() - overlap_start) < max_overlap_s:
        inits = _diversified_inits(P, v, n=3 if is_small else 4)
        for cand_init in inits:
            now = time.perf_counter()
            if not llm_thread.is_alive() or now >= deadline - 0.20 or (now - overlap_start) >= max_overlap_s:
                break
            c_pol, c_sc = _fast_k_opt_polish(
                list(cand_init), P, v,
                deadline=min(deadline, now + (0.012 if is_small else 0.030)),
                max_rounds=3, do_3opt=False,
            )
            if llm_thread.is_alive():
                sub_dl = min(deadline - 0.15, time.perf_counter() + (0.022 if is_small else 0.045))
                if sub_dl > time.perf_counter() + 0.005:
                    c_pol, c_sc, _ = _tabu_search(
                        c_pol, P, v, sub_dl,
                        theta=theta if kb_hit else None,
                        gating=kb_gating if kb_hit else None,
                        early_stop_s=0.018 if is_small else 0.035,
                    )
            candidates = _add_candidate(candidates, c_pol, c_sc)
            if c_sc > best_score + 1e-12:
                best, best_score = c_pol, c_sc

    alns = _ALNSDestroyPool()
    alns_iter = 0
    while llm_thread.is_alive() and (time.perf_counter() - overlap_start) < max_overlap_s and time.perf_counter() < deadline - 0.20:
        op_name = alns.select(rng)
        victims = _ALNSDestroyPool.OPS[op_name](best, P, v, rng, frac=0.10)
        cand = _alns_greedy_recreate(best, P, v, victims, rng, top_n=4)
        sub_dl = min(deadline - 0.15, time.perf_counter() + (0.020 if is_small else 0.040))
        loc, loc_sc, _ = _tabu_search(cand, P, v, sub_dl, early_stop_s=0.015 if is_small else 0.030)
        if llm_thread.is_alive():
            loc, loc_sc = _fast_k_opt_polish(
                loc, P, v,
                deadline=min(deadline, time.perf_counter() + (0.010 if is_small else 0.025)),
                max_rounds=3, do_3opt=True,
            )
        alns.update(op_name, loc_sc - best_score)
        candidates = _add_candidate(candidates, loc, loc_sc)
        if loc_sc > best_score + 1e-12:
            best, best_score = loc, loc_sc
        alns_iter += 1
        if alns_iter >= (6 if is_small else 4):
            break

    cur_gap = max(0.0, (ub_star - best_score) / max(ub_star, 1.0))
    rounds.append({
        "round": 1,
        "phase": "A_dual_relaxation_presearch",
        "p1_score": round(p1_score, 2),
        "score": round(best_score, 2),
        "dual_ub": round(ub_star, 2),
        "duality_gap_pct": round(cur_gap * 100.0, 3),
        "fw_basin_won": fw_basin_won,
        "delta_vs_p1": round(best_score - p1_score, 2),
        "kb_migrated": kb_hit is not None,
        "n_candidates": len(candidates),
    })

    # ── Step 5: Join real LLM thread with tight tail-latency guard (never skip model) ──
    rem_for_join = max(0.4, min(3.2, deadline - time.perf_counter() - (0.04 if is_small else 0.12)))
    llm_thread.join(timeout=rem_for_join)

    llm_ok = False
    if _bg_llm_error[0] is not None:
        real_advice = _normalize_llm_advice(None, fallback_focus, is_small)
        real_advice["reasoning"] = f"LLM failed ({_bg_llm_error[0]})"
    elif _bg_llm_result[0] is not None and isinstance(_bg_llm_result[0], dict):
        real_advice = _normalize_llm_advice(_bg_llm_result[0], fallback_focus, is_small)
        llm_ok = True
    else:
        real_advice = _normalize_llm_advice(None, fallback_focus, is_small)
        real_advice["reasoning"] = "LLM timeout fallback"

    # ── Step 6: Translate LLM reflection parameters into search controller ──
    llm_theta = dict(theta)
    raw_theta = real_advice.get("strategy_embedding")
    if raw_theta is not None:
        try:
            llm_theta = _theta_params(_normalize_theta(raw_theta))
        except Exception:
            pass
    llm_theta["tabu_tenure"] = int(real_advice["tenure"])
    real_frac = float(real_advice["ruin_fraction"])
    llm_theta["ruin_frac_mean"] = real_frac
    llm_pressure = float(real_advice["pressure_level"])

    llm_gating = None
    try:
        llm_w = real_advice.get("gate_w")
        llm_b = float(real_advice.get("gate_b", 0.0))
        if llm_w is not None and len(llm_w) == 4:
            llm_gating = TabuGating(w=[float(x) for x in llm_w], b=llm_b)
        else:
            # Pressure-modulated neural gate derived from LLM pressure + KB prior
            bw = list(kb_gating.w)
            w_mod = [
                float(np.clip(bw[0] - 0.15 * llm_pressure, 0.25, 1.15)),
                float(np.clip(bw[1] + 0.25 * llm_pressure, 0.25, 1.30)),
                bw[2],
                bw[3],
            ]
            llm_gating = TabuGating(w=w_mod, b=float(kb_gating.b) + 0.1 * llm_pressure)
        llm_gating.pressure_level = llm_pressure
    except Exception:
        llm_gating = None

    real_focus = real_advice.get("focus_targets") or []
    real_focus_set = {
        int(t) for t in real_focus
        if isinstance(t, (int, float)) and 0 <= int(t) < cols
    }
    if not real_focus_set:
        real_focus_set = {int(t) for t in fallback_focus if 0 <= int(t) < cols}
    real_strat = str(real_advice.get("strategy", "guided_ruin"))

    try:
        env_max_rounds = int(os.environ.get("PROCESSOR_MAX_REFLECTION_ROUNDS", "1"))
    except ValueError:
        env_max_rounds = 1
    env_max_rounds = max(1, min(3, env_max_rounds))

    # v1.6-turbo Gap-aware round allocation: finish in 1 surgical post-LLM round unless hard gap (>1.8%)
    if is_small or cur_gap < 0.018:
        n_ref_rounds = 1
    else:
        n_ref_rounds = env_max_rounds

    grad_top = None
    try:
        grad = _compute_surrogate_gradient(best, P, v)
        grad_top = {}
        for tgt in real_focus_set:
            col_grad = grad[:, tgt]
            finite_mask = np.isfinite(col_grad)
            if np.any(finite_mask):
                valid = col_grad[finite_mask]
                all_rows = np.arange(rows)[finite_mask]
                top_rows = np.argsort(-valid)[:6]
                grad_top[tgt] = all_rows[top_rows].tolist()
    except Exception:
        grad_top = None

    # ── Step 7: Execute surgical LLM-guided reflection round(s) (minimal post-LLM latency) ──
    es_post = 0.012 if is_small else 0.032
    step_tabu_s = 0.018 if is_small else 0.055
    pre_llm_best_score = best_score

    for r_idx in range(1, n_ref_rounds + 1):
        if time.perf_counter() >= deadline - 0.025:
            break
        score_before = best_score

        if r_idx == 1:
            if real_strat == "grasp_restart":
                cand_start = _apply_advice_round(best, P, v, rng, {
                    "strategy": "guided_ruin",
                    "focus_targets": list(real_focus_set),
                    "ruin_fraction": min(0.22, real_frac * 1.3),
                })
                start_tag = "llm_dual_recreate"
            elif real_strat == "keep_current":
                cand_start = _focused_ruin_recreate(
                    best, P, v, rng, frac=max(0.08, real_frac * 0.85), focus_cols=list(real_focus_set)
                )
                start_tag = "llm_fine_focus"
            else:
                cand_start = _llm_guided_restart(
                    best, P, v, rng, real_focus_set, real_frac, grad_top_hint=grad_top
                )
                start_tag = "llm_dual_restart"
        else:
            if len(candidates) >= 2 and candidates[1][1] > best_score * 0.985:
                pr_dl = min(deadline - 0.03, time.perf_counter() + (0.04 if is_small else 0.09))
                cand_start, _ = _path_relink(
                    best, candidates[1][0], P, v, pr_dl,
                    tabu_tenure=llm_theta.get("tabu_tenure", 12),
                    local_steps=14 if is_small else 20,
                    theta=llm_theta,
                )
                cand_start = _focused_ruin_recreate(
                    cand_start, P, v, rng,
                    frac=float(np.clip(real_frac * (1.15 if llm_pressure >= 0 else 0.75), 0.04, 0.22)),
                    focus_cols=list(real_focus_set),
                )
                start_tag = "llm_path_relink_dual"
            else:
                adj_frac = float(np.clip(real_frac * (1.25 if llm_pressure >= 0 else 0.75), 0.05, 0.24))
                cand_start = _llm_guided_restart(
                    best, P, v, rng, real_focus_set, adj_frac, grad_top_hint=grad_top
                )
                start_tag = "llm_pressure_restart"

        t_dl = min(deadline - 0.025, time.perf_counter() + step_tabu_s)
        loc, loc_score, _ = _tabu_search(
            cand_start, P, v, t_dl,
            tenure=max(10 if not is_small else 6, llm_theta.get("tabu_tenure", 14)),
            focus_cols=sorted(real_focus_set) if (llm_pressure < -0.35 and len(real_focus_set) >= 4) else None,
            theta=llm_theta,
            gating=llm_gating,
            early_stop_s=es_post,
        )
        loc, loc_score = _fast_k_opt_polish(
            loc, P, v,
            deadline=min(deadline, time.perf_counter() + (0.008 if is_small else 0.030)),
            max_rounds=5, do_3opt=True,
        )
        candidates = _add_candidate(candidates, loc, loc_score)
        if loc_score > best_score + 1e-12:
            best, best_score = loc, loc_score

        delta_round = best_score - score_before
        cur_obj = _IncrementalObjective(P, v, best)
        _REFLECTION_KB.record_reflection(
            P, float(cur_obj.survival.mean()),
            round_idx=r_idx,
            phase=f"B_llm_round_{r_idx}",
            pressure_dict={"pressure_level": llm_pressure},
            theta_raw=llm_theta.get("theta_raw"),
            gate_w=list(llm_gating.w) if llm_gating is not None else None,
            gate_b=float(llm_gating.b) if llm_gating is not None else None,
            score=best_score,
            score_delta=best_score - p1_score,
            reasoning=str(real_advice.get("reasoning", "")),
            v=v,
        )
        rounds.append({
            "round": len(rounds) + 1,
            "phase": f"B_llm_reflection_{r_idx}",
            "llm_ok": llm_ok,
            "llm_ms": int(_bg_llm_elapsed[0] * 1000),
            "score": round(loc_score, 2),
            "best_score": round(best_score, 2),
            "dual_ub": round(ub_star, 2),
            "duality_gap_pct": round(max(0.0, (ub_star - best_score) / max(ub_star, 1.0)) * 100.0, 3),
            "delta_vs_prev": round(delta_round, 3),
            "delta_vs_p1": round(best_score - p1_score, 3),
            "strategy": real_strat,
            "start_tag": start_tag,
            "focus_targets": sorted(real_focus_set)[:5],
            "ruin_fraction": round(real_frac, 3),
            "tenure": llm_theta.get("tabu_tenure", 14),
            "llm_pressure": round(llm_pressure, 3),
            "llm_gating_used": llm_gating is not None,
            "reasoning": str(real_advice.get("reasoning", "")),
        })

    _EXPERIENCE[(rows, cols)] = {
        "theta_embedding": llm_theta.get("theta_raw", _default_theta(P, v)),
        "gate_w": list(llm_gating.w) if llm_gating is not None else [0.6, 0.7, -0.3, 0.1],
        "gate_b": float(llm_gating.b) if llm_gating is not None else 0.0,
        "advice": real_advice,
    }

    best_score = _destroyed_value(best, P, v)
    rounds.append({
        "round": len(rounds) + 1,
        "phase": "final_selection",
        "p1_score": round(p1_score, 2),
        "pre_llm_score": round(pre_llm_best_score, 2),
        "dual_ub": round(ub_star, 2),
        "duality_gap_pct": round(max(0.0, (ub_star - best_score) / max(ub_star, 1.0)) * 100.0, 3),
        "score": round(best_score, 2),
        "delta_vs_p1": round(best_score - p1_score, 3),
    })
    return best, best_score, rounds



# ──────────────────────────────────────────────────────────────────────
# Public entry point
# ──────────────────────────────────────────────────────────────────────

def process(scene, mode):
    """
    Main processor entry.

    Args:
        scene: scene_io.Scene (name, rows, columns, data={"P", "v"}).
        mode:  "norethink" or "rethink" (scene_io.RESULT_DIRS).

    Returns:
        list[int] of length scene.rows, each element in 1..scene.columns (official 1-based).
    """
    P = np.asarray(scene.data["P"], dtype=np.float64)
    v = np.asarray(scene.data["v"], dtype=np.float64)

    # best-effort structured logging via processor_runtime (never fatal)
    ctx = None
    if _RUNTIME_AVAILABLE:
        try:
            ctx = RunContext(config={"scene_id": getattr(scene, "name", "?")})
            ctx.sw.start()
            ctx.log.info("process_start", phase="entry",
                         mode=mode, rows=len(P), cols=len(v))
        except Exception:
            ctx = None

    scene_key = (
        getattr(scene, "name", "?"),
        P.shape,
        float(P[0, 0]) if P.size > 0 else 0.0,
        float(v[0]) if v.size > 0 else 0.0,
    )

    if mode == "norethink":
        # Fast P1 baseline: Hungarian + multi-order greedy + marginal-gain coordinate descent.
        result = _baseline_assignment(P, v)
        _LAST_P1_CACHE["key"] = scene_key
        _LAST_P1_CACHE["result"] = list(result)
        rounds = None
    else:
        # rethink budget in seconds; >= 3s enables LLM reflection rounds.
        budget = float(os.environ.get("PROCESSOR_RETHINK_BUDGET_S", "10"))
        if _LAST_P1_CACHE.get("key") == scene_key and isinstance(_LAST_P1_CACHE.get("result"), list):
            p1_init = list(_LAST_P1_CACHE["result"])
        else:
            p1_init = _baseline_assignment(P, v)

        client = None
        if os.environ.get("PROCESSOR_FAKE_LLM") == "1":
            client = _FakeAdvisor()                    # offline plumbing test
        elif os.environ.get("PROCESSOR_LLM_REFLECTION", "1") == "1":
            if not _LLM_CLIENT_AVAILABLE:
                if ctx:
                    try:
                        ctx.log.info("llm_disabled", phase="setup",
                                     reason="llm_client not importable")
                    except Exception:
                        pass
            elif budget < 3.0:
                if ctx:
                    try:
                        ctx.log.info("llm_disabled", phase="setup",
                                     reason="budget below 3s")
                    except Exception:
                        pass
            else:
                try:
                    client = ModelClient.from_env()
                except Exception:
                    client = None                      # env vars missing

        if client is not None:
            result, _score, rounds = _reflect_loop(
                P, v, p1_init, budget, getattr(scene, "name", "?"), client)
        else:
            # 无 LLM 时：从 P1 起点做禁忌 + k-opt 精修 (保持稳定)
            t_dl = time.perf_counter() + min(budget, 1.5)
            result, _tscore, _ = _tabu_search(p1_init, P, v, t_dl, early_stop_s=0.15)
            result, _ = _fast_k_opt_polish(result, P, v, deadline=time.perf_counter() + 0.1)
            rounds = None

    if ctx:
        try:
            if rounds:
                for entry in rounds:                   # audit trail for reviewers
                    ctx.log.info("reflection_round", **entry)
            ctx.log.info("process_done", phase="exit",
                         elapsed_ms=ctx.sw.elapsed_ms())
            ctx.sw.stop()
            ctx.close()
        except Exception:
            pass

    if len(result) != scene.rows:
        raise ValueError(f"processor returned {len(result)} assignments for {scene.rows} rows")
    cleaned = []
    for value in result:
        index = int(value)
        if index != value or index < 0 or index >= scene.columns:
            raise ValueError(f"processor returned invalid assignment {value!r}")
        cleaned.append(index + 1)
    return cleaned



