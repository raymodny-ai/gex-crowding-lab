# 阶段三：风险管理与仓位模型 — TODO List（修订版）

> 预计工期：2-3 周
> 前置依赖：阶段一（数据管道）✅、阶段二（信号融合与回测）✅

---

## 3.1 config.py 风险参数扩展

| ID | 任务 | 关键设计 |
|---|---|---|
| `p3-config` | `config.py` 新增阶段三参数组 | **Vol-targeting**：`VOL_TARGET_ANNUAL = 0.10`（目标年化波动率 10%）、`VOL_LOOKBACK = 20`（RV 回溯窗口）、`POSITION_MIN = 0.1` / `POSITION_MAX = 1.0`（仓位上下限）。**Kelly**：`KELLY_FRACTION = 0.5`（Half-Kelly）、`KELLY_LOOKBACK = 60`（回溯窗口）、`KELLY_MAX = 0.25`（单票上限）、`KELLY_MIN_TRADES = 30`（最小样本门槛）、`KELLY_SHRINKAGE_LOOKBACK = 100`（贝叶斯收缩完全生效的样本量）、`KELLY_FALLBACK = "vol_target"`（样本不足时的降级策略）。**硬止损**：`NEG_GAMMA_HARD_SL = 0.03`（3%）、`NEG_GAMMA_SL_STREAK_CURVE = {1: 0.03, 3: 0.024, 5: 0.018}`（参数曲线替代固定倍数，减少阈值跳变）。**组合热度**：`PORTFOLIO_HEAT_MAX = 0.06`（6%）、`HEAT_CORR_LOOKBACK = 60`（相关性矩阵回溯窗口）。**熔断**：`MAX_DRAWDOWN_CIRCUIT_BREAKER = 0.15`、`CIRCUIT_BREAKER_COOLDOWN_DAYS = 5`、`CIRCUIT_BREAKER_YELLOW_PCT = 0.6`（黄色预警阈值比例）。**换手统计**：`TURNOVER_REPORT_ENABLED = True` |

---

## 3.2 Vol-Targeting 仓位模型

| ID | 任务 | 关键设计 |
|---|---|---|
| `p3-vol-target` | `src/gex_crowding/risk/position_sizing.py` — `VolTargetSizer` 类 | **核心公式**：`position_weight = vol_target / realized_vol`，其中 `realized_vol = daily_ret.rolling(20).std() * sqrt(252)`。**仓位裁剪**：`clip(position_weight, POSITION_MIN, POSITION_MAX)`，防止低波过度杠杆、高波仓位过小。**负 Gamma 修正**：当 `regime_state == "negative"` 时，额外乘以 `neg_gamma_scale`（默认 0.7），同等波动率下自动降仓 30%。**与 engine.py 的集成**：输出 `target_weight` 序列传入 `RiskManagedBacktestEngine`，由引擎按调仓逻辑生成真实交易（而非简单缩放收益率），确保调仓路径、交易成本和持仓变动正确反映在交易记录上 |

---

## 3.3 Kelly / Fractional Kelly 仓位优化（含三道保护）

| ID | 任务 | 关键设计 |
|---|---|---|
| `p3-kelly` | `src/gex_crowding/risk/position_sizing.py` — `KellySizer` 类 | **Full Kelly 公式**：`f* = (win_rate × win_loss_ratio - (1 - win_rate)) / win_loss_ratio`。**三道保护机制**：① **最小样本门槛**：交易笔数 < `KELLY_MIN_TRADES`（30）时，不使用 Kelly，直接 fallback 到 vol_targeting；② **贝叶斯收缩**：30-100 笔之间，Kelly 输出向 0 线性收缩 `f_shrunk = f* × (n - min_trades) / (shrinkage_lookback - min_trades)`，减少小样本抖动；③ **负 Kelly 归零**：`f* < 0` 时直接置 0，不允许因估计噪声反向加杠杆。**分桶计算**：Kelly 按信号类型分桶（如 `negative_gamma_short`、`positive_gamma_mean_reversion`），避免不同胜率结构混合导致失真。**Fractional Kelly**：`f = f* × KELLY_FRACTION`（默认 0.5 = Half-Kelly）。**安全上限**：`min(f, KELLY_MAX)` ≤ 25%。**负 Gamma 调整**：负 Gamma 期间自动切换到 Quarter-Kelly。**输出**：与 `VolTargetSizer` 取 `min(vol_weight, kelly_f)`，双重保守 |
| `p3-kelly-guardrail` | `src/gex_crowding/risk/position_sizing.py` — Kelly 保护单元测试 | 验证：① 样本 < 30 → fallback 到 vol_target；② 30-100 笔时 shrinkage 系数正确；③ f* < 0 → 输出 0；④ 分桶计算不同信号类型独立 |

