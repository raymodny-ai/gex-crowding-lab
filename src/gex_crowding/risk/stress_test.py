"""
压力测试模块 — 分年验证 + 高波动阶段测试 + 样本外锁参

分年验证：
  将回测区间按年拆分，分别计算风控指标，
  识别"风控只在极端年份有效"的假象。

高波动阶段压力测试：
  在 2020（COVID）、2022（Fed Tightening）、2024（Yen Carry Unwind）
  等子区间单独跑，对比平稳年份（2017、2019、2023）的风控表现。

样本外锁参：
  前 70% 选参，后 30% 只做一次锁参验证，
  比较 IS vs OOS 的风控指标一致性。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import pandas as pd
from loguru import logger

from gex_crowding.backtest.engine import BacktestSignalInput
from gex_crowding.backtest.metrics import compute_performance_metrics
from gex_crowding.config import OOS_SPLIT_RATIO
from gex_crowding.risk.enhanced_engine import RiskManagedBacktestEngine


@dataclass
class StressTestResult:
    """压力测试结果"""
    period_name: str
    start_date: pd.Timestamp
    end_date: pd.Timestamp
    annual_return: float
    sharpe_ratio: float
    max_drawdown: float
    calmar_ratio: float
    circuit_breaker_count: int
    total_trades: int


@dataclass
class OOSValidationResult:
    """样本外验证结果"""
    is_annual_return: float
    is_sharpe: float
    is_max_dd: float
    oos_annual_return: float
    oos_sharpe: float
    oos_max_dd: float
    sharpe_ratio_oos_is: float  # OOS / IS
    max_dd_ratio_oos_is: float  # OOS / IS（绝对值）
    passed: bool  # 是否通过验证


class RiskStressTester:
    """
    风险压力测试器
    
    分年验证 + 高波动阶段测试 + 样本外锁参
    """
    
    # 高波动阶段定义
    STRESS_PERIODS = {
        "COVID-19": ("2020-02-01", "2020-04-30"),
        "Fed Tightening 2022": ("2022-01-01", "2022-12-31"),
        "Yen Carry Unwind 2024": ("2024-07-01", "2024-09-30"),
    }
    
    # 平稳阶段定义
    CALM_PERIODS = {
        "Calm 2017": ("2017-01-01", "2017-12-31"),
        "Calm 2019": ("2019-01-01", "2019-12-31"),
        "Calm 2023": ("2023-01-01", "2023-12-31"),
    }
    
    def __init__(
        self,
        engine: Optional[RiskManagedBacktestEngine] = None,
        oos_split_ratio: float = OOS_SPLIT_RATIO,
    ):
        self.engine = engine or RiskManagedBacktestEngine()
        self.oos_split_ratio = oos_split_ratio
    
    def run_yearly_breakdown(
        self,
        si: BacktestSignalInput,
        regime_state: Optional[pd.Series] = None,
        neg_gex_streak: Optional[pd.Series] = None,
        realized_vol: Optional[pd.Series] = None,
        atr: Optional[pd.Series] = None,
    ) -> list[StressTestResult]:
        """
        分年验证：将回测区间按年拆分
        
        Returns
        -------
        list[StressTestResult] : 每年的结果
        """
        results = []
        
        # 获取年份范围
        start_year = si.price_close.index[0].year
        end_year = si.price_close.index[-1].year
        
        for year in range(start_year, end_year + 1):
            # 筛选当年的数据
            mask = si.price_close.index.year == year
            if not mask.any():
                continue
            
            # 构建当年的 BacktestSignalInput
            si_year = self._slice_signal_input(si, mask)
            
            # 筛选风控序列
            regime_year = regime_state[mask] if regime_state is not None else None
            streak_year = neg_gex_streak[mask] if neg_gex_streak is not None else None
            rv_year = realized_vol[mask] if realized_vol is not None else None
            atr_year = atr[mask] if atr is not None else None
            
            # 运行回测
            result = self.engine.run(
                si_year, regime_year, streak_year, rv_year, atr_year
            )
            perf = compute_performance_metrics(result.base_result)
            
            results.append(StressTestResult(
                period_name=str(year),
                start_date=si_year.price_close.index[0],
                end_date=si_year.price_close.index[-1],
                annual_return=perf["annual_return"],
                sharpe_ratio=perf["sharpe_ratio"],
                max_drawdown=perf["max_drawdown"],
                calmar_ratio=perf["calmar_ratio"],
                circuit_breaker_count=len(result.circuit_breaker_events),
                total_trades=perf["total_trades"],
            ))
        
        return results
    
    def run_stress_periods(
        self,
        si: BacktestSignalInput,
        regime_state: Optional[pd.Series] = None,
        neg_gex_streak: Optional[pd.Series] = None,
        realized_vol: Optional[pd.Series] = None,
        atr: Optional[pd.Series] = None,
    ) -> dict[str, StressTestResult]:
        """
        高波动阶段压力测试
        
        Returns
        -------
        dict[str, StressTestResult] : {period_name: result}
        """
        results = {}
        
        for period_name, (start, end) in self.STRESS_PERIODS.items():
            result = self._run_period(
                period_name, start, end,
                si, regime_state, neg_gex_streak, realized_vol, atr
            )
            if result is not None:
                results[period_name] = result
        
        return results
    
    def run_calm_periods(
        self,
        si: BacktestSignalInput,
        regime_state: Optional[pd.Series] = None,
        neg_gex_streak: Optional[pd.Series] = None,
        realized_vol: Optional[pd.Series] = None,
        atr: Optional[pd.Series] = None,
    ) -> dict[str, StressTestResult]:
        """
        平稳阶段测试
        
        Returns
        -------
        dict[str, StressTestResult] : {period_name: result}
        """
        results = {}
        
        for period_name, (start, end) in self.CALM_PERIODS.items():
            result = self._run_period(
                period_name, start, end,
                si, regime_state, neg_gex_streak, realized_vol, atr
            )
            if result is not None:
                results[period_name] = result
        
        return results
    
    def run_oos_validation(
        self,
        si: BacktestSignalInput,
        regime_state: Optional[pd.Series] = None,
        neg_gex_streak: Optional[pd.Series] = None,
        realized_vol: Optional[pd.Series] = None,
        atr: Optional[pd.Series] = None,
    ) -> OOSValidationResult:
        """
        样本外锁参验证
        
        前 70% 为 IS（In-Sample），后 30% 为 OOS（Out-of-Sample）
        
        Returns
        -------
        OOSValidationResult
        """
        n = len(si.price_close)
        split_idx = int(n * (1 - self.oos_split_ratio))
        
        # IS 部分
        si_is = self._slice_signal_input(si, slice(None, split_idx))
        regime_is = regime_state.iloc[:split_idx] if regime_state is not None else None
        streak_is = neg_gex_streak.iloc[:split_idx] if neg_gex_streak is not None else None
        rv_is = realized_vol.iloc[:split_idx] if realized_vol is not None else None
        atr_is = atr.iloc[:split_idx] if atr is not None else None
        
        result_is = self.engine.run(si_is, regime_is, streak_is, rv_is, atr_is)
        perf_is = compute_performance_metrics(result_is.base_result)
        
        # OOS 部分
        si_oos = self._slice_signal_input(si, slice(split_idx, None))
        regime_oos = regime_state.iloc[split_idx:] if regime_state is not None else None
        streak_oos = neg_gex_streak.iloc[split_idx:] if neg_gex_streak is not None else None
        rv_oos = realized_vol.iloc[split_idx:] if realized_vol is not None else None
        atr_oos = atr.iloc[split_idx:] if atr is not None else None
        
        result_oos = self.engine.run(si_oos, regime_oos, streak_oos, rv_oos, atr_oos)
        perf_oos = compute_performance_metrics(result_oos.base_result)
        
        # 计算比值
        sharpe_ratio = (
            perf_oos["sharpe_ratio"] / perf_is["sharpe_ratio"]
            if perf_is["sharpe_ratio"] > 0
            else 0.0
        )
        max_dd_ratio = (
            abs(perf_oos["max_drawdown"]) / abs(perf_is["max_drawdown"])
            if perf_is["max_drawdown"] != 0
            else 0.0
        )
        
        # 验证条件：OOS Sharpe >= IS Sharpe × 0.7
        passed = sharpe_ratio >= 0.7
        
        return OOSValidationResult(
            is_annual_return=perf_is["annual_return"],
            is_sharpe=perf_is["sharpe_ratio"],
            is_max_dd=perf_is["max_drawdown"],
            oos_annual_return=perf_oos["annual_return"],
            oos_sharpe=perf_oos["sharpe_ratio"],
            oos_max_dd=perf_oos["max_drawdown"],
            sharpe_ratio_oos_is=sharpe_ratio,
            max_dd_ratio_oos_is=max_dd_ratio,
            passed=passed,
        )
    
    def _run_period(
        self,
        period_name: str,
        start: str,
        end: str,
        si: BacktestSignalInput,
        regime_state: Optional[pd.Series],
        neg_gex_streak: Optional[pd.Series],
        realized_vol: Optional[pd.Series],
        atr: Optional[pd.Series],
    ) -> Optional[StressTestResult]:
        """运行单个时间段"""
        start_ts = pd.Timestamp(start)
        end_ts = pd.Timestamp(end)
        
        mask = (si.price_close.index >= start_ts) & (si.price_close.index <= end_ts)
        if not mask.any():
            logger.warning(f"[StressTest] Period {period_name} has no data")
            return None
        
        si_period = self._slice_signal_input(si, mask)
        regime_period = regime_state[mask] if regime_state is not None else None
        streak_period = neg_gex_streak[mask] if neg_gex_streak is not None else None
        rv_period = realized_vol[mask] if realized_vol is not None else None
        atr_period = atr[mask] if atr is not None else None
        
        result = self.engine.run(
            si_period, regime_period, streak_period, rv_period, atr_period
        )
        perf = compute_performance_metrics(result.base_result)
        
        return StressTestResult(
            period_name=period_name,
            start_date=si_period.price_close.index[0],
            end_date=si_period.price_close.index[-1],
            annual_return=perf["annual_return"],
            sharpe_ratio=perf["sharpe_ratio"],
            max_drawdown=perf["max_drawdown"],
            calmar_ratio=perf["calmar_ratio"],
            circuit_breaker_count=len(result.circuit_breaker_events),
            total_trades=perf["total_trades"],
        )
    
    def _slice_signal_input(
        self,
        si: BacktestSignalInput,
        mask,
    ) -> BacktestSignalInput:
        """切片 BacktestSignalInput"""
        return BacktestSignalInput(
            price_close=si.price_close[mask],
            long_entries=si.long_entries[mask],
            long_exits=si.long_exits[mask],
            short_entries=si.short_entries[mask],
            short_exits=si.short_exits[mask],
            price_high=si.price_high[mask] if si.price_high is not None else None,
            price_low=si.price_low[mask] if si.price_low is not None else None,
            sl_stop=si.sl_stop,
            tp_stop=si.tp_stop,
            atr_period=si.atr_period,
            atr_mult=si.atr_mult,
            max_hold_days=si.max_hold_days,
            fees=si.fees,
            slippage=si.slippage,
            initial_cash=si.initial_cash,
            metadata=si.metadata,
        )
    
    def format_stress_test_report(
        self,
        yearly: list[StressTestResult],
        stress: dict[str, StressTestResult],
        calm: dict[str, StressTestResult],
        oos: OOSValidationResult,
    ) -> str:
        """格式化压力测试报告"""
        lines = [
            "",
            "=" * 100,
            "  风险压力测试报告",
            "=" * 100,
        ]
        
        # 分年验证
        lines.append("\n【分年验证】")
        lines.append(
            f"  {'年份':<8s} {'年化收益':>10s} {'夏普':>8s} {'最大回撤':>10s} "
            f"{'Calmar':>8s} {'熔断次数':>10s} {'交易数':>8s}"
        )
        lines.append("-" * 100)
        for r in yearly:
            lines.append(
                f"  {r.period_name:<8s} "
                f"{r.annual_return:>9.2%} "
                f"{r.sharpe_ratio:>8.3f} "
                f"{r.max_drawdown:>9.2%} "
                f"{r.calmar_ratio:>8.3f} "
                f"{r.circuit_breaker_count:>10d} "
                f"{r.total_trades:>7d}"
            )
        
        # 高波动阶段
        lines.append("\n【高波动阶段压力测试】")
        lines.append(
            f"  {'阶段':<25s} {'年化收益':>10s} {'夏普':>8s} {'最大回撤':>10s} "
            f"{'熔断次数':>10s}"
        )
        lines.append("-" * 100)
        for name, r in stress.items():
            lines.append(
                f"  {name:<25s} "
                f"{r.annual_return:>9.2%} "
                f"{r.sharpe_ratio:>8.3f} "
                f"{r.max_drawdown:>9.2%} "
                f"{r.circuit_breaker_count:>10d}"
            )
        
        # 平稳阶段
        lines.append("\n【平稳阶段对照】")
        for name, r in calm.items():
            lines.append(
                f"  {name:<25s} "
                f"{r.annual_return:>9.2%} "
                f"{r.sharpe_ratio:>8.3f} "
                f"{r.max_drawdown:>9.2%} "
                f"{r.circuit_breaker_count:>10d}"
            )
        
        # OOS 验证
        lines.append("\n【样本外锁参验证】")
        lines.append(f"  IS  Sharpe: {oos.is_sharpe:.3f}, MaxDD: {oos.is_max_dd:.2%}")
        lines.append(f"  OOS Sharpe: {oos.oos_sharpe:.3f}, MaxDD: {oos.oos_max_dd:.2%}")
        lines.append(f"  OOS/IS Sharpe Ratio: {oos.sharpe_ratio_oos_is:.3f}")
        lines.append(f"  验证结果: {'✅ PASSED' if oos.passed else '❌ FAILED'}")
        
        lines.append("=" * 100)
        output = "\n".join(lines)
        logger.info("\n" + output)
        return output
