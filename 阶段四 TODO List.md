# 阶段四：实盘/模拟盘部署与监控 — TODO List

> 预计工期：3-4 周（含模拟盘验证期）
> 前置依赖：阶段一（数据管道）✅、阶段二（信号融合与回测）✅、阶段三（风险管理与仓位模型）✅

---

## 4.1 config.py 阶段四参数扩展

| ID | 任务 | 关键设计 |
|---|---|---|
| `p4-config` | `config.py` 新增阶段四参数组 | **经纪商选择**：`BROKER = "alpaca"` / `"ibkr"` / `"paper"`（默认 paper，模拟盘先行）。**Alpaca**：`ALPACA_API_KEY` / `ALPACA_SECRET_KEY`（从 `.env` 读取）、`ALPACA_BASE_URL = "https://paper-api.alpaca.markets"`（模拟盘）/ `"https://api.alpaca.markets"`（实盘）。**IBKR**：`IBKR_HOST = "127.0.0.1"`、`IBKR_PORT = 7497`（TWS 模拟盘）/ `7496`（实盘）、`IBKR_CLIENT_ID = 1`、`IBKR_ACCOUNT`。**账户参数**：`LIVE_ACCOUNT_EQUITY`（实盘初始权益，用于 target_weight → 下单数量映射）、`MAX_SINGLE_ORDER_PCT = 0.10`（单笔订单占总权益上限 10%）、`MAX_DAILY_LOSS_PCT = 0.03`（日内亏损熔断 3%）。**执行参数**：`ORDER_TYPE = "limit"` / `"market"`、`LIMIT_PRICE_OFFSET = 0.001`（限价单偏移 0.1%）、`ORDER_TIMEOUT_SECONDS = 120`（订单超时取消）、`MAX_SLIPPAGE_BPS = 20`（最大可接受滑点 20bps）、`ORDER_RETRY_MAX = 3`（重试次数）、`ORDER_RETRY_DELAY = 5`（重试间隔秒）。**通知**：`TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID`（从 `.env` 读取）、`ALERT_ON_SIGNAL = True`、`ALERT_ON_FILL = True`、`ALERT_ON_ERROR = True`、`DAILY_REPORT_TIME = "16:30"`（每日报告推送时间）。**运行模式**：`TRADING_MODE = "paper"` / `"live"` / `"signal_only"`（仅信号不下单）、`PAPER_TO_LIVE_SWITCH = False`（一键切换标志）。**日志**：`TRADE_LOG_DIR = DATA_DIR / "logs"`、`AUDIT_LOG_ENABLED = True` |

---

## 4.2 经纪商 API 对接

| ID | 任务 | 关键设计 |
|---|---|---|
| `p4-broker-base` | `src/gex_crowding/execution/broker.py` — `BrokerBase` 抽象基类 | **统一接口**（与具体券商解耦）：`get_account_info() → AccountInfo`、`get_positions() → list[Position]`、`place_order(order: OrderRequest) → OrderResult`、`cancel_order(order_id: str) → bool`、`get_order_status(order_id: str) → OrderStatus`、`get_market_data(symbol: str) → MarketSnapshot`。**错误处理**：所有方法返回 `Result[T, BrokerError]` 模式，不直接抛异常，便于上层重试逻辑。 |
| `p4-alpaca` | `src/gex_crowding/execution/alpaca_broker.py` — `AlpacaBroker` 实现类 | **REST API 对接**：Alpaca Trading API v2（`/v2/orders`、`/v2/positions`、`/v2/account`）。**认证**：从 `config.ALPACA_API_KEY` / `ALPACA_SECRET_KEY` 读取，注入 HTTP header。**模拟盘/实盘**：通过 `ALPACA_BASE_URL` 自动切换（paper-api vs api）。**限流处理**：Alpaca 限制 200 req/min，实现指数退避重试（`ORDER_RETRY_MAX` 次）。**WebSocket 行情**（可选）：用于实时价格获取，替代轮询。 |
| `p4-ibkr` | `src/gex_crowding/execution/ibkr_broker.py` — `IBKRBroker` 实现类 | **ib_insync 库对接**：连接本地 TWS/IB Gateway（`IBKR_HOST:IBKR_PORT`）。**账户/持仓**：`ib.accountValues()` / `ib.positions()`。**下单**：`ib.placeOrder(contract, order)`，支持 `MarketOrder` / `LimitOrder` / `StopOrder`。**连接管理**：自动重连（`ib.disconnectedEvent` 回调）、心跳检测。**注意**：IBKR 为异步 API，需封装为同步接口供上层调用。 |
| `p4-paper` | `src/gex_crowding/execution/paper_broker.py` — `PaperBroker` 模拟券商 | **纯本地模拟**：不调用任何外部 API，内部维护虚拟账户 + 持仓状态。**订单执行**：立即成交（模拟市价单）或按限价条件判断。**滑点模拟**：按 `BACKTEST_SLIPPAGE` 配置添加随机滑点。**用途**：开发调试 + 模拟盘验证，与实盘券商共用完全相同的上层调用逻辑。**持久化**：虚拟账户状态存入 SQLite（`paper_account` 表），重启后恢复。 |
| `p4-broker-factory` | `src/gex_crowding/execution/broker_factory.py` — `create_broker()` 工厂函数 | **按 `config.BROKER` 创建对应实例**：`"alpaca"` → `AlpacaBroker()`、`"ibkr"` → `IBKRBroker()`、`"paper"` → `PaperBroker()`。**验证**：创建后自动调用 `get_account_info()` 测试连接，失败则报错并降级到 PaperBroker。 |

