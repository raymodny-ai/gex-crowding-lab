"""
6 组回测执行器

组别定义：
  A: 完整共振    — GEX 标签 + Crowding 极值（核心主假设）
  B: 仅 GEX     — 不加情绪过滤（看结构层单独贡献）
  C: 仅 Crowding — 不加 GEX 过滤（看情绪层单独贡献）
  D: Buy & Hold — SPY 持有基准
  E: GEX + 随机 Crowding — 排除"过滤器幻觉"（用随机等频 crowding 替代）
  F: Crowding + 随机 Regime — 排除"regime 幻觉"（用随机标签替代 GEX）

每组输出完整的绩效指标 + 诊断指标。
"""

from __future__ import annotations

from typing import Optional

import numpy as np
import pandas as pd
from loguru import logger

from gex_crowding.backtest.engine import BacktestEngine, BacktestSignalInput
from gex_crowding.backtest.metrics import (
    compute_diagnostic_metrics,
    compute_performance_metrics,
    format_metrics_table,
)
from gex_crowding.config import (
    CROWDING_HIGH_THRESHOLD,
    CROWDING_LOW_THRESHOLD,
)


def generate_signals_group_a(
    merged_data: pd.DataFrame,
    crowding_high: float = CROWDING_HIGH_THRESHOLD,
    crowding_low: float = CROWDING_LOW_THRESHOLD,
) -> pd.Series:
    """
    组A：完整共振信号
    - gex_label=True AND crowding >= high → SHORT_SIGNAL
    - gex_label=True AND crowding <= low  → LONG_SIGNAL
    - 其他 → NEUTRAL
    """
    signal = pd.Series("NEUTRAL", index=merged_data.index)
    gex = merged_data["gex_label"].astype(bool)
    cs = merged_data["crowding_score"]

    signal[gex & (cs >= crowding_high)] = "SHORT_SIGNAL"
    signal[gex & (cs <= crowding_low)] = "LONG_SIGNAL"
    return signal


def generate_signals_group_b(merged_data: pd.DataFrame) -> pd.Series:
    """
    组B：仅 GEX — 负 Gamma 期间做多（反转假设）
    - gex_label=True → LONG_SIGNAL（简化，不加情绪过滤）
    """
    signal = pd.Series("NEUTRAL", index=merged_data.index)
    gex = merged_data["gex_label"].astype(bool)
    signal[gex] = "LONG_SIGNAL"
    return signal


def generate_signals_group_c(
    merged_data: pd.DataFrame,
    crowding_high: float = CROWDING_HIGH_THRESHOLD,
    crowding_low: float = CROWDING_LOW_THRESHOLD,
) -> pd.Series:
    """
    组C：仅 Crowding — 不看 GEX，只看情绪极值
    - crowding >= high → SHORT_SIGNAL
    - crowding <= low  → LONG_SIGNAL
    """
    signal = pd.Series("NEUTRAL", index=merged_data.index)
    cs = merged_data["crowding_score"]
    signal[cs >= crowding_high] = "SHORT_SIGNAL"
    signal[cs <= crowding_low] = "LONG_SIGNAL"
    return signal


def generate_signals_group_d(merged_data: pd.DataFrame) -> pd.Series:
    """组D：Buy & Hold — 始终做多"""
    return pd.Series("LONG_SIGNAL", index=merged_data.index)


def generate_signals_group_e(
    merged_data: pd.DataFrame,
    crowding_high: float = CROWDING_HIGH_THRESHOLD,
    crowding_low: float = CROWDING_LOW_THRESHOLD,
    random_seed: int = 42,
) -> pd.Series:
    """
    组E：GEX + 随机 Crowding — 排除过滤器幻觉
    保留 GEX 标签，用随机生成的等频 crowding 信号替代真实情绪
    """
    rng = np.random.default_rng(random_seed)
    signal = pd.Series("NEUTRAL", index=merged_data.index)
    gex = merged_data["gex_label"].astype(bool)

    # 计算原始极端 crowding 的比例
    cs = merged_data["crowding_score"]
    high_ratio = (cs >= crowding_high).mean()
    low_ratio = (cs <= crowding_low).mean()

    # 生成随机等频 crowding 信号
    n = len(merged_data)
    rand_crowding = rng.random(n)
    random_high = rand_crowding < high_ratio
    random_low = rand_crowding > (1 - low_ratio)

    signal[gex & random_high] = "SHORT_SIGNAL"
    signal[gex & random_low] = "LONG_SIGNAL"
    return signal


