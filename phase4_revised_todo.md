# 阶段四：运行化部署与监控 — 修订版 TODO List

> 预计工期：2-3 周  
> 前置依赖：阶段一（数据管道）✅、阶段二（信号融合与回测）✅、阶段三（风险管理与仓位模型）✅  
> 当前阶段目标：**不接真实券商、不做 OMS**，先完成 `signal-only` / `paper-sim` 模式下的自动运行、PIT 校验、监控告警、审计追踪、报告输出与恢复机制。

---

## 4.1 config.py 阶段四参数扩展（去券商版）

| ID | 任务 | 关键设计 |
|---|---|---|
| `p4-config` | `config.py` 新增阶段四参数组 | **运行模式**：`TRADING_MODE = "signal_only" / "paper_sim"`，默认 `signal_only`。**调度参数**：`LIVE_SIGNAL_TIME = "17:00"`、`DAILY_REPORT_TIME = "17:10"`、`HEALTH_CHECK_INTERVAL_MIN = 30`。**PaperSim 账户参数**：`PAPER_INITIAL_EQUITY`、`PAPER_FEE_BPS`、`PAPER_SLIPPAGE_BPS`、`PAPER_REBALANCE_AT = "next_open"`。**风险闸门**：`MAX_DAILY_LOSS_PCT = 0.03`、`MAX_STALE_DATA_HOURS = 48`、`SIGNAL_FREEZE_AFTER_FAILURE = True`。**通知**：`TELEGRAM_BOT_TOKEN`、`TELEGRAM_CHAT_ID`、`SMTP_HOST`、`SMTP_USER`、`SMTP_PASS`。**审计**：`AUDIT_LOG_ENABLED = True`、`EVENT_LOG_APPEND_ONLY = True`、`RUN_ARTIFACT_DIR = DATA_DIR / "runtime"`。**环境切换**：去掉 `PAPER_TO_LIVE_SWITCH`，避免阶段四过早引入 live 布尔开关。 |

---

## 4.2 运行模式管理（signal-only / paper-sim）

| ID | 任务 | 关键设计 |
|---|---|---|
| `p4-mode-manager` | `src/gex_crowding/runtime/mode_manager.py` — `RuntimeModeManager` | **仅保留两种模式**：① `signal_only`：只生成信号、风控权重、日报和告警，不产生任何模拟成交；② `paper_sim`：按阶段三的 `target_weight` 与调仓规则生成本地模拟持仓、成交和权益曲线。**切换原则**：默认从 `signal_only` 开始，连续运行稳定后再切 `paper_sim`。**安全约束**：模式切换需要 CLI 明确指定，不允许隐式自动升级。 |
| `p4-shadow-lite` | `src/gex_crowding/runtime/shadow_runner.py` — `ShadowRunner` | 在 `paper_sim` 模式下，同时保留一个“纯信号但不成交”的影子轨道，对比“信号正确性”和“调仓后绩效差异”。**用途**：拆分策略问题与执行仿真问题，避免把 paper-sim 偏差误当信号失效。 |

---

## 4.3 Paper Simulation 本地运行器

| ID | 任务 | 关键设计 |
|---|---|---|
| `p4-paper-sim` | `src/gex_crowding/runtime/paper_simulator.py` — `PaperSimulationRunner` | **定位**：不是券商模拟器，而是“本地状态化运行器”。输入 `target_weight`、价格、风险闸门，输出模拟持仓、调仓记录、权益曲线。**成交逻辑**：使用阶段二/三回测一致的 next-open 或 next-bar 规则，费用与滑点取配置值。**持久化**：账户状态、持仓、最新权益、最近调仓动作写入数据库或本地状态文件，重启后可恢复。 |
| `p4-paper-state` | `src/gex_crowding/runtime/state_store.py` — `RuntimeStateStore` | 存储 `latest_signal`、`latest_target_weight`、`paper_positions`、`equity_curve`、`cooldown_state`、`last_successful_run_at`。**原则**：状态持久化必须与研究主库分离逻辑清晰，但建议默认写 PostgreSQL，必要时导出 JSON 快照。 |

---

## 4.4 端到端信号运行管道