---

## 4.3 订单管理系统（OMS）与执行逻辑

| ID | 任务 | 关键设计 |
|---|---|---|
| `p4-order-types` | `src/gex_crowding/execution/order_types.py` — 订单数据结构 | **OrderRequest dataclass**：`symbol`、`side`（buy/sell）、`quantity`（整数股数）、`order_type`（market/limit/stop）、`limit_price`（可选）、`stop_price`（可选）、`time_in_force`（day/gtc/ioc）、`metadata`（信号来源、regime_state 等）。**OrderResult dataclass**：`order_id`、`status`（pending/filled/partially_filled/cancelled/rejected）、`filled_qty`、`avg_fill_price`、`timestamp`。**OrderStatus enum**：标准化各券商返回状态。 |
| `p4-oms` | `src/gex_crowding/execution/oms.py` — `OrderManager` 订单管理器 | **核心职责**：① 将 `target_weight` 转化为具体订单（计算目标股数 = `floor(target_weight × account_equity / current_price)`）；② 与当前持仓对比，生成差量订单（delta shares）；③ 管理订单生命周期（提交 → 等待 → 部分成交 → 完全成交/取消）。**部分成交处理**：超时 `ORDER_TIMEOUT_SECONDS` 后取消未成交部分，记录部分成交数量，下次信号时补单。**单笔上限检查**：`order_value / account_equity <= MAX_SINGLE_ORDER_PCT`，超限则裁剪。**日内亏损熔断**：当日已实现 + 未实现亏损 > `MAX_DAILY_LOSS_PCT × equity` 时暂停开新仓。 |
| `p4-executor` | `src/gex_crowding/execution/executor.py` — `TradeExecutor` 执行器 | **限价单 vs 市价单策略**：市价单用于紧急止损/信号反转；限价单用于常规调仓（`limit_price = mid_price ± LIMIT_PRICE_OFFSET`）。**滑点控制**：下单前获取 `MarketSnapshot`（bid/ask/last），计算 `expected_slippage = |limit_price - last| / last`，超过 `MAX_SLIPPAGE_BPS` 则跳过或降级。**重试策略**：网络超时/券商拒绝 → 等待 `ORDER_RETRY_DELAY` 秒后重试，最多 `ORDER_RETRY_MAX` 次。**执行日志**：每笔订单的完整生命周期（创建→提交→部分成交→完成/取消）写入 `TradeAuditLog`。 |

---

## 4.4 模拟盘 → 实盘的渐进切换机制

