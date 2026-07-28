"""全局配置模块 — 从环境变量与默认值加载"""

from __future__ import annotations

import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

# ── 路径 ──────────────────────────────────────────────────────
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DATA_DIR = Path(os.getenv("DATA_DIR", PROJECT_ROOT / "data"))
RAW_DIR = DATA_DIR / "raw"
PROCESSED_DIR = DATA_DIR / "processed"
DB_DIR = DATA_DIR / "db"
LABELS_DIR = DATA_DIR / "labels"
DB_PATH = DB_DIR / "gex_crowding.db"

for _d in (RAW_DIR, PROCESSED_DIR, DB_DIR, LABELS_DIR):
    _d.mkdir(parents=True, exist_ok=True)

# ── GEX 计算参数 ──────────────────────────────────────────────
DEFAULT_SYMBOLS: list[str] = ["SPY"]  # 默认标的
REGIME_SYMBOLS: list[str] = ["SPX", "SPY"]  # SPX 定义 regime，SPY 执行回测
GEX_FORMULA_SCALE = 0.01  # GEX = Gamma * OI * 100 * Spot^2 * 0.01
GAMMA_FLIP_CONSECUTIVE_DAYS = 2  # 连续 N 日 Net GEX < 0 才判定为 Flip（参数化）

# ── 拥挤度分位阈值 ────────────────────────────────────────────
CROWDING_HIGH_THRESHOLD = 80  # 看多拥挤
CROWDING_LOW_THRESHOLD = 20  # 看空拥挤

# ── 情绪数据频率 ──────────────────────────────────────────────
NAAIM_FREQ = "weekly"  # NAAIM 为周频
AAII_FREQ = "weekly"  # AAII 为周频
PCR_FREQ = "daily"  # PCR 可日频

# ── 付费 API（可选）───────────────────────────────────────────
QUANTDATA_API_KEY = os.getenv("QUANTDATA_API_KEY", "")
SPOTGAMMA_API_KEY = os.getenv("SPOTGAMMA_API_KEY", "")

# ── 调度器 ────────────────────────────────────────────────────
SCHEDULER_TIMEZONE = "US/Eastern"

# ══════════════════════════════════════════════════════════════
# 阶段二：信号融合与回测参数
# ══════════════════════════════════════════════════════════════

# ── GEX 代理标签模式 ──────────────────────────────────────────
# hard  = 仅使用人工标注事件区间
# proxy = 仅使用 VIX/RV/gap/volume 代理规则
# hybrid= 两者合并（推荐）
GEX_PROXY_MODE: str = "hybrid"

# ── 代理标签阈值 ──────────────────────────────────────────────
PROXY_VIX_JUMP_PCTL = 80       # VIX 日变化 > 80分位 视为跳变
PROXY_RV_EXPANSION_MULT = 1.5  # RV20 > 1.5× 滚动中位数
PROXY_GAP_DOWN_PCTL = 10       # 跳空收益 < 10分位 视为下跌缺口
PROXY_VOLUME_SURGE_PCTL = 80   # 成交量 > 80分位 视为量能冲击

# ── Gamma 状态阈值 ────────────────────────────────────────────
# Net GEX 绝对值小于此比例视为 neutral（占 spot 的百分比）
GAMMA_NEUTRAL_BAND_PCT = 0.02  # ±2% 内为 neutral

# ── 回测参数 ──────────────────────────────────────────────────
BACKTEST_START_DATE: str = "2015-01-01"  # 回测起始日
BACKTEST_END_DATE: str | None = None     # None = 至今
BACKTEST_INITIAL_CASH: float = 100_000.0
BACKTEST_FEES: float = 0.001       # 手续费 0.1%
BACKTEST_SLIPPAGE: float = 0.0005  # 滑点 0.05%

# 止损止盈
BACKTEST_SL_STOP: float = 0.05    # 固定止损 5%
BACKTEST_TP_STOP: float = 0.15    # 固定止盈 15%
BACKTEST_ATR_PERIOD: int = 14     # ATR 止损周期
BACKTEST_ATR_MULT: float = 2.0    # ATR 止损倍数
BACKTEST_MAX_HOLD_DAYS: int = 20  # 最大持有期

# ── OOS 分割 ──────────────────────────────────────────────────
OOS_SPLIT_RATIO: float = 0.30  # 后 30% 为样本外

# ── 置换检验 ──────────────────────────────────────────────────
PERMUTATION_N: int = 500  # 置换次数

# ── 信号模式 ──────────────────────────────────────────────────
# contrarian   = 情绪底+负Gamma→LONG（反转叙事）
# trend_safe   = 情绪底+负Gamma→WAIT，flip_cross_up后才转LONG（保守叙事）
SIGNAL_MODE: str = "both"  # both = 两种模式都回测，对比后选优

# ══════════════════════════════════════════════════════════════
# 阶段三：风险管理与仓位模型参数
# ══════════════════════════════════════════════════════════════

