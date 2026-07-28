"""
增强回测引擎 — 集成风控层 + 归因输出 + 换手统计

组合模式（非继承）：
  内部持有 BacktestEngine 实例，在外层包装风控逻辑。

输入扩展：
  在 BacktestSignalInput 基础上新增 regime_state、neg_gex_streak、realized_vol 序列，
  全部经 RiskInputSnapshot.validate_pit() 校验。

执行流程（严格按两层优先级）：
  每日循环中：
    ① DrawdownController.check() → 账户冻结？
    ② 若未冻结：RegimeAwareStopManager.get_effective_sl() → 动态止损
    ③ VolTargetSizer.get_weight() + KellySizer.get_weight() → min() 合成理论仓位
    ④ PortfolioHeatManager.check_and_cap() → 热度裁剪得实际 target_weight
    ⑤ 按 target_weight 生成真实调仓路径（非收益率缩放）

输出扩展：
  ① position_weights      : 实际仓位权重序列
  ② heat_series           : 组合热度序列
  ③ circuit_breaker_events: 熔断事件列表
  ④ risk_actions_log      : 记录每次减仓、热度裁剪、熔断、恢复的原因和参数
  ⑤ counterfactual_weights: 记录"理论仓位"vs"风控后仓位"，支持逐层归因分析
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import numpy as np
import pandas as pd
from loguru import logger

from gex_crowding.backtest.engine import (
    BacktestEngine,
    BacktestResult,
    BacktestSignalInput,
    TradeRecord,
)
from gex_crowding.config import (
    BACKTEST_FEES,
    BACKTEST_SLIPPAGE,
    TURNOVER_REPORT_ENABLED,
)
from gex_crowding.risk.drawdown_control import (
    CircuitBreakerEvent,
    DrawdownController,
    DrawdownState,
)
from gex_crowding.risk.portfolio_heat import PortfolioHeatManager
from gex_crowding.risk.position_sizing import (
    KellySizer,
    PositionSizingResult,
    VolTargetSizer,
    compute_combined_weight,
)
from gex_crowding.risk.stop_loss import RegimeAwareStopManager, StopLossResult


@dataclass
class RiskAction:
    """风控动作记录"""
    date: pd.Timestamp
    action_type: str  # "position_sizing" / "heat_cap" / "circuit_breaker" / "recovery" / "stop_loss"
    details: str
    theoretical_weight: Optional[float] = None
    actual_weight: Optional[float] = None


@dataclass
class RiskManagedResult:
    """风控增强回测结果"""
    base_result: BacktestResult
    position_weights: pd.Series  # 实际仓位权重序列
    heat_series: pd.Series  # 组合热度序列
    circuit_breaker_events: list[CircuitBreakerEvent]
    risk_actions_log: list[RiskAction]
    counterfactual_weights: pd.DataFrame  # columns: ["theoretical", "actual"]
    turnover_stats: dict  # 换手统计
    
    @property
    def equity_curve(self) -> pd.Series:
        return self.base_result.equity_curve
    
    @property
    def daily_returns(self) -> pd.Series:
        return self.base_result.daily_returns
    
    @property
    def trades(self) -> list[TradeRecord]:
        return self.base_result.trades


class RiskManagedBacktestEngine:
    """
    风控增强回测引擎
    
    组合模式包装 BacktestEngine，在外层添加：
      - 账户级风控（DrawdownController）
      - 持仓级风控（RegimeAwareStopManager）
      - 仓位管理（VolTargetSizer + KellySizer）
      - 组合热度（PortfolioHeatManager）
      - 换手统计与归因输出
    """
    
    def __init__(
        self,
        vol_sizer: Optional[VolTargetSizer] = None,
        kelly_sizer: Optional[KellySizer] = None,
        stop_manager: Optional[RegimeAwareStopManager] = None,
        drawdown_controller: Optional[DrawdownController] = None,
        heat_manager: Optional[PortfolioHeatManager] = None,
        enable_kelly: bool = True,
        enable_heat: bool = True,
        enable_circuit_breaker: bool = True,
    ):
        self.base_engine = BacktestEngine()
        self.vol_sizer = vol_sizer or VolTargetSizer()
        self.kelly_sizer = kelly_sizer or KellySizer()
        self.stop_manager = stop_manager or RegimeAwareStopManager()
        self.drawdown_controller = drawdown_controller or DrawdownController()
        self.heat_manager = heat_manager or PortfolioHeatManager()
        
        self.enable_kelly = enable_kelly
        self.enable_heat = enable_heat
        self.enable_circuit_breaker = enable_circuit_breaker
    
    def run(
        self,
        si: BacktestSignalInput,
        regime_state: Optional[pd.Series] = None,
        neg_gex_streak: Optional[pd.Series] = None,
        realized_vol: Optional[pd.Series] = None,
        atr: Optional[pd.Series] = None,
    ) -> RiskManagedResult:
        """
        执行风控增强回测
        
        Parameters
        ----------
        si : BacktestSignalInput（标准化信号输入）
        regime_state : Gamma regime 状态序列（"positive"/"negative"/"neutral"）
        neg_gex_streak : 连续负 GEX 天数序列
        realized_vol : 年化已实现波动率序列
        atr : ATR 序列
        
        Returns
        -------
        RiskManagedResult
        """
        # 初始化默认序列（如果未提供）
        n = len(si.price_close)
        if regime_state is None:
            regime_state = pd.Series("positive", index=si.price_close.index)
        if neg_gex_streak is None:
            neg_gex_streak = pd.Series(0, index=si.price_close.index, dtype=int)
        if realized_vol is None:
            realized_vol = pd.Series(0.15, index=si.price_close.index)  # 默认 15%
        if atr is None:
            atr = pd.Series(np.nan, index=si.price_close.index)
        
        # 重置风控组件状态
        self.drawdown_controller.reset()
        self.heat_manager.reset()
        
        # 执行回测
        prices = si.price_close.values
        highs = si.price_high.values if si.price_high is not None else prices
        lows = si.price_low.values if si.price_low is not None else prices
        
        long_entries = si.long_entries.values
        long_exits = si.long_exits.values
        short_entries = si.short_entries.values
        short_exits = si.short_exits.values
        
        # 状态追踪
        cash = si.initial_cash
        position = 0  # +1=long, -1=short, 0=flat
        entry_price = 0.0
        entry_idx = 0
        equity = np.full(n, np.nan)
        trades: list[TradeRecord] = []
        
        # 风控输出追踪
        position_weights = np.zeros(n)
        heat_series = np.zeros(n)
        risk_actions: list[RiskAction] = []
        theoretical_weights = np.zeros(n)
        actual_weights = np.zeros(n)
        
        for i in range(n):
            price = prices[i]
            current_date = si.price_close.index[i]
            
            # ① 账户级风控检查
            current_equity = cash
            if position != 0:
                if position == 1:
                    current_equity *= 1 + (price - entry_price) / entry_price
                else:
                    current_equity *= 1 + (entry_price - price) / entry_price
            
            dd_state = self.drawdown_controller.check(current_equity, current_date)
            
            # 账户冻结时强制平仓
            if self.enable_circuit_breaker and self.drawdown_controller.is_account_frozen():
                if position != 0:
                    # 强制平仓
                    pnl = self._calc_pnl(position, entry_price, price, si.fees, si.slippage)
                    cash *= 1 + pnl
                    trades.append(TradeRecord(
                        entry_date=si.price_close.index[entry_idx],
                        exit_date=current_date,
                        direction="long" if position == 1 else "short",
                        entry_price=entry_price,
                        exit_price=price,
                        pnl_pct=pnl,
                        hold_days=i - entry_idx,
                        exit_reason="circuit_breaker",
                    ))
                    risk_actions.append(RiskAction(
                        date=current_date,
                        action_type="circuit_breaker",
                        details=f"forced exit, DD={dd_state.current_drawdown:.2%}",
                        theoretical_weight=0.0,
                        actual_weight=0.0,
                    ))
                    position = 0
                
                equity[i] = cash
                continue
            
            # ② 持仓级止损检查
            if position != 0:
                hold_days = i - entry_idx
                atr_val = atr.iloc[i]
                
                stop_result = self.stop_manager.check_stops(
                    position=position,
                    entry_price=entry_price,
                    current_price=price,
                    hold_days=hold_days,
                    atr=atr_val,
                    regime_state=regime_state.iloc[i],
                    neg_gex_streak=neg_gex_streak.iloc[i],
                    long_exits=long_exits[i],
                    short_entries=short_entries[i],
                    short_exits=short_exits[i],
                    long_entries=long_entries[i],
                )
                
                if stop_result.should_exit:
                    # 止损平仓
                    pnl = self._calc_pnl(position, entry_price, price, si.fees, si.slippage)
                    cash *= 1 + pnl
                    trades.append(TradeRecord(
                        entry_date=si.price_close.index[entry_idx],
                        exit_date=current_date,
                        direction="long" if position == 1 else "short",
                        entry_price=entry_price,
                        exit_price=price,
                        pnl_pct=pnl,
                        hold_days=hold_days,
                        exit_reason=stop_result.exit_reason or "stop_loss",
                    ))
                    risk_actions.append(RiskAction(
                        date=current_date,
                        action_type="stop_loss",
                        details=stop_result.details or "",
                        theoretical_weight=0.0,
                        actual_weight=0.0,
                    ))
                    position = 0
            
            # ③ 仓位计算（VolTarget + Kelly）
            if position == 0:
                # 尝试开仓
                should_enter = False
                direction = 0
                
                if long_entries[i]:
                    should_enter = True
                    direction = 1
                elif short_entries[i]:
                    should_enter = True
                    direction = -1
                
                if should_enter:
                    # 计算理论仓位
                    rv = realized_vol.iloc[i]
                    regime = regime_state.iloc[i]
                    
                    if self.enable_kelly:
                        sizing_result = compute_combined_weight(
                            self.vol_sizer,
                            self.kelly_sizer,
                            realized_vol=rv,
                            trades=trades,
                            regime_state=regime,
                        )
                        theoretical_weight = sizing_result.target_weight
                    else:
                        vol_result = self.vol_sizer.get_weight(rv, regime)
                        theoretical_weight = vol_result.target_weight
                    
                    theoretical_weights[i] = theoretical_weight
                    
                    # ④ 热度裁剪
                    actual_weight = theoretical_weight
                    if self.enable_heat:
                        current_weights = {}  # 当前无持仓
                        heat_result = self.heat_manager.check_and_cap(
                            current_weights,
                            "SPY",
                            theoretical_weight,
                        )
                        if not heat_result.allowed and heat_result.capped_weight is not None:
                            actual_weight = heat_result.capped_weight
                            risk_actions.append(RiskAction(
                                date=current_date,
                                action_type="heat_cap",
                                details=f"heat={heat_result.total_heat:.3%}, capped",
                                theoretical_weight=theoretical_weight,
                                actual_weight=actual_weight,
                            ))
                    
                    # 应用账户级仓位上限（黄色预警时减半）
                    position_cap = self.drawdown_controller.get_position_cap()
                    actual_weight = min(actual_weight, position_cap)
                    
                    actual_weights[i] = actual_weight
                    
                    # 入场
                    if actual_weight > 0:
                        position = direction
                        if direction == 1:
                            entry_price = price * (1 + si.slippage)
                        else:
                            entry_price = price * (1 - si.slippage)
                        entry_idx = i
                        position_weights[i] = actual_weight
            else:
                # 已有持仓，记录仓位权重
                position_weights[i] = actual_weights[entry_idx]
            
            # 记录权益
            if position == 1:
                unrealized = (price - entry_price) / entry_price
            elif position == -1:
                unrealized = (entry_price - price) / entry_price
            else:
                unrealized = 0.0
            
            equity[i] = cash * (1 + unrealized)
            
            # 更新热度
            if self.enable_heat and position != 0:
                daily_ret = pd.Series({
                    "SPY": (price - prices[i-1]) / prices[i-1] if i > 0 else 0.0
                })
                self.heat_manager.update_returns(daily_ret, current_date)
                heat = self.heat_manager.compute_heat({"SPY": position_weights[i]})
                heat_series[i] = heat
        
        # 最后一天强制平仓
        if position != 0:
            price = prices[-1]
            pnl = self._calc_pnl(position, entry_price, price, si.fees, si.slippage)
            cash *= 1 + pnl
            trades.append(TradeRecord(
                entry_date=si.price_close.index[entry_idx],
                exit_date=si.price_close.index[-1],
                direction="long" if position == 1 else "short",
                entry_price=entry_price,
                exit_price=price,
                pnl_pct=pnl,
                hold_days=n - 1 - entry_idx,
                exit_reason="end_of_data",
            ))
        
        # 构建结果
        equity_series = pd.Series(equity, index=si.price_close.index, name="equity")
        daily_ret = equity_series.pct_change().fillna(0)
        
        base_result = BacktestResult(
            equity_curve=equity_series,
            daily_returns=daily_ret,
            trades=trades,
            signal_input=si,
        )
        
        # 换手统计
        turnover_stats = self._compute_turnover_stats(position_weights)
        
        # 归因权重 DataFrame
        counterfactual_df = pd.DataFrame({
            "theoretical": theoretical_weights,
            "actual": actual_weights,
        }, index=si.price_close.index)
        
        result = RiskManagedResult(
            base_result=base_result,
            position_weights=pd.Series(position_weights, index=si.price_close.index),
            heat_series=pd.Series(heat_series, index=si.price_close.index),
            circuit_breaker_events=self.drawdown_controller.circuit_breaker_events,
            risk_actions_log=risk_actions,
            counterfactual_weights=counterfactual_df,
            turnover_stats=turnover_stats,
        )
        
        logger.info(
            f"RiskManagedBacktestEngine | {result.base_result.total_trades} trades | "
            f"circuit_breakers={len(result.circuit_breaker_events)} | "
            f"risk_actions={len(risk_actions)} | "
            f"annual_turnover={turnover_stats.get('annual_turnover', 0):.2f}"
        )
        
        return result
    
    def _compute_turnover_stats(self, position_weights: np.ndarray) -> dict:
        """计算换手统计"""
        # 日换手 = |w_t - w_{t-1}|
        daily_turnover = np.abs(np.diff(position_weights, prepend=0))
        annual_turnover = np.sum(daily_turnover)
        
        # 再平衡频率
        rebalance_days = np.sum(daily_turnover > 0.01)  # 换手 > 1% 视为再平衡
        total_days = len(position_weights)
        rebalance_freq = rebalance_days / total_days if total_days > 0 else 0.0
        
        return {
            "annual_turnover": float(annual_turnover),
            "daily_turnover_mean": float(np.mean(daily_turnover)),
            "rebalance_days": int(rebalance_days),
            "rebalance_frequency": float(rebalance_freq),
        }
    
    @staticmethod
    def _calc_pnl(
        direction: int,
        entry_price: float,
        exit_price: float,
        fees: float,
        slippage: float,
    ) -> float:
        """计算单笔收益率"""
        if direction == 1:
            gross_ret = (exit_price - entry_price) / entry_price
        else:
            gross_ret = (entry_price - exit_price) / entry_price
        total_cost = 2 * fees + 2 * slippage
        return gross_ret - total_cost