| ID | 任务 | 关键设计 |
|---|---|---|
| `p4-mode-switch` | `src/gex_crowding/execution/mode_manager.py` — `TradingModeManager` | **三种运行模式**：① `signal_only`：仅生成信号报告，不下单（用于初期验证）；② `paper`：信号 + 模拟下单（PaperBroker），记录虚拟绩效；③ `live`：信号 + 真实下单（Alpaca/IBKR）。**渐进切换**：`signal_only` 运行 ≥ 2 周确认信号准确 → 切换 `paper` 运行 ≥ 4 周确认绩效 → 人工确认后设置 `PAPER_TO_LIVE_SWITCH = True` 启用 `live`。**安全检查**：`live` 模式启动前强制校验：① 经纪商连接正常 ② 账户权益 > 最低要求 ③ 当日非熔断冷却期 ④ 已有 ≥ 4 周 paper 记录。**双重确认**：`live` 模式首次启动需 CLI 输入确认码（防止误操作）。 |
| `p4-shadow` | `src/gex_crowding/execution/shadow_trader.py` — `ShadowTrader` 影子交易器 | **并行记录**：`live` 模式下同时用 `PaperBroker` 记录"如果还在模拟盘会怎样"，输出 shadow_pnl vs live_pnl 对比。**用途**：验证真实滑点 vs 模拟滑点的差异，评估执行质量。 |

---

## 4.5 实盘信号生成管道（端到端自动化）

| ID | 任务 | 关键设计 |
|---|---|---|
| `p4-live-signal` | `src/gex_crowding/execution/live_pipeline.py` — `LiveSignalPipeline` | **端到端流程**（每日 17:00 ET 触发）：① 拉取当日 GEX 数据（`GexCalculator.compute()`）→ ② 拉取 PCR（`PcrFetcher`）→ ③ 更新拥挤度分数（`CrowdingScoreCalculator`）→ ④ Gamma Flip 判定（`GammaFlipAnalyzer`）→ ⑤ 信号矩阵生成（`SignalMatrix.generate()`）→ ⑥ 风控仓位计算（`VolTargetSizer` + `KellySizer`）→ ⑦ 账户熔断检查（`DrawdownController`）→ ⑧ 生成 `OrderRequest` → ⑨ `OrderManager.submit()` → ⑩ 通知推送。**与回测管道的一致性**：信号生成逻辑复用 `signals/gamma_flip.py` + `signals/signal_matrix.py`，风控逻辑复用 `risk/position_sizing.py` + `risk/drawdown_control.py`，确保实盘 = 回测。**PIT 保证**：所有输入使用 `RiskInputSnapshot.validate_pit()` 校验，禁止使用当日盘中数据做当日决策（盘后信号 → 次日开盘执行）。 |
| `p4-scheduler-v2` | `src/gex_crowding/scheduler/tasks.py` 扩展 | **新增定时任务**：① `run_live_signal_pipeline`：每交易日 17:00 ET（盘后生成信号）；② `run_order_monitor`：每交易日 09:35 ET（开盘后 5 分钟检查待执行订单）；③ `run_daily_report`：每交易日 16:30 ET（收盘后生成日报并推送）；④ `run_health_check`：每 30 分钟（系统健康检查）。**与阶段一定时任务的关系**：`run_daily_pipeline`（数据拉取）在 `run_live_signal_pipeline` 之前执行，确保数据最新。 |

---

## 4.6 实时监控与告警系统

| ID | 任务 | 关键设计 |
|---|---|---|
| `p4-notifier` | `src/gex_crowding/monitoring/notifier.py` — `NotificationManager` | **多渠道通知**：① Telegram Bot（`TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID`）；② Email（SMTP）；③ 本地日志（loguru）。**统一接口**：`send_alert(level, title, message)`，`level` = info/warning/error/critical。**消息模板**：信号触发、订单成交、异常告警、每日报告各有独立模板。**限流**：同一类型告警 5 分钟内不重复发送。 |
| `p4-monitor` | `src/gex_crowding/monitoring/dashboard.py` — `SystemMonitor` | **监控指标**：① 持仓状态（当前持仓、未实现 PnL、持仓天数）；② 订单状态（pending/filled/partial）；③ 系统延迟（数据拉取耗时、信号生成耗时、订单提交耗时）；④ 账户状态（权益、回撤、熔断状态、冷却天数）；⑤ 信号状态（当前 regime、crowding score、信号方向）。**告警触发条件**：① 订单超时未成交（> `ORDER_TIMEOUT_SECONDS`）→ warning；② 滑点超过 `MAX_SLIPPAGE_BPS` → warning；③ 经纪商连接断开 → critical；④ 日亏损 > `MAX_DAILY_LOSS_PCT` → critical + 自动暂停开仓；⑤ 数据拉取失败 → error。 |
| `p4-health` | `src/gex_crowding/monitoring/health_check.py` — `HealthChecker` | **健康检查项**：① 经纪商 API 可达性（ping `get_account_info()`）；② 数据源可达性（GEX / PCR / NAAIM / AAII）；③ SQLite 数据库完整性；④ 磁盘空间（> 1GB）；⑤ 内存使用（< 80%）；⑥ 定时任务执行状态（最近一次是否成功）。**检查频率**：每 30 分钟自动运行，异常时立即推送 critical 告警。 |