| ID | 任务 | 关键设计 |
|---|---|---|
| `p4-live-signal-lite` | `src/gex_crowding/runtime/live_pipeline.py` — `LiveSignalPipeline` | **端到端流程**：① 拉取/读取当日 GEX 数据；② 拉取 PCR / NAAIM / AAII；③ 更新 crowding score；④ Gamma Flip 判定；⑤ 二维信号矩阵生成；⑥ 风控仓位计算；⑦ PIT/新鲜度/质量校验；⑧ 输出 `SignalDecision`；⑨ 若为 `paper_sim`，交给 `PaperSimulationRunner` 更新组合状态；⑩ 推送通知与落审计日志。 |
| `p4-feature-parity` | `src/gex_crowding/runtime/parity_check.py` — `FeatureParityChecker` | 检查 runtime pipeline 与回测/research pipeline 在相同 PIT 输入下是否生成相同的 `regime_state`、`crowding_score`、`signal_direction`、`target_weight`。**用途**：保证“实盘逻辑 = 回测逻辑”。 |
| `p4-pit-gate` | `src/gex_crowding/runtime/pit_guard.py` — `PITGuard` | 在进入信号层前统一检查：① `available_at <= decision_time`；② 数据年龄未超 `MAX_STALE_DATA_HOURS`；③ 周频指标如果当日无新值，则只能使用上一个合法 PIT 值；④ 任一关键字段缺失时冻结该次信号，不允许默默降级。 |

---

## 4.5 调度与交易日历

| ID | 任务 | 关键设计 |
|---|---|---|
| `p4-scheduler-v2` | `src/gex_crowding/scheduler/tasks.py` 扩展 | **新增任务**：① `run_daily_pipeline`：盘后先更新原始数据和特征；② `run_live_signal_pipeline`：17:00 ET 生成信号；③ `run_daily_report`：17:10 ET 生成并推送日报；④ `run_health_check`：每 30 分钟；⑤ `run_runtime_reconcile`：每日启动与收盘后校验 runtime 状态完整性。 |
| `p4-session-calendar` | `src/gex_crowding/runtime/session_calendar.py` — `SessionCalendar` | **功能**：识别交易日、半日市、节假日、提前收市与盘后执行窗口。**原因**：不能只靠固定时钟运行；半日市或节假日前后，信号时间和报告时间都要跟随日历变化。 |

---

## 4.6 监控与告警系统

| ID | 任务 | 关键设计 |
|---|---|---|
| `p4-notifier` | `src/gex_crowding/monitoring/notifier.py` — `NotificationManager` | **多渠道通知**：Telegram、Email、本地日志。统一接口 `send_alert(level, title, message, tags=None)`。**限流**：同类告警 5 分钟内不重复发送。**模板**：信号生成、PIT 失败、数据陈旧、风控冻结、运行恢复、日报完成。 |
| `p4-monitor` | `src/gex_crowding/monitoring/dashboard.py` — `SystemMonitor` | **监控指标**：① runtime 最新状态；② 最近一次信号结果；③ 最近一次 paper-sim 调仓；④ 数据新鲜度；⑤ 任务耗时；⑥ 风控冻结状态；⑦ parity check 通过率；⑧ stale-data 次数。**重点**：阶段四先不监控订单状态，而是监控“信号是否按预期生成”和“运行状态是否一致”。 |
| `p4-health` | `src/gex_crowding/monitoring/health_check.py` — `HealthChecker` | **健康检查项**：① 数据源可达性；② PostgreSQL/本地状态存储可写性；③ 磁盘空间；④ 内存使用；⑤ 定时任务最近一次执行状态；⑥ 信号管道最近一次是否成功；⑦ PITGuard 是否有连续失败。异常立即推送 critical。 |
| `p4-alert-rules` | `src/gex_crowding/monitoring/alert_rules.py` | 把告警阈值规则化，例如：连续 2 次信号失败、连续 1 次 PIT 校验失败、连续 3 次数据源异常、parity mismatch > 1%、报告生成失败。避免这些规则散落在代码里。 |

---

## 4.7 日志、审计与事件流