def generate_signals_group_f(
    merged_data: pd.DataFrame,
    crowding_high: float = CROWDING_HIGH_THRESHOLD,
    crowding_low: float = CROWDING_LOW_THRESHOLD,
    random_seed: int = 42,
) -> pd.Series:
    """
    组F：Crowding + 随机 Regime — 排除 regime 幻觉
    保留真实 crowding，用随机生成的等频 GEX 标签替代
    """
    rng = np.random.default_rng(random_seed)
    signal = pd.Series("NEUTRAL", index=merged_data.index)
    cs = merged_data["crowding_score"]

    # 计算原始 gex_label 的比例
    gex_ratio = merged_data["gex_label"].mean()

    # 生成随机等频 GEX 标签
    random_gex = rng.random(len(merged_data)) < gex_ratio

    signal[random_gex & (cs >= crowding_high)] = "SHORT_SIGNAL"
    signal[random_gex & (cs <= crowding_low)] = "LONG_SIGNAL"
    return signal


# ── 统一执行接口 ──────────────────────────────────────────────

SIGNAL_GENERATORS = {
    "A": generate_signals_group_a,
    "B": generate_signals_group_b,
    "C": generate_signals_group_c,
    "D": generate_signals_group_d,
    "E": generate_signals_group_e,
    "F": generate_signals_group_f,
}


def run_group(
    group: str,
    merged_data: pd.DataFrame,
    engine: Optional[BacktestEngine] = None,
    **kwargs,
) -> dict:
    """
    执行单组回测

    Parameters
    ----------
    group : A/B/C/D/E/F
    merged_data : 合并后的数据 DataFrame
    engine : BacktestEngine 实例（可选，默认创建新实例）

    Returns
    -------
    dict with keys: group, signal, perf, diag, result
    """
    engine = engine or BacktestEngine()

    gen_func = SIGNAL_GENERATORS.get(group.upper())
    if gen_func is None:
        raise ValueError(f"Unknown group: {group}. Must be one of A/B/C/D/E/F")

    signal = gen_func(merged_data, **kwargs)

    # 构建信号输入
    si = BacktestSignalInput.from_signal_series(
        price_close=merged_data["close"],
        signal=signal,
        price_high=merged_data.get("high"),
        price_low=merged_data.get("low"),
    )

    result = engine.run(si)
    perf = compute_performance_metrics(result)
    diag = compute_diagnostic_metrics(result)

    return {
        "group": group.upper(),
        "signal": signal,
        "perf": perf,
        "diag": diag,
        "result": result,
    }


def run_all_groups(
    merged_data: pd.DataFrame,
    engine: Optional[BacktestEngine] = None,
    **kwargs,
) -> dict[str, dict]:
    """
    运行全部 6 组回测，返回 {A: ..., B: ..., C: ..., D: ..., E: ..., F: ...}
    """
    results = {}
    for group in "ABCDEF":
        logger.info(f"═══ Running Group {group} ═══")
        results[group] = run_group(group, merged_data, engine, **kwargs)

    return results


def print_comparison_table(results: dict[str, dict]) -> str:
    """输出 6 组对比表"""
    lines = [
        "",
        "=" * 80,
        "  6 组回测对比表",
        "=" * 80,
        f"  {'组别':<6s} {'年化收益':>10s} {'夏普':>8s} {'最大回撤':>10s} "
        f"{'Calmar':>8s} {'胜率':>8s} {'交易数':>8s}",
        "-" * 80,
    ]

    group_names = {
        "A": "完整共振",
        "B": "仅GEX",
        "C": "仅Crowding",
        "D": "Buy&Hold",
        "E": "GEX+随机Crowd",
        "F": "Crowd+随机Regime",
    }

    for g in "ABCDEF":
        r = results[g]
        p = r["perf"]
        name = group_names[g]
        lines.append(
            f"  {g}:{name:<12s} "
            f"{p['annual_return']:>9.2%} "
            f"{p['sharpe_ratio']:>8.3f} "
            f"{p['max_drawdown']:>9.2%} "
            f"{p['calmar_ratio']:>8.3f} "
            f"{p['win_rate']:>7.2%} "
            f"{p['total_trades']:>7d}"
        )

    lines.append("=" * 80)
    output = "\n".join(lines)
    logger.info("\n" + output)
    return output


# ══════════════════════════════════════════════════════════════
# 阶段三：风控增强回测版本
# ══════════════════════════════════════════════════════════════