# ── Vol-Targeting 仓位模型 ────────────────────────────────────
VOL_TARGET_ANNUAL: float = 0.10   # 目标年化波动率 10%
VOL_LOOKBACK: int = 20            # RV 回溯窗口（交易日）
POSITION_MIN: float = 0.1         # 仓位下限
POSITION_MAX: float = 1.0         # 仓位上限

# ── Kelly 仓位优化 ────────────────────────────────────────────
KELLY_FRACTION: float = 0.5       # Half-Kelly 缩放系数
KELLY_LOOKBACK: int = 60          # 胜率/盈亏比回溯窗口（交易笔数）
KELLY_MAX: float = 0.25           # 单票最大杠杆上限 25%
KELLY_MIN_TRADES: int = 30        # 最小样本门槛（< 30 笔不用 Kelly）
KELLY_SHRINKAGE_LOOKBACK: int = 100  # 贝叶斯收缩完全生效的样本量
KELLY_FALLBACK: str = "vol_target"   # 样本不足时的降级策略

# ── 负 Gamma 硬止损 ──────────────────────────────────────────
NEG_GAMMA_HARD_SL: float = 0.03  # 3% 基础硬止损
# 参数曲线止损（替代固定倍数跳变，线性插值）
NEG_GAMMA_SL_STREAK_CURVE: dict = {
    1: 0.030,   # streak 1-2 → 3.0%
    3: 0.024,   # streak 3-4 → 2.4%
    5: 0.018,   # streak ≥ 5 → 1.8%
}

# ── 组合热度 ──────────────────────────────────────────────────
PORTFOLIO_HEAT_MAX: float = 0.06  # 组合热度上限 6%
HEAT_CORR_LOOKBACK: int = 60      # 相关性矩阵回溯窗口（交易日）

# ── 回撤熔断 ──────────────────────────────────────────────────
MAX_DRAWDOWN_CIRCUIT_BREAKER: float = 0.15  # 15% 触发红色熔断
CIRCUIT_BREAKER_COOLDOWN_DAYS: int = 5      # 熔断后冷却天数
CIRCUIT_BREAKER_YELLOW_PCT: float = 0.6     # 黄色预警 = max_dd × 0.6 = 9%

# ── 换手统计 ──────────────────────────────────────────────────
TURNOVER_REPORT_ENABLED: bool = True

# ══════════════════════════════════════════════════════════════
# 阶段四：运行化部署与监控参数
# ══════════════════════════════════════════════════════════════

# ── 运行模式 ──────────────────────────────────────────────────
# signal_only = 只生成信号 + 风控权重 + 日报，不产生模拟成交
# paper_sim   = 按 target_weight 与调仓规则生成本地模拟持仓 / 成交 / 权益曲线
TRADING_MODE: str = "signal_only"

# ── 调度参数 ──────────────────────────────────────────────────
LIVE_SIGNAL_TIME: str = "17:00"          # 盘后信号生成时间 (ET)
DAILY_REPORT_TIME: str = "17:10"         # 日报生成时间 (ET)
HEALTH_CHECK_INTERVAL_MIN: int = 30      # 健康检查间隔（分钟）

# ── PaperSim 账户参数 ─────────────────────────────────────────
PAPER_INITIAL_EQUITY: float = 100_000.0  # 模拟初始权益
PAPER_FEE_BPS: float = 10.0              # 模拟手续费 (bps)
PAPER_SLIPPAGE_BPS: float = 5.0          # 模拟滑点 (bps)
PAPER_REBALANCE_AT: str = "next_open"    # 调仓时机：next_open / next_bar

# ── 风险闸门 ──────────────────────────────────────────────────
MAX_DAILY_LOSS_PCT: float = 0.03         # 日内模拟亏损熔断 3%
MAX_STALE_DATA_HOURS: int = 48           # 数据陈旧阈值（小时）
SIGNAL_FREEZE_AFTER_FAILURE: bool = True  # 信号失败后自动冻结

# ── 通知渠道 ──────────────────────────────────────────────────
TELEGRAM_BOT_TOKEN: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID: str = os.getenv("TELEGRAM_CHAT_ID", "")
SMTP_HOST: str = os.getenv("SMTP_HOST", "")
SMTP_USER: str = os.getenv("SMTP_USER", "")
SMTP_PASS: str = os.getenv("SMTP_PASS", "")
ALERT_ON_SIGNAL: bool = True             # 信号生成时推送
ALERT_ON_PIT_FAILURE: bool = True        # PIT 校验失败时推送
ALERT_ON_FREEZE: bool = True             # 冻结事件时推送
ALERT_ON_RECOVERY: bool = True           # 恢复事件时推送
ALERT_COOLDOWN_MIN: int = 5              # 同类告警限流冷却（分钟）

# ── 审计与日志 ────────────────────────────────────────────────
AUDIT_LOG_ENABLED: bool = True
EVENT_LOG_APPEND_ONLY: bool = True

# ── 运行时目录 ────────────────────────────────────────────────
RUN_ARTIFACT_DIR: Path = DATA_DIR / "runtime"
RUN_ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