---

## 3.4 负 Gamma 硬止损逻辑（两层优先级架构）

| ID | 任务 | 关键设计 |
|---|---|---|
| `p3-hard-sl` | `src/gex_crowding/risk/stop_loss.py` — `RegimeAwareStopManager` 类 | **两层优先级架构**（非单一线性链）：**账户层**（先检查）：① `DrawdownController` 熔断检查 → 触发则冻结所有仓位，禁止新开仓 → ② 冷却期 / 恢复期仓位上限。**持仓层**（后检查，仅当账户层未冻结时）：① 负 Gamma 硬止损 → ② ATR 止损 → ③ 固定百分比止损 → ④ 信号反转止损 → ⑤ 最大持有期。**参数曲线止损**（替代固定倍数跳变）：`streak 1-2 → 3.0%`、`streak 3-4 → 2.4%`、`streak ≥ 5 → 1.8%`，通过 `NEG_GAMMA_SL_STREAK_CURVE` 字典配置，线性插值获取中间值。**exit_reason 扩展**：新增 `"neg_gamma_hard_sl"` 和 `"circuit_breaker"` 两种退出原因 |

---

## 3.5 最大回撤控制与组合热度管理（相关性调整）

| ID | 任务 | 关键设计 |
|---|---|---|
| `p3-drawdown` | `src/gex_crowding/risk/drawdown_control.py` — `DrawdownController` 类 | **实时回撤监控**：`current_drawdown = (peak - current) / peak`。**三级响应**：① **黄色预警**（回撤 > `MAX_DRAWDOWN_CIRCUIT_BREAKER × 0.6`，即 9%）→ 仓位减半 + 日志告警；② **红色熔断**（回撤 > 15%）→ 全部平仓，暂停交易 5 日；③ **恢复期**（熔断后 5 日内）→ 仓位上限 = 正常仓位 × 0.5，渐进恢复。**冷却期结束**后自动恢复，记录熔断事件供事后分析 |
| `p3-heat` | `src/gex_crowding/risk/portfolio_heat.py` — `PortfolioHeatManager` 类 | **相关性调整的组合热度**（升级自简单加总）：`heat ≈ sqrt(w^T × Σ × w)`，其中 `Σ` 为 `HEAT_CORR_LOOKBACK`（60 日）rolling covariance 矩阵，`w` 为持仓权重向量。对高相关资产（如 SPY/QQQ）自动放大风险估计，对低相关资产不过度高估。**单资产简化退化**：当只有单一标的时，退化为 `heat = |w| × σ`。**热度上限**：`PORTFOLIO_HEAT_MAX = 0.06`（6%），新开仓前检查 `current_heat + marginal_heat <= heat_max`。**与 VolTargetSizer 的关系**：VolTargetSizer 决定"理论仓位"，PortfolioHeatManager 决定"实际上限"，取 `min(theoretical, heat_limited)` |

---

## 3.6 风险输入数据契约（PIT 约束）

| ID | 任务 | 关键设计 |
|---|---|---|
| `p3-risk-contracts` | `src/gex_crowding/risk/data_contracts.py` — `RiskInputSnapshot` dataclass | **统一约束所有风控输入的时间可得性**：每个字段必须标注 `available_at` 时间戳，引擎在执行时校验 `available_at <= decision_time`，禁止使用未来数据。**字段定义**：`realized_vol: float`（截至 T-1 日的滚动 RV）、`atr: float`（截至 T-1 日的 ATR）、`regime_state: str`（截至 T 日收盘后的 GEX 判定）、`neg_gex_streak: int`（截至 T 日）、`drawdown_state: str`（截至 T-1 日的权益状态）、`heat_state: float`（截至 T-1 日的组合热度）、`decision_time: pd.Timestamp`。**校验方法**：`validate_pit()` → 若任何字段的 `available_at > decision_time` 则抛出 `PITViolationError` |
| `p3-pit-risk-test` | `scripts/test_phase3.py` — 风险字段 PIT 单测 | 专门检查：① `realized_vol` 使用 rolling window 不含当日收盘价；② ATR 计算截至 T-1；③ `drawdown_state` 基于 T-1 权益；④ 构造"未来数据注入"场景，确认 `validate_pit()` 正确拦截 |

---

## 3.7 增强回测引擎（集成风控层 + 归因输出）