| ID | 任务 | 关键设计 |
|---|---|---|
| `p4-audit` | `src/gex_crowding/runtime/audit.py` — `RuntimeAuditLogger` | 将审计从“交易摘要”改成 **事件流**。最小事件包括：`pipeline_started`、`data_loaded`、`pit_validated`、`signal_generated`、`risk_capped`、`paper_rebalanced`、`report_generated`、`alert_sent`、`pipeline_failed`、`runtime_recovered`。 |
| `p4-event-schema` | `src/gex_crowding/runtime/event_schema.py` | 统一 `AuditEvent` 数据结构：`event_id`、`run_id`、`event_type`、`event_ts`、`symbol_scope`、`payload_json`、`severity`、`lineage_ref`。**原则**：append-only，不覆写历史事件。 |
| `p4-perf-log` | `src/gex_crowding/monitoring/performance_logger.py` — `PerformanceLogger` | `paper_sim` 下记录每日权益快照、收益率、drawdown、heat、target_weight、实际持仓。**对比**：生成 `runtime_vs_backtest` 偏差报告，用于识别滑点、调仓规则或日历差异造成的漂移。 |
| `p4-reconcile` | `src/gex_crowding/runtime/reconciliation.py` — `RuntimeReconciler` | 每次启动和每日收盘后检查：runtime 状态文件 / DB 中的权益、持仓、最后一次信号、最后一次调仓是否自洽。**目标**：先解决“本地运行状态可对账”，为后续接真实执行层打基础。 |

---

## 4.8 灾难恢复与运行冻结机制

| ID | 任务 | 关键设计 |
|---|---|---|
| `p4-resilience` | `src/gex_crowding/runtime/resilience.py` — `ResilienceManager` | **适配无券商版**：网络断连、数据源失败、状态存储失败、任务崩溃时进入 `frozen` 状态；系统只允许发告警和生成诊断报告，不允许继续推进新的 paper 调仓。恢复后需要显式解冻。 |
| `p4-freeze-switch` | `src/gex_crowding/runtime/freeze_switch.py` — `FreezeSwitch` | 替代 live kill switch。功能：① CLI 手动冻结；② PIT 连续失败自动冻结；③ 数据陈旧超阈值自动冻结；④ 日内模拟亏损超过上限自动冻结。**阶段四目标**：先确保系统“会停”，再考虑以后“如何安全下单”。 |
| `p4-crash-recovery` | `src/gex_crowding/runtime/crash_recovery.py` | 进程重启时自动恢复：读取 `RuntimeStateStore`、补齐未完成日报、标记上一次中断运行为 failed，并生成恢复事件写入审计日志。 |

---

## 4.9 每日报告与运行报告

| ID | 任务 | 关键设计 |
|---|---|---|
| `p4-report` | `src/gex_crowding/monitoring/daily_report.py` — `DailyReportGenerator` | **报告内容**：① 今日信号摘要；② GEX 关键价位（Flip / Call Wall / Put Wall）；③ crowding score 与分位；④ 风控权重与 heat；⑤ 如果是 `paper_sim`，附权益变化与模拟持仓；⑥ PIT 校验状态；⑦ 与回测/研究信号的一致性；⑧ 是否发生冻结或恢复事件。 |
| `p4-runtime-report` | `src/gex_crowding/monitoring/runtime_report.py` | 新增“系统运行报告”，专门展示：任务成功率、平均耗时、告警次数、stale-data 次数、parity mismatch 次数。不要把系统健康信息和策略日报混在一起。 |

---

## 4.10 CLI 入口与运维脚本（去下单版）

| ID | 任务 | 关键设计 |
|---|---|---|
| `p4-cli` | `scripts/run_live.py` — 运行化 CLI 入口 | **子命令**：① `status`：查看系统状态；② `signal`：手动触发一次信号生成；③ `paper`：手动跑一次 paper-sim 更新；④ `report`：生成日报；⑤ `freeze`：手动冻结；⑥ `unfreeze`：人工确认解冻；⑦ `health`：执行健康检查；⑧ `parity`：运行一致性检查。阶段四去掉 `trade`、`live`、`kill` 等真实执行命令。 |
| `p4-runbook` | `docs/runbooks/phase4_runtime.md` | 编写运维手册：启动顺序、调度依赖、freeze/unfreeze 条件、故障排查步骤、日报生成时序、半日市处理规则。文档在阶段四就要写，不要等接券商后再补。 |

---

## 4.11 测试体系与阶段四里程碑验证