def run_group_risk_managed(
    group: str,
    merged_data: pd.DataFrame,
    regime_state: Optional[pd.Series] = None,
    neg_gex_streak: Optional[pd.Series] = None,
    realized_vol: Optional[pd.Series] = None,
    atr: Optional[pd.Series] = None,
    **kwargs,
) -> dict:
    """
    执行单组风控增强回测

    Parameters
    ----------
    group : A/B/C/D/E/F
    merged_data : 合并后的数据 DataFrame
    regime_state : Gamma regime 状态序列（可选，默认从 merged_data 提取）
    neg_gex_streak : 连续负 GEX 天数序列（可选）
    realized_vol : 年化已实现波动率序列（可选）
    atr : ATR 序列（可选）

    Returns
    -------
    dict with keys: group, signal, perf, diag, result, risk_result
    """
    from gex_crowding.risk.enhanced_engine import RiskManagedBacktestEngine

    gen_func = SIGNAL_GENERATORS.get(group.upper())
    if gen_func is None:
        raise ValueError(f"Unknown group: {group}. Must be one of A/B/C/D/E/F")

    signal = gen_func(merged_data, **kwargs)

    # 构建信号输入
    si = BacktestSignalInput.from_signal_series(
        price_close=merged_data["close"],
        signal=signal,
        price_high=merged_data.get("high"),
        price_low=merged_data.get("low"),
    )

    # 从 merged_data 提取风控序列（如果未提供）
    if regime_state is None and "regime_state" in merged_data.columns:
        regime_state = merged_data["regime_state"]
    if neg_gex_streak is None and "neg_gex_streak" in merged_data.columns:
        neg_gex_streak = merged_data["neg_gex_streak"]
    if realized_vol is None and "rv20" in merged_data.columns:
        realized_vol = merged_data["rv20"]
    if atr is None and "atr" in merged_data.columns:
        atr = merged_data["atr"]

    # 风控增强引擎
    risk_engine = RiskManagedBacktestEngine()
    risk_result = risk_engine.run(
        si, regime_state, neg_gex_streak, realized_vol, atr
    )

    perf = compute_performance_metrics(risk_result.base_result)
    diag = compute_diagnostic_metrics(risk_result.base_result)

    return {
        "group": group.upper(),
        "signal": signal,
        "perf": perf,
        "diag": diag,
        "result": risk_result.base_result,
        "risk_result": risk_result,
    }


def run_all_groups_risk_managed(
    merged_data: pd.DataFrame,
    regime_state: Optional[pd.Series] = None,
    neg_gex_streak: Optional[pd.Series] = None,
    realized_vol: Optional[pd.Series] = None,
    atr: Optional[pd.Series] = None,
    **kwargs,
) -> dict[str, dict]:
    """
    运行全部 6 组风控增强回测

    使用 RiskManagedBacktestEngine 替代 BacktestEngine，
    对比有/无风控层的绩效差异。

    原有 run_all_groups() 保持不变（向后兼容）。
    """
    results = {}
    for group in "ABCDEF":
        logger.info(f"═══ Running Group {group} (Risk Managed) ═══")
        results[group] = run_group_risk_managed(
            group,
            merged_data,
            regime_state,
            neg_gex_streak,
            realized_vol,
            atr,
            **kwargs,
        )

    return results


def print_risk_managed_comparison_table(results: dict[str, dict]) -> str:
    """输出 6 组风控增强对比表"""
    lines = [
        "",
        "=" * 100,
        "  6 组风控增强回测对比表",
        "=" * 100,
        f"  {'组别':<6s} {'年化收益':>10s} {'夏普':>8s} {'最大回撤':>10s} "
        f"{'Calmar':>8s} {'胜率':>8s} {'交易数':>8s} {'熔断':>6s} {'换手':>8s}",
        "-" * 100,
    ]

    group_names = {
        "A": "完整共振",
        "B": "仅GEX",
        "C": "仅Crowding",
        "D": "Buy&Hold",
        "E": "GEX+随机Crowd",
        "F": "Crowd+随机Regime",
    }

    for g in "ABCDEF":
        r = results[g]
        p = r["perf"]
        name = group_names[g]
        
        # 提取风控结果
        risk_result = r.get("risk_result")
        cb_count = len(risk_result.circuit_breaker_events) if risk_result else 0
        turnover = risk_result.turnover_stats.get("annual_turnover", 0) if risk_result else 0
        
        lines.append(
            f"  {g}:{name:<12s} "
            f"{p['annual_return']:>9.2%} "
            f"{p['sharpe_ratio']:>8.3f} "
            f"{p['max_drawdown']:>9.2%} "
            f"{p['calmar_ratio']:>8.3f} "
            f"{p['win_rate']:>7.2%} "
            f"{p['total_trades']:>7d} "
            f"{cb_count:>6d} "
            f"{turnover:>7.2f}"
        )

    lines.append("=" * 100)
    output = "\n".join(lines)
    logger.info("\n" + output)
    return output
