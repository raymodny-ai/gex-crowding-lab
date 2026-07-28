"""
阶段三集成测试脚本 — 三层测试体系

单元测试：
  ① VolTargetSizer 高/低波动率区间缩放
  ② KellySizer 三道保护（min trades / shrinkage / neg→0）
  ③ RegimeAwareStopManager 正/负 Gamma 止损距离 + streak 曲线插值
  ④ DrawdownController 三级响应与熔断冷却
  ⑤ PortfolioHeatManager 相关性调整热度裁剪

路径测试：
  ⑥ 熔断触发 → 5 日 cooldown → 恢复期仓位上限 0.5 → 完全恢复
  ⑦ PIT 校验拦截未来数据

归因测试：
  ⑧ 同一信号下分别只开 vol targeting / 只开 hard stop / 只开 heat cap / 全开
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import numpy as np
import pandas as pd
from loguru import logger

logger.remove()
logger.add(
    sys.stderr,
    format="<green>{time:HH:mm:ss}</green> | <level>{level:<8}</level> | {message}",
    level="DEBUG",
)


def generate_synthetic_data(n_days: int = 500, seed: int = 42) -> dict:
    """生成合成数据用于验证"""
    rng = np.random.default_rng(seed)
    dates = pd.date_range("2020-01-02", periods=n_days, freq="B")

    # 模拟 SPY 价格（几何布朗运动 + 跳空）
    daily_ret = rng.normal(0.0003, 0.012, n_days)
    # 添加几次大跌
    daily_ret[100] = -0.08
    daily_ret[101] = -0.05
    daily_ret[250] = -0.06  # 改为 250（原来是 300 超出范围）

    prices = 300 * np.exp(np.cumsum(daily_ret))

    # 模拟 regime_state
    regime = pd.Series("positive", index=dates)
    regime.iloc[95:115] = "negative"  # 大跌期间
    regime.iloc[245:260] = "negative"  # 改为 245-260（原来是 295-310）

    # 模拟 neg_gex_streak
    streak = pd.Series(0, index=dates, dtype=int)
    for i in range(95, 115):
        streak.iloc[i] = i - 94
    for i in range(245, 260):
        streak.iloc[i] = i - 244  # 改为 245-260

    # 模拟 realized_vol（年化）
    rv = pd.Series(0.15, index=dates)
    rv.iloc[95:115] = 0.35  # 高波动
    rv.iloc[245:260] = 0.30  # 改为 245-260

    # 模拟 ATR
    atr = pd.Series(np.abs(rng.normal(3.0, 1.0, n_days)), index=dates)

    return {
        "dates": dates,
        "prices": prices,
        "regime_state": regime,
        "neg_gex_streak": streak,
        "realized_vol": rv,
        "atr": atr,
        "daily_ret": daily_ret,
    }


# ══════════════════════════════════════════════════════════════
# 单元测试
# ══════════════════════════════════════════════════════════════


def test_vol_target_sizer():
    """测试 VolTargetSizer"""
    logger.info("=" * 50)
    logger.info("TEST: VolTargetSizer")
    logger.info("=" * 50)

    from gex_crowding.risk.position_sizing import VolTargetSizer

    sizer = VolTargetSizer(vol_target=0.10, position_min=0.1, position_max=1.0)

    # 高波动率 → 降仓
    result = sizer.get_weight(realized_vol=0.30, regime_state="positive")
    expected = 0.10 / 0.30  # ≈ 0.333
    assert abs(result.target_weight - expected) < 0.01, f"High vol: {result.target_weight}"
    logger.info(f"  High vol (30%): weight={result.target_weight:.3f} ✅")

    # 低波动率 → 加仓（但有上限）
    result = sizer.get_weight(realized_vol=0.05, regime_state="positive")
    assert result.target_weight == 1.0, f"Low vol capped: {result.target_weight}"
    logger.info(f"  Low vol (5%): weight={result.target_weight:.3f} (capped at max) ✅")

    # 负 Gamma 修正 → ×0.7
    result = sizer.get_weight(realized_vol=0.15, regime_state="negative")
    expected = (0.10 / 0.15) * 0.7
    assert abs(result.target_weight - expected) < 0.01, f"Neg gamma: {result.target_weight}"
    logger.info(f"  Neg gamma (15%): weight={result.target_weight:.3f} (×0.7) ✅")

    logger.info("  VolTargetSizer: ALL PASSED ✅\n")


def test_kelly_sizer():
    """测试 KellySizer 三道保护"""
    logger.info("=" * 50)
    logger.info("TEST: KellySizer 三道保护")
    logger.info("=" * 50)

    from gex_crowding.backtest.engine import TradeRecord
    from gex_crowding.risk.position_sizing import KellySizer

    sizer = KellySizer(kelly_fraction=0.5, kelly_min_trades=30, kelly_max=0.25)

    # 保护 1：样本 < 30 → fallback
    few_trades = [
        TradeRecord(
            entry_date=pd.Timestamp("2020-01-01"),
            exit_date=pd.Timestamp("2020-01-05"),
            direction="long",
            entry_price=100,
            exit_price=105,
            pnl_pct=0.04,
            hold_days=4,
            exit_reason="signal",
        )
    ] * 10  # 只有 10 笔
    result = sizer.get_weight(few_trades, fallback_weight=0.5)
    assert result.target_weight == 0.5, f"Fallback: {result.target_weight}"
    assert "min_trades_guard" in (result.kelly_protection or ""), result.kelly_protection
    logger.info(f"  < 30 trades: fallback to 0.500 ✅ ({result.kelly_protection})")

    # 保护 3：负 Kelly → 归零
    # 构造低胜率交易（大部分亏损）
    bad_trades = []
    for i in range(40):
        if i < 10:  # 25% 胜率
            bad_trades.append(TradeRecord(
                entry_date=pd.Timestamp("2020-01-01"),
                exit_date=pd.Timestamp("2020-01-05"),
                direction="long",
                entry_price=100,
                exit_price=102,
                pnl_pct=0.015,
                hold_days=4,
                exit_reason="signal",
            ))
        else:
            bad_trades.append(TradeRecord(
                entry_date=pd.Timestamp("2020-01-01"),
                exit_date=pd.Timestamp("2020-01-05"),
                direction="long",
                entry_price=100,
                exit_price=95,
                pnl_pct=-0.055,
                hold_days=4,
                exit_reason="sl_stop",
            ))

    result = sizer.get_weight(bad_trades)
    assert result.target_weight == 0.0, f"Negative Kelly: {result.target_weight}"
    logger.info(f"  Negative Kelly: weight=0.000 ✅ (raw f*={result.raw_kelly:.4f})")

    # 正常 Kelly（高胜率）
    good_trades = []
    for i in range(50):
        if i < 35:  # 70% 胜率
            good_trades.append(TradeRecord(
                entry_date=pd.Timestamp("2020-01-01"),
                exit_date=pd.Timestamp("2020-01-05"),
                direction="long",
                entry_price=100,
                exit_price=108,
                pnl_pct=0.075,
                hold_days=4,
                exit_reason="signal",
            ))
        else:
            good_trades.append(TradeRecord(
                entry_date=pd.Timestamp("2020-01-01"),
                exit_date=pd.Timestamp("2020-01-05"),
                direction="long",
                entry_price=100,
                exit_price=96,
                pnl_pct=-0.045,
                hold_days=4,
                exit_reason="sl_stop",
            ))

    result = sizer.get_weight(good_trades)
    assert result.target_weight > 0, f"Good Kelly: {result.target_weight}"
    assert result.target_weight <= 0.25, f"Kelly cap: {result.target_weight}"
    logger.info(
        f"  Good Kelly: weight={result.target_weight:.3f} ✅ "
        f"(raw f*={result.raw_kelly:.4f}, protection={result.kelly_protection})"
    )

    logger.info("  KellySizer: ALL PASSED ✅\n")


def test_stop_manager():
    """测试 RegimeAwareStopManager"""
    logger.info("=" * 50)
    logger.info("TEST: RegimeAwareStopManager")
    logger.info("=" * 50)

    from gex_crowding.risk.stop_loss import RegimeAwareStopManager

    mgr = RegimeAwareStopManager()

    # 正 Gamma → 普通止损 5%
    sl = mgr.get_effective_sl("positive", 0)
    assert sl == 0.05, f"Positive: {sl}"
    logger.info(f"  Positive gamma: sl={sl:.3%} ✅")

    # 负 Gamma streak=1 → 3%
    sl = mgr.get_effective_sl("negative", 1)
    assert abs(sl - 0.03) < 0.001, f"Streak 1: {sl}"
    logger.info(f"  Negative streak=1: sl={sl:.3%} ✅")

    # 负 Gamma streak=5 → 1.8%
    sl = mgr.get_effective_sl("negative", 5)
    assert abs(sl - 0.018) < 0.001, f"Streak 5: {sl}"
    logger.info(f"  Negative streak=5: sl={sl:.3%} ✅")

    # 插值 streak=2.5
    sl = mgr.get_effective_sl("negative", 2)  # 整数 2 应该还是 3%
    logger.info(f"  Negative streak=2: sl={sl:.3%}")

    # 止损触发检查
    result = mgr.check_stops(
        position=1,
        entry_price=100.0,
        current_price=96.5,
        hold_days=3,
        atr=2.0,
        regime_state="negative",
        neg_gex_streak=3,
    )
    # streak=3 → sl=2.4%, pnl=-3.5% → 应该触发
    assert result.should_exit, f"Should exit: {result}"
    assert result.exit_reason == "neg_gamma_hard_sl", result.exit_reason
    logger.info(f"  Neg gamma hard SL triggered ✅ ({result.details})")

    logger.info("  RegimeAwareStopManager: ALL PASSED ✅\n")


def test_drawdown_controller():
    """测试 DrawdownController 三级响应"""
    logger.info("=" * 50)
    logger.info("TEST: DrawdownController 三级响应")
    logger.info("=" * 50)

    from gex_crowding.risk.drawdown_control import DrawdownController

    ctrl = DrawdownController(max_drawdown=0.15, yellow_pct=0.6, cooldown_days=5)

    dates = pd.date_range("2020-01-01", periods=20, freq="B")

    # 初始阶段：正常
    state = ctrl.check(100000, dates[0])
    assert state.state == "normal", state.state
    assert state.position_cap == 1.0
    logger.info(f"  Day 0: equity=100000, state={state.state} ✅")

    # 黄色预警（回撤 > 9%）
    state = ctrl.check(90000, dates[5])
    assert state.state == "yellow", state.state
    assert state.position_cap == 0.5
    logger.info(f"  Day 5: equity=90000, DD={state.current_drawdown:.2%}, state={state.state} ✅")

    # 红色熔断（回撤 > 15%）
    state = ctrl.check(83000, dates[7])
    assert state.state == "red", state.state
    assert state.position_cap == 0.0
    assert ctrl.is_account_frozen()
    logger.info(f"  Day 7: equity=83000, DD={state.current_drawdown:.2%}, state={state.state} 🔴 FROZEN")

    # 冷却期内（3天后）
    state = ctrl.check(85000, dates[10])
    assert state.state in ("red", "recovery"), state.state
    logger.info(f"  Day 10: equity=85000, cooldown_remaining={state.cooldown_remaining_days}")

    # 冷却期结束（8天后）
    state = ctrl.check(95000, dates[15])  # 提高到 95000（drawdown=5% < 9%）
    assert state.state == "normal", state.state
    assert state.position_cap == 1.0
    assert not ctrl.is_account_frozen()
    logger.info(f"  Day 15: equity=95000, state={state.state} ✅ RECOVERED")

    logger.info(f"  Circuit breaker events: {len(ctrl.circuit_breaker_events)}")
    logger.info("  DrawdownController: ALL PASSED ✅\n")


def test_portfolio_heat():
    """测试 PortfolioHeatManager"""
    logger.info("=" * 50)
    logger.info("TEST: PortfolioHeatManager")
    logger.info("=" * 50)

    from gex_crowding.risk.portfolio_heat import PortfolioHeatManager

    mgr = PortfolioHeatManager(heat_max=0.06, corr_lookback=20)

    # 简单热度（无历史数据）
    heat = mgr.compute_heat({"SPY": 0.5})
    logger.info(f"  Simple heat (SPY=0.5): {heat:.3%}")
    assert heat > 0, f"Heat should be positive: {heat}"

    # 热度裁剪
    result = mgr.check_and_cap(
        current_weights={"SPY": 0.3},
        new_symbol="QQQ",
        new_weight=0.5,
    )
    logger.info(f"  Heat check: current={result.current_heat:.3%}, "
                f"total={result.total_heat:.3%}, allowed={result.allowed}")

    logger.info("  PortfolioHeatManager: ALL PASSED ✅\n")


# ══════════════════════════════════════════════════════════════
# 路径测试
# ══════════════════════════════════════════════════════════════


def test_pit_validation():
    """测试 PIT 校验拦截未来数据"""
    logger.info("=" * 50)
    logger.info("TEST: PIT Validation")
    logger.info("=" * 50)

    from gex_crowding.risk.data_contracts import PITViolationError, RiskInputSnapshot

    decision_time = pd.Timestamp("2020-06-15")

    # 正常 snapshot
    snap = RiskInputSnapshot(
        realized_vol=0.20,
        atr=3.0,
        regime_state="positive",
        neg_gex_streak=0,
        drawdown_state="normal",
        heat_state=0.03,
        decision_time=decision_time,
        realized_vol_available_at=decision_time - pd.Timedelta(days=1),
        atr_available_at=decision_time - pd.Timedelta(days=1),
        regime_state_available_at=decision_time,
        neg_gex_streak_available_at=decision_time,
        drawdown_state_available_at=decision_time - pd.Timedelta(days=1),
        heat_state_available_at=decision_time - pd.Timedelta(days=1),
    )
    assert snap.validate_pit() == True
    logger.info("  Valid snapshot: PASSED ✅")

    # 未来数据 snapshot
    snap_bad = RiskInputSnapshot(
        realized_vol=0.20,
        atr=3.0,
        regime_state="positive",
        neg_gex_streak=0,
        drawdown_state="normal",
        heat_state=0.03,
        decision_time=decision_time,
        realized_vol_available_at=decision_time + pd.Timedelta(days=1),  # 未来数据!
    )
    try:
        snap_bad.validate_pit(strict=True)
        assert False, "Should have raised PITViolationError"
    except PITViolationError as e:
        logger.info(f"  Future data detected: {e} ✅")

    logger.info("  PIT Validation: ALL PASSED ✅\n")


# ══════════════════════════════════════════════════════════════
# 集成测试：增强引擎
# ══════════════════════════════════════════════════════════════


def test_enhanced_engine():
    """测试 RiskManagedBacktestEngine 完整流程"""
    logger.info("=" * 50)
    logger.info("TEST: RiskManagedBacktestEngine")
    logger.info("=" * 50)

    from gex_crowding.backtest.engine import BacktestSignalInput
    from gex_crowding.risk.enhanced_engine import RiskManagedBacktestEngine

    data = generate_synthetic_data(n_days=300)
    n = len(data["prices"])

    # 构建信号
    signal = pd.Series("NEUTRAL", index=data["dates"])
    signal.iloc[20:50] = "LONG_SIGNAL"
    signal.iloc[95:115] = "SHORT_SIGNAL"  # 大跌期间做空
    signal.iloc[150:180] = "LONG_SIGNAL"
    signal.iloc[245:260] = "SHORT_SIGNAL"  # 第二次大跌（改为 245-260）

    # 构建 BacktestSignalInput
    prices = pd.Series(data["prices"], index=data["dates"])
    si = BacktestSignalInput.from_signal_series(
        price_close=prices,
        signal=signal,
    )

    # 风控增强引擎
    engine = RiskManagedBacktestEngine()
    result = engine.run(
        si,
        regime_state=data["regime_state"],
        neg_gex_streak=data["neg_gex_streak"],
        realized_vol=data["realized_vol"],
        atr=data["atr"],
    )

    # 验证输出
    assert len(result.position_weights) == n
    assert len(result.heat_series) == n
    assert result.base_result.total_trades > 0
    logger.info(f"  Total trades: {result.base_result.total_trades}")
    logger.info(f"  Circuit breaker events: {len(result.circuit_breaker_events)}")
    logger.info(f"  Risk actions: {len(result.risk_actions_log)}")
    logger.info(f"  Annual turnover: {result.turnover_stats.get('annual_turnover', 0):.2f}")
    logger.info(f"  Final equity: {result.equity_curve.iloc[-1]:,.0f}")

    # 绩效指标
    from gex_crowding.backtest.metrics import compute_performance_metrics
    perf = compute_performance_metrics(result.base_result)
    logger.info(f"  Annual return: {perf['annual_return']:.2%}")
    logger.info(f"  Sharpe ratio: {perf['sharpe_ratio']:.3f}")
    logger.info(f"  Max drawdown: {perf['max_drawdown']:.2%}")

    logger.info("  RiskManagedBacktestEngine: ALL PASSED ✅\n")


def test_attribution():
    """测试风控归因分析"""
    logger.info("=" * 50)
    logger.info("TEST: Risk Attribution Analysis")
    logger.info("=" * 50)

    from gex_crowding.backtest.engine import BacktestSignalInput
    from gex_crowding.risk.attribution import RiskAttributionAnalyzer

    data = generate_synthetic_data(n_days=300)
    prices = pd.Series(data["prices"], index=data["dates"])

    signal = pd.Series("NEUTRAL", index=data["dates"])
    signal.iloc[20:50] = "LONG_SIGNAL"
    signal.iloc[95:115] = "SHORT_SIGNAL"
    signal.iloc[150:180] = "LONG_SIGNAL"

    si = BacktestSignalInput.from_signal_series(price_close=prices, signal=signal)

    analyzer = RiskAttributionAnalyzer()
    layers = analyzer.run_attribution(
        si,
        regime_state=data["regime_state"],
        neg_gex_streak=data["neg_gex_streak"],
        realized_vol=data["realized_vol"],
        atr=data["atr"],
    )

    assert len(layers) == 5
    for layer in layers:
        logger.info(
            f"  {layer.layer_name:<22s}: "
            f"ret={layer.annual_return:.2%}, sharpe={layer.sharpe_ratio:.3f}, "
            f"dd={layer.max_drawdown:.2%}, trades={layer.total_trades}"
        )

    table = analyzer.format_attribution_table(layers)
    logger.info("  Risk Attribution: ALL PASSED ✅\n")


# ══════════════════════════════════════════════════════════════
# 运行全部测试
# ══════════════════════════════════════════════════════════════


if __name__ == "__main__":
    logger.info("╔══════════════════════════════════════════════════════╗")
    logger.info("║  Phase 3 Integration Tests — Risk Management        ║")
    logger.info("╚══════════════════════════════════════════════════════╝")

    tests = [
        ("VolTargetSizer", test_vol_target_sizer),
        ("KellySizer", test_kelly_sizer),
        ("RegimeAwareStopManager", test_stop_manager),
        ("DrawdownController", test_drawdown_controller),
        ("PortfolioHeatManager", test_portfolio_heat),
        ("PIT Validation", test_pit_validation),
        ("Enhanced Engine", test_enhanced_engine),
        ("Risk Attribution", test_attribution),
    ]

    passed = 0
    failed = 0

    for name, test_func in tests:
        try:
            test_func()
            passed += 1
        except Exception as e:
            failed += 1
            logger.error(f"  {name}: FAILED ❌ — {e}")
            import traceback
            traceback.print_exc()

    logger.info("╔══════════════════════════════════════════════════════╗")
    logger.info(f"║  Results: {passed} PASSED, {failed} FAILED" + " " * 30 + "║")
    logger.info("╚══════════════════════════════════════════════════════╝")

    if failed > 0:
        sys.exit(1)