| ID | 任务 | 关键设计 |
|---|---|---|
| `p4-test` | `scripts/test_phase4.py` — 三层测试体系 | **单元测试**：① `PITGuard` 校验；② `FeatureParityChecker` 一致性；③ `RuntimeStateStore` 读写；④ `FreezeSwitch` 状态切换；⑤ `NotificationManager` mock。**集成测试**：⑥ `LiveSignalPipeline` 端到端跑通；⑦ `paper_sim` 更新组合状态；⑧ 报告生成；⑨ 崩溃恢复。**异常测试**：⑩ 数据陈旧；⑪ PIT 失败；⑫ 状态损坏；⑬ freeze 后禁止继续调仓。 |
| `p4-verify` | 里程碑验证：运行稳定性验收 | **验收条件**：① 相同 PIT 输入下 runtime 与回测信号一致性 ≥ 99%；② 连续 2-4 周自动运行成功率达标；③ 无未解释的 parity mismatch；④ 无 silent failure；⑤ freeze / recovery 机制测试通过；⑥ `paper_sim` 的收益路径可解释且与回测偏差在可接受区间内。 |
| `p4-oos-runtime` | 样本外运行验证 | 在真实每日更新节奏下连续运行，不只看历史回放。重点验证“时序、数据可得性、调度、状态恢复”而不是只看收益。 |

---

## 文件结构预览

```text
src/gex_crowding/
├── runtime/                         ← 新增运行化子包
│   ├── __init__.py
│   ├── mode_manager.py             ← p4-mode-manager
│   ├── shadow_runner.py            ← p4-shadow-lite
│   ├── paper_simulator.py          ← p4-paper-sim
│   ├── state_store.py              ← p4-paper-state
│   ├── live_pipeline.py            ← p4-live-signal-lite
│   ├── parity_check.py             ← p4-feature-parity
│   ├── pit_guard.py                ← p4-pit-gate
│   ├── audit.py                    ← p4-audit
│   ├── event_schema.py             ← p4-event-schema
│   ├── reconciliation.py           ← p4-reconcile
│   ├── resilience.py               ← p4-resilience
│   ├── freeze_switch.py            ← p4-freeze-switch
│   ├── crash_recovery.py           ← p4-crash-recovery
│   └── session_calendar.py         ← p4-session-calendar
├── monitoring/
│   ├── __init__.py
│   ├── notifier.py                 ← p4-notifier
│   ├── dashboard.py                ← p4-monitor
│   ├── health_check.py             ← p4-health
│   ├── alert_rules.py              ← p4-alert-rules
│   ├── performance_logger.py       ← p4-perf-log
│   ├── daily_report.py             ← p4-report
│   └── runtime_report.py           ← p4-runtime-report
├── scheduler/
│   └── tasks.py                    ← p4-scheduler-v2
├── config.py                       ← p4-config
└── ...
scripts/
├── run_live.py                     ← p4-cli
└── test_phase4.py                  ← p4-test
docs/
└── runbooks/
   └── phase4_runtime.md            ← p4-runbook
```

---

## 与前三阶段的集成关系

```text
阶段一（数据管道）
  raw / silver / features / PIT panel
      └──→ runtime/live_pipeline.py 读取合法 PIT 输入

阶段二（信号融合）
  signals/gamma_flip.py
  signals/signal_matrix.py
      └──→ runtime/live_pipeline.py 生成当日信号

阶段三（风险管理）
  risk/position_sizing.py
  risk/drawdown_control.py
  risk/portfolio_heat.py
      └──→ runtime/live_pipeline.py 生成 target_weight 与 freeze 条件

阶段四（运行化）
  runtime/pit_guard.py
  runtime/paper_simulator.py
  runtime/reconciliation.py
  monitoring/*.py
      └──→ 完成 signal-only / paper-sim 自动运行、审计、报告、告警
```

---

## 阶段四的关键原则

```text
1. 先确保 runtime 与 backtest/research 逻辑一致
2. 先确保系统会因错误而冻结，不会静默继续运行
3. 先确保 paper-sim 状态可恢复、可对账、可审计
4. 先确保调度时序与 PIT 口径正确
5. 暂不引入真实券商和 OMS，避免把执行复杂度过早带入系统
```

---

## 建议的阶段四验收重点

- 信号一致性，不是先看收益率。
- PIT 合法性，不是先看自动化炫不炫。
- freeze/recovery 是否可靠，不是先看通知渠道多少。
- paper-sim 与回测偏差是否可解释，不是要求完全相同。