---

## 4.7 日志与审计追踪

| ID | 任务 | 关键设计 |
|---|---|---|
| `p4-audit` | `src/gex_crowding/execution/audit.py` — `TradeAuditLogger` | **每笔交易完整生命周期**：① 信号生成时间 + 参数（regime、crowding、target_weight）；② 订单创建时间 + OrderRequest 详情；③ 提交到券商时间 + 券商返回 order_id；④ 成交回报（时间、价格、数量、手续费）；⑤ 部分成交/取消事件；⑥ 最终 PnL 计算。**存储**：SQLite `trade_audit` 表 + 每日 JSON 文件导出（`data/logs/YYYY-MM-DD.json`）。**不可篡改**：日志写入后只追加不修改（append-only）。 |
| `p4-perf-log` | `src/gex_crowding/monitoring/performance_logger.py` — `PerformanceLogger` | **每日绩效快照**：权益曲线、当日收益率、累计收益率、最大回撤、持仓明细。**与回测对比**：将实盘绩效与阶段二回测的同期绩效对比，输出 `live_vs_backtest` 偏差报告。**周度/月度汇总**：自动生成绩效摘要并推送通知。 |

---

## 4.8 灾难恢复与异常处理

| ID | 任务 | 关键设计 |
|---|---|---|
| `p4-resilience` | `src/gex_crowding/execution/resilience.py` — `ResilienceManager` | **网络断连**：① 经纪商 API 超时 → 指数退避重试（1s/2s/4s/8s...max 60s）；② 连续 3 次失败 → 推送 critical 告警 + 暂停新开仓（已有持仓的止损单仍尝试提交）；③ 恢复后自动恢复交易。**API 限流**：① 检测 HTTP 429 → 读取 `Retry-After` header 等待；② 本地维护请求计数器，主动降速。**部分成交**：① 超时后取消未成交部分 → 记录实际成交量 → 下次信号时按差量补单；② 部分成交不触发重复下单。**券商故障**：① 连续 5 次 API 调用失败 → 降级到 `PaperBroker` 记录影子交易 → 推送 critical 告警；② 券商恢复后人工确认再切回 live。**进程崩溃恢复**：① 订单状态持久化到 SQLite（`pending_orders` 表）；② 重启时自动检查未完成订单并恢复处理。 |
| `p4-kill-switch` | `src/gex_crowding/execution/kill_switch.py` — `KillSwitch` | **紧急停止机制**：① CLI 命令 `python -m gex_crowding.kill_switch` → 立即取消所有 pending 订单 + 平掉所有持仓（市价单）；② 远程触发：Telegram 发送 `/kill` 命令 → Bot 调用 `KillSwitch.execute()`；③ 自动触发：日亏损 > `MAX_DAILY_LOSS_PCT × 2`（双倍阈值）→ 自动执行 kill switch。**执行后**：① 推送 critical 告警；② 记录事件到审计日志；③ 进入"冻结"状态，需人工 CLI 确认才能恢复。 |

---

## 4.9 每日报告生成

| ID | 任务 | 关键设计 |
|---|---|---|
| `p4-report` | `src/gex_crowding/monitoring/daily_report.py` — `DailyReportGenerator` | **报告内容**：① 今日信号摘要（regime_state、crowding_score、signal_direction）；② 关键价位（Zero Gamma Flip、Call Wall、Put Wall）；③ 持仓明细（symbol、direction、entry_price、current_price、unrealized_pnl、hold_days）；④ 今日交易记录（如有）；⑤ 账户状态（equity、drawdown、circuit_breaker_status）；⑥ 风控指标（position_weight、heat、effective_sl）；⑦ 与回测对比偏差。**输出格式**：① 终端 Markdown 打印；② HTML 文件（`data/reports/YYYY-MM-DD.html`）；③ Telegram 消息（精简版）。**推送时间**：每交易日 16:30 ET（收盘后）。 |