| ID | 任务 | 关键设计 |
|---|---|---|
| `p3-enhanced-engine` | `src/gex_crowding/risk/enhanced_engine.py` — `RiskManagedBacktestEngine` 类 | **组合模式**（非继承）：内部持有 `BacktestEngine` 实例，在外层包装风控逻辑。**输入扩展**：在 `BacktestSignalInput` 基础上新增 `regime_state`、`neg_gex_streak`、`realized_vol` 序列，全部经 `RiskInputSnapshot.validate_pit()` 校验。**执行流程**（严格按两层优先级）：每日循环中 ① `DrawdownController.check()` → 账户冻结？② 若未冻结：`RegimeAwareStopManager.get_effective_sl()` → 动态止损 ③ `VolTargetSizer.get_weight()` + `KellySizer.get_weight()` → `min()` 合成理论仓位 ④ `PortfolioHeatManager.check_and_cap()` → 热度裁剪得实际 `target_weight` ⑤ 按 `target_weight` 生成真实调仓路径（非收益率缩放）。**输出扩展**：① `position_weights`：实际仓位权重序列；② `heat_series`：组合热度序列；③ `circuit_breaker_events`：熔断事件列表；④ **`risk_actions_log`**：记录每次减仓、热度裁剪、熔断、恢复的原因和参数；⑤ **`counterfactual_weights`**：记录"理论仓位"vs"风控后仓位"，支持逐层归因分析 |
| `p3-turnover-cost` | `src/gex_crowding/risk/enhanced_engine.py` — 换手与再平衡成本统计 | **换手统计**：`daily_turnover = |target_weight_t - target_weight_{t-1}|`，年化换手 = `Σ daily_turnover`。**再平衡频率**：`rebalance_days / total_days`。**成本归因**：将换手产生的额外交易成本从收益中拆分，输出 `gross_return`（不含成本）vs `net_return`（含成本），确保风控改善不被隐藏成本吞噬 |

---

## 3.8 risk 子包初始化与集成

| ID | 任务 | 关键设计 |
|---|---|---|
| `p3-init` | `src/gex_crowding/risk/__init__.py` | 导出 `VolTargetSizer`、`KellySizer`、`RegimeAwareStopManager`、`DrawdownController`、`PortfolioHeatManager`、`RiskManagedBacktestEngine`、`RiskInputSnapshot` |
| `p3-groups-v2` | `src/gex_crowding/backtest/groups.py` 扩展 — 新增 `run_all_groups_risk_managed()` | 使用 `RiskManagedBacktestEngine` 替代 `BacktestEngine`，对比有/无风控层的绩效差异。原有 `run_all_groups()` 保持不变（向后兼容） |

---

## 3.9 风控归因分析

| ID | 任务 | 关键设计 |
|---|---|---|
| `p3-attribution` | `src/gex_crowding/risk/attribution.py` — `RiskAttributionAnalyzer` 类 | **逐层剥离分析**：对同一组信号，分别运行 5 种配置：① Raw signal（无风控，固定仓位）→ ② + Vol targeting only → ③ + Kelly guardrail → ④ + Heat cap → ⑤ + Circuit breaker（全开）。**每层输出**：年化收益、Sharpe、MaxDD、Calmar、年换手率、交易笔数。**归因表**：对比相邻配置的差异值，明确每层风控对收益、回撤、换手的边际贡献。**可视化**：输出 Markdown 格式的归因对比表（供 CLI 打印） |

---

## 3.10 样本外与压力测试

| ID | 任务 | 关键设计 |
|---|---|---|
| `p3-oos-risk` | `src/gex_crowding/risk/stress_test.py` — `RiskStressTester` 类 | **分年验证**：将回测区间按年拆分，分别计算风控指标，识别"风控只在极端年份有效"的假象。**高波动阶段压力测试**：在 2020（COVID）、2022（Fed Tightening）、2024（Yen Carry Unwind）等子区间单独跑，对比平稳年份（2017、2019、2023）的风控表现。**样本外锁参**：前 70% 选参，后 30% 只做一次锁参验证，比较 IS vs OOS 的风控指标一致性 |

---

## 3.11 集成测试与里程碑验证（三层测试）

| ID | 任务 | 关键设计 |
|---|---|---|
| `p3-test` | `scripts/test_phase3.py` — 三层测试体系 | **单元测试**（公式、阈值、状态迁移）：① `VolTargetSizer` 高/低波动率区间缩放正确；② `KellySizer` 三道保护（min trades / shrinkage / neg→0）；③ `RegimeAwareStopManager` 正/负 Gamma 止损距离差异 + streak 曲线插值；④ `DrawdownController` 三级响应与熔断冷却；⑤ `PortfolioHeatManager` 相关性调整热度裁剪。**路径测试**（状态机完整性）：⑥ 熔断触发 → 5 日 cooldown 严格执行 → 恢复期仓位上限 0.5 → 完全恢复；⑦ PIT 校验拦截未来数据。**归因测试**：⑧ 同一信号下分别只开 vol targeting / 只开 hard stop / 只开 heat cap / 全开，对比每层贡献 |
| `p3-verify` | 里程碑验证：量化验收标准 | **验收条件**（全部满足才算通过）：① MaxDD 相对无风控下降 ≥ 20%；② Calmar Ratio 改善（风控后 > 风控前）；③ 年换手率上升不超过 2.5×（风控层不产生过度交易）；④ 样本外表现不明显劣化（OOS Sharpe ≥ IS Sharpe × 0.7）；⑤ PIT 校验零违规 |

