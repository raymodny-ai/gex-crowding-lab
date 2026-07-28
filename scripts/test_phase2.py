"""
阶段二核心模块验证脚本

使用合成数据验证：
  1. GammaFlipAnalyzer 三层判定
  2. SignalMatrix 双模式信号生成
  3. ProxyLabelGenerator 代理标签
  4. BacktestEngine 标准化回测
  5. 6 组回测执行器
  6. 统计检验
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

    # 模拟 SPY 价格（几何布朗运动 + 几次大跌）
    daily_ret = rng.normal(0.0003, 0.012, n_days)
    # 注入几次大跌事件
    crash_indices = [50, 51, 52, 150, 151, 300, 301]
    for ci in crash_indices:
        if ci < n_days:
            daily_ret[ci] = rng.normal(-0.04, 0.02)

    close = 300 * np.cumprod(1 + daily_ret)
    high = close * (1 + rng.uniform(0, 0.015, n_days))
    low = close * (1 - rng.uniform(0, 0.015, n_days))
    open_price = close * (1 + rng.normal(0, 0.003, n_days))
    volume = rng.integers(50_000_000, 200_000_000, n_days).astype(float)

    ohlcv = pd.DataFrame(
        {"open": open_price, "high": high, "low": low, "close": close, "volume": volume},
        index=dates,
    )

    # 模拟 Net GEX（在 crash 期间转负）
    net_gex_values = rng.normal(50000, 20000, n_days)
    for ci in crash_indices:
        if ci < n_days:
            net_gex_values[ci] = rng.normal(-80000, 20000)
    # 确保 crash 前后有连续负值
    for start in [49, 149, 299]:
        for offset in range(5):
            if start + offset < n_days:
                net_gex_values[start + offset] = rng.normal(-60000, 15000)

    net_gex = pd.Series(net_gex_values, index=dates)

    # 模拟 VIX
    vix = pd.Series(15 + rng.normal(0, 3, n_days).clip(0, None), index=dates)
    for ci in crash_indices:
        if ci < n_days:
            vix.iloc[ci] = rng.uniform(30, 60)

    # 模拟 Crowding Score
    crowding = pd.Series(50 + rng.normal(0, 15, n_days).clip(-50, 50), index=dates)
    # crash 前 crowding 极高（看多拥挤）
    for start in [45, 145, 295]:
        for offset in range(5):
            if start + offset < n_days:
                crowding.iloc[start + offset] = rng.uniform(80, 100)

    return {
        "ohlcv": ohlcv,
        "net_gex": net_gex,
        "vix": vix,
        "crowding": crowding,
        "close": pd.Series(close, index=dates),
        "spot": pd.Series(close, index=dates),
    }


def test_gamma_flip(data: dict):
    """测试 Gamma Flip 三层判定"""
    logger.info("=" * 50)
    logger.info("TEST 1: GammaFlipAnalyzer")
    logger.info("=" * 50)

    from gex_crowding.signals.gamma_flip import GammaFlipAnalyzer

    analyzer = GammaFlipAnalyzer(consecutive_days=2)
    result = analyzer.analyze(data["net_gex"], data["spot"])

    summary = result.summary()
    logger.info(f"Summary: {summary}")

    assert result.regime_state.dtype == object
    assert set(result.regime_state.unique()).issubset({"positive", "negative", "neutral"})
    assert result.flip_cross_down.dtype == bool
    assert result.flip_cross_up.dtype == bool
    assert result.neg_gex_streak.dtype == int
    assert summary["total_days"] == len(data["net_gex"])
    logger.info("✓ GammaFlipAnalyzer passed")


def test_signal_matrix(data: dict):
    """测试双模式信号矩阵"""
    logger.info("=" * 50)
    logger.info("TEST 2: SignalMatrix (dual mode)")
    logger.info("=" * 50)

    from gex_crowding.signals.gamma_flip import GammaFlipAnalyzer
    from gex_crowding.signals.signal_matrix import SignalMatrix, SignalMode, generate_both_modes

    analyzer = GammaFlipAnalyzer(consecutive_days=2)
    gamma_result = analyzer.analyze(data["net_gex"], data["spot"])

    # 两种模式
    modes = generate_both_modes(gamma_result, data["crowding"])
    assert "contrarian" in modes
    assert "trend_safe" in modes

    for mode_name, df in modes.items():
        signals = df["signal"].value_counts()
        logger.info(f"  {mode_name}: {signals.to_dict()}")
        assert "signal" in df.columns
        assert "regime_state" in df.columns
        assert "crowding_score" in df.columns

    logger.info("✓ SignalMatrix passed")


def test_proxy_labels(data: dict):
    """测试代理标签生成"""
    logger.info("=" * 50)
    logger.info("TEST 3: ProxyLabelGenerator")
    logger.info("=" * 50)

    from gex_crowding.labels.proxy_labels import ProxyLabelGenerator

    gen = ProxyLabelGenerator()
    result = gen.generate(data["ohlcv"], data["vix"])

    summary = result.summary()
    logger.info(f"Summary: {summary}")

    assert result.gex_label_proxy.dtype == bool
    assert result.proxy_confidence.dtype == object
    assert summary["total_days"] == len(data["ohlcv"])
    logger.info("✓ ProxyLabelGenerator passed")


def test_backtest_engine(data: dict):
    """测试回测引擎"""
    logger.info("=" * 50)
    logger.info("TEST 4: BacktestEngine")
    logger.info("=" * 50)

    from gex_crowding.backtest.engine import BacktestEngine, BacktestSignalInput
    from gex_crowding.backtest.metrics import (
        compute_performance_metrics,
        compute_diagnostic_metrics,
        format_metrics_table,
    )

    # 简单信号：每 20 天交替做多/平仓
    n = len(data["close"])
    signal = pd.Series("NEUTRAL", index=data["close"].index)
    for i in range(0, n, 40):
        end = min(i + 20, n)
        signal.iloc[i:end] = "LONG_SIGNAL"

    si = BacktestSignalInput.from_signal_series(
        price_close=data["close"],
        signal=signal,
        price_high=data["ohlcv"]["high"],
        price_low=data["ohlcv"]["low"],
    )

    engine = BacktestEngine()
    result = engine.run(si)

    perf = compute_performance_metrics(result)
    diag = compute_diagnostic_metrics(result)

    logger.info(f"  Total trades: {result.total_trades}")
    logger.info(f"  Long trades: {len(result.long_trades)}")
    logger.info(f"  Sharpe: {perf['sharpe_ratio']:.3f}")
    logger.info(f"  Max DD: {perf['max_drawdown']:.2%}")
    logger.info(f"  Win rate: {perf['win_rate']:.2%}")
    logger.info(f"  Avg hold: {diag['avg_hold_days']:.1f} days")

    assert result.total_trades > 0
    assert result.equity_curve.notna().any()
    logger.info("✓ BacktestEngine passed")


def test_6_groups(data: dict):
    """测试 6 组回测"""
    logger.info("=" * 50)
    logger.info("TEST 5: 6-Group Backtest")
    logger.info("=" * 50)

    from gex_crowding.backtest.groups import run_all_groups, print_comparison_table
    from gex_crowding.backtest.merge_data import merge_backtest_data
    from gex_crowding.labels.proxy_labels import ProxyLabelGenerator

    # 生成合并数据
    proxy_gen = ProxyLabelGenerator()
    proxy_result = proxy_gen.generate(data["ohlcv"], data["vix"])

    merged = merge_backtest_data(
        ohlcv=data["ohlcv"],
        vix=data["vix"],
        crowding_score=data["crowding"],
        proxy_result=proxy_result,
        proxy_mode="hybrid",
    )

    results = run_all_groups(merged)

    for g, r in results.items():
        p = r["perf"]
        logger.info(
            f"  Group {g}: Sharpe={p['sharpe_ratio']:.3f}, "
            f"Return={p['annual_return']:.2%}, "
            f"Trades={p['total_trades']}"
        )

    print_comparison_table(results)

    assert len(results) == 6
    logger.info("✓ 6-Group Backtest passed")


def test_stat_tests(data: dict):
    """测试统计检验"""
    logger.info("=" * 50)
    logger.info("TEST 6: Statistical Tests")
    logger.info("=" * 50)

    from gex_crowding.backtest.stat_tests import event_window_test, stratification_test

    # 事件窗检验
    gex_label = data["ohlcv"]["close"].pct_change() < -0.02  # 模拟大跌事件
    event_df = event_window_test(data["close"], gex_label, windows=[1, 3, 5])
    logger.info(f"Event window test:\n{event_df.to_string()}")
    assert len(event_df) == 3

    # 分层检验
    daily_ret = data["close"].pct_change().fillna(0)
    strat_df = stratification_test(daily_ret, data["vix"], quantiles=3)
    logger.info(f"Stratification test:\n{strat_df.to_string()}")
    assert len(strat_df) >= 2

    logger.info("✓ Statistical Tests passed")


def main():
    logger.info("\n" + "█" * 60)
    logger.info("  阶段二核心模块验证")
    logger.info("█" * 60)

    data = generate_synthetic_data(500)
    logger.info(f"Synthetic data: {len(data['close'])} days, "
                f"{data['close'].index[0].date()} → {data['close'].index[-1].date()}")

    test_gamma_flip(data)
    test_signal_matrix(data)
    test_proxy_labels(data)
    test_backtest_engine(data)
    test_6_groups(data)
    test_stat_tests(data)

    logger.info("\n" + "█" * 60)
    logger.info("  ALL TESTS PASSED!")
    logger.info("█" * 60)


if __name__ == "__main__":
    main()