---

## 4.10 CLI 入口与运维脚本

| ID | 任务 | 关键设计 |
|---|---|---|
| `p4-cli` | `scripts/run_live.py` — 实盘 CLI 入口 | **子命令**：① `python scripts/run_live.py status`：显示当前系统状态（模式、持仓、信号、账户）；② `python scripts/run_live.py signal`：手动触发一次信号生成（不执行下单）；③ `python scripts/run_live.py trade`：手动触发信号 + 下单（需确认）；④ `python scripts/run_live.py report`：生成并显示今日报告；⑤ `python scripts/run_live.py paper`：启动 paper 模式（信号 + 模拟下单）；⑥ `python scripts/run_live.py live`：启动 live 模式（需双重确认）；⑦ `python scripts/run_live.py kill`：紧急停止（取消订单 + 平仓）。**安全设计**：`live` 和 `kill` 子命令需要输入确认码或 `--yes` 标志。 |

---

## 4.11 集成测试与里程碑验证（三层测试）

| ID | 任务 | 关键设计 |
|---|---|---|
| `p4-test` | `scripts/test_phase4.py` — 三层测试体系 | **单元测试**：① `AlpacaBroker` 模拟请求/响应解析（mock HTTP）；② `OrderManager` 的 delta 计算逻辑（当前持仓 vs target_weight）；③ `TradeExecutor` 的限价单偏移计算 + 重试逻辑；④ `NotificationManager` 的 Telegram API 调用（mock）；⑤ `KillSwitch` 的紧急平仓流程。**集成测试**：⑥ `PaperBroker` 端到端：信号 → OrderRequest → 模拟成交 → 审计日志；⑦ `LiveSignalPipeline` 使用合成数据全流程；⑧ `TradingModeManager` 的 paper → live 切换安全检查。**异常测试**：⑨ 模拟经纪商超时 → 验证重试 + 降级；⑩ 模拟日亏损超限 → 验证自动暂停；⑪ Kill Switch → 验证全部订单取消 + 平仓。 |
| `p4-verify` | 里程碑验证：模拟盘 ≥ 4 周验收 | **验收条件**：① 模拟盘信号与回测信号一致性 ≥ 95%（相同输入产生相同输出）；② 模拟盘绩效 Sharpe 与回测同期 Sharpe 偏差 ≤ 30%；③ 订单执行成功率 ≥ 98%（含重试后）；④ 平均滑点 ≤ `MAX_SLIPPAGE_BPS`（20bps）；⑤ 健康检查通过率 100%（无 critical 告警持续 > 1 小时）；⑥ Kill Switch 测试通过（< 30 秒完成全部平仓）。 |

---

## 文件结构预览

```
src/gex_crowding/
├── execution/                       ← 新增子包（执行层）
│   ├── __init__.py                  ← 导出核心类
│   ├── broker.py                    ← p4-broker-base（抽象基类）
│   ├── alpaca_broker.py             ← p4-alpaca（Alpaca REST API）
│   ├── ibkr_broker.py               ← p4-ibkr（ib_insync 对接）
│   ├── paper_broker.py              ← p4-paper（本地模拟券商）
│   ├── broker_factory.py            ← p4-broker-factory（工厂函数）
│   ├── order_types.py               ← p4-order-types（订单数据结构）
│   ├── oms.py                       ← p4-oms（订单管理器）
│   ├── executor.py                  ← p4-executor（执行器 + 滑点控制）
│   ├── mode_manager.py              ← p4-mode-switch（模式切换）
│   ├── shadow_trader.py             ← p4-shadow（影子交易）
│   ├── live_pipeline.py             ← p4-live-signal（端到端管道）
│   ├── audit.py                     ← p4-audit（审计日志）
│   ├── resilience.py                ← p4-resilience（灾难恢复）
│   └── kill_switch.py               ← p4-kill-switch（紧急停止）
├── monitoring/                      ← 新增子包（监控层）
│   ├── __init__.py                  ← 导出核心类
│   ├── notifier.py                  ← p4-notifier（通知管理）
│   ├── dashboard.py                 ← p4-monitor（系统监控）
│   ├── health_check.py              ← p4-health（健康检查）
│   ├── performance_logger.py        ← p4-perf-log（绩效日志）
│   └── daily_report.py              ← p4-report（每日报告）
├── config.py                        ← p4-config（追加阶段四参数组）
├── scheduler/
│   └── tasks.py                     ← p4-scheduler-v2（扩展实盘定时任务）
└── ...
scripts/
├── run_live.py                      ← p4-cli（实盘运维入口）
└── test_phase4.py                   ← p4-test + p4-verify
data/
├── logs/                            ← 审计日志（JSON）
└── reports/                         ← 每日报告（HTML）
```