---

## 文件结构预览

```
src/gex_crowding/
├── risk/                          ← 新增子包
│   ├── __init__.py                ← p3-init
│   ├── data_contracts.py          ← p3-risk-contracts（PIT 约束）
│   ├── position_sizing.py         ← p3-vol-target + p3-kelly + p3-kelly-guardrail
│   ├── stop_loss.py               ← p3-hard-sl（两层优先级）
│   ├── drawdown_control.py        ← p3-drawdown
│   ├── portfolio_heat.py          ← p3-heat（相关性调整）
│   ├── enhanced_engine.py         ← p3-enhanced-engine + p3-turnover-cost
│   ├── attribution.py             ← p3-attribution（风控归因）
│   └── stress_test.py             ← p3-oos-risk（压力测试）
├── config.py                      ← p3-config（追加阶段三参数组）
├── backtest/
│   └── groups.py                  ← p3-groups-v2（扩展风控回测入口）
└── ...
scripts/
└── test_phase3.py                 ← p3-test + p3-pit-risk-test + p3-verify
```

---

## 与阶段二的集成关系

- **engine.py 不动**：`BacktestEngine` 和 `BacktestSignalInput` 保持不变，`RiskManagedBacktestEngine` 通过组合模式包装
- **groups.py 向后兼容**：原 `run_all_groups()` 仍使用固定仓位，新增 `run_all_groups_risk_managed()` 使用风控引擎
- **config.py 追加**：阶段三参数组追加在阶段二参数组之后，不影响现有参数

---

## 风控执行架构（两层优先级）

```
┌──────────────────────────────────────────────────────────────┐
│                     账户层（先检查）                           │
│                                                              │
│  DrawdownController.check()                                  │
│    ├─ 黄色预警 (DD > 9%)  → 仓位减半                         │
│    ├─ 红色熔断 (DD > 15%) → 全部平仓 + 冻结 5 日             │
│    └─ 恢复期 (冷却中)     → 仓位上限 × 0.5                   │
│                                                              │
│  若账户冻结 → 跳过持仓层，直接输出 FLAT                       │
└──────────────────────────┬───────────────────────────────────┘
                           │ 未冻结
┌──────────────────────────▼───────────────────────────────────┐
│                     持仓层（后检查）                           │
│                                                              │
│  ① 负 Gamma 硬止损 (streak 曲线: 3.0% → 2.4% → 1.8%)       │
│  ② ATR 止损 (14日ATR × 2.0)                                 │
│  ③ 固定百分比止损 (5%)                                       │
│  ④ 信号反转止损                                              │
│  ⑤ 最大持有期 (20日)                                         │
└──────────────────────────────────────────────────────────────┘
```

---

## 仓位计算流程（含 Kelly 保护）

```
                    ┌─────────────────┐
                    │  VolTargetSizer  │  weight = vol_target / realized_vol
                    └────────┬────────┘
                             │
                    ┌────────▼────────┐
                    │   KellySizer     │
                    │  ┌─────────────┐ │
                    │  │ n < 30?     │─┼──→ fallback = vol_target only
                    │  │ 30 ≤ n <100?│─┼──→ shrinked Kelly (向0收缩)
                    │  │ n ≥ 100?    │─┼──→ standard fractional Kelly
                    │  │ f* < 0?     │─┼──→ clamp to 0
                    │  └─────────────┘ │
                    └────────┬────────┘
                             │
                    ┌────────▼────────┐
                    │  min(vol, kelly) │  双重保守取较小值
                    └────────┬────────┘
                             │
                    ┌────────▼────────┐
                    │ 负 Gamma 修正    │  regime=="negative" → ×0.7
                    └────────┬────────┘
                             │
                    ┌────────▼────────┐
                    │ PortfolioHeat    │  sqrt(w^T Σ w) 相关性调整
                    └────────┬────────┘
                             │
                    ┌────────▼────────┐
                    │ clip(min, max)   │  最终仓位 ∈ [0.1, 1.0]
                    └────────┬────────┘
                             │
                    ┌────────▼────────┐
                    │ target_weight    │  → engine 生成真实调仓路径
                    └─────────────────┘
```

---

## 止损参数曲线（替代固定倍数跳变）

```
neg_gex_streak    有效止损距离
─────────────    ──────────────
  1 - 2 日         3.0%
  3 - 4 日         2.4%
  ≥ 5 日           1.8%

中间值线性插值：streak=2.5 → 2.7%
```