---

## 与前三个阶段的集成关系

```
阶段一（数据管道）
  data/gex_calculator.py ──→ live_pipeline.py 步骤 ①
  data/pcr.py            ──→ live_pipeline.py 步骤 ②
  data/crowding_score.py ──→ live_pipeline.py 步骤 ③
  scheduler/tasks.py     ──→ 扩展新增实盘定时任务

阶段二（信号融合）
  signals/gamma_flip.py  ──→ live_pipeline.py 步骤 ④
  signals/signal_matrix.py ──→ live_pipeline.py 步骤 ⑤

阶段三（风险管理）
  risk/position_sizing.py  ──→ live_pipeline.py 步骤 ⑥
  risk/drawdown_control.py ──→ live_pipeline.py 步骤 ⑦
  risk/enhanced_engine.py  ──→ target_weight → oms.py 下单数量映射

阶段四（执行层）
  live_pipeline.py 步骤 ⑧⑨ ──→ execution/oms.py + executor.py
  executor.py ──→ broker.py（Alpaca/IBKR/Paper）
  oms.py ──→ audit.py（审计日志）
  monitor.py ──→ notifier.py（告警推送）
```

---

## 关键映射关系：target_weight → 下单数量

```
RiskManagedBacktestEngine 输出：
  position_weights 序列（每日 target_weight ∈ [0, 1]）

OrderManager 转换逻辑：
  target_shares = floor(target_weight × account_equity / current_price)
  current_shares = current_position.quantity（当前持仓股数）
  delta_shares = target_shares - current_shares

  if delta_shares > 0:
      → BUY order（quantity = delta_shares）
  elif delta_shares < 0:
      → SELL order（quantity = |delta_shares|）
  else:
      → 不调仓

安全检查：
  |delta_shares × current_price| / account_equity ≤ MAX_SINGLE_ORDER_PCT
```

---

## 止损执行优先级（实盘版本）

```
实盘止损映射（与阶段三两层架构一致）：

账户层（先检查）：
  DrawdownController → 日亏损 > 3% → 暂停开仓
  DrawdownController → 日亏损 > 6% → Kill Switch

持仓层（后检查）：
  ① 负 Gamma 硬止损 → 提交市价止损单（broker stop order）
  ② ATR 止损 → 提交限价止损单
  ③ 固定百分比止损 → 同上
  ④ 信号反转 → 市价平仓 + 反方向开仓
  ⑤ 最大持有期 → 限价平仓

注：实盘中止损单由 OMS 在开仓时同步提交到券商（bracket order），
而非等到触发时再提交，以减少延迟。
```

---

## .env.example 已预留的集成点

| 环境变量 | 用途 | 使用模块 |
|---|---|---|
| `ALPACA_API_KEY` | Alpaca 认证 | `alpaca_broker.py` |
| `ALPACA_SECRET_KEY` | Alpaca 认证 | `alpaca_broker.py` |
| `IBKR_ACCOUNT` | IBKR 账户标识 | `ibkr_broker.py` |
| `IBKR_CLIENT_ID` | IBKR 连接标识 | `ibkr_broker.py` |
| `TELEGRAM_BOT_TOKEN` | Telegram Bot 认证 | `notifier.py` |
| `TELEGRAM_CHAT_ID` | 通知接收者 | `notifier.py` |
| `SMTP_HOST` | 邮件通知 | `notifier.py` |
| `SMTP_USER` | 邮件认证 | `notifier.py` |
| `SMTP_PASS` | 邮件认证 | `notifier.py` |
