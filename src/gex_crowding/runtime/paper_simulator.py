"""
Paper Simulation 本地运行器 — PaperSimulationRunner

定位：不是券商模拟器，而是"本地状态化运行器"。
  - 输入：target_weight、当前价格、风险闸门状态
  - 输出：模拟持仓、调仓记录、权益曲线

成交逻辑：
  - 使用与阶段二/三回测一致的 next-open / next-bar 规则
  - 费用与滑点取配置值（PAPER_FEE_BPS / PAPER_SLIPPAGE_BPS）

持久化：
  - 账户状态、持仓、最新权益、最近调仓动作写入 RuntimeStateStore
  - 重启后可恢复
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

import numpy as np
import pandas as pd
from loguru import logger

from gex_crowding.config import (
    MAX_DAILY_LOSS_PCT,
    PAPER_FEE_BPS,
    PAPER_INITIAL_EQUITY,
    PAPER_REBALANCE_AT,
    PAPER_SLIPPAGE_BPS,
)
from gex_crowding.runtime.freeze_switch import FreezeSwitch
from gex_crowding.runtime.state_store import PaperPosition, RuntimeState, RuntimeStateStore


@dataclass
class RebalanceRecord:
    """调仓记录"""
    date: pd.Timestamp
    symbol: str
    direction: str  # "buy" / "sell"
    shares_delta: int  # 股数变化
    price: float
    fee: float
    slippage_cost: float
    target_weight: float
    previous_weight: float

    def to_dict(self) -> dict:
        return {
            "date": self.date.isoformat(),
            "symbol": self.symbol,
            "direction": self.direction,
            "shares_delta": self.shares_delta,
            "price": self.price,
            "fee": self.fee,
            "slippage_cost": self.slippage_cost,
            "target_weight": self.target_weight,
            "previous_weight": self.previous_weight,
        }


@dataclass
class PaperSimResult:
    """PaperSim 单次运行结果"""
    rebalance_records: list[RebalanceRecord] = field(default_factory=list)
    equity_before: float = 0.0
    equity_after: float = 0.0
    daily_return: float = 0.0
    current_weight: float = 0.0
    target_weight: float = 0.0
    positions: list[PaperPosition] = field(default_factory=list)
    was_rebalanced: bool = False


class PaperSimulationRunner:
    """
    Paper Simulation 本地运行器

    使用与回测一致的成交规则，在本地模拟仓位调整和权益变化。
    """

    def __init__(
        self,
        state_store: Optional[RuntimeStateStore] = None,
        freeze_switch: Optional[FreezeSwitch] = None,
        initial_equity: float = PAPER_INITIAL_EQUITY,
        fee_bps: float = PAPER_FEE_BPS,
        slippage_bps: float = PAPER_SLIPPAGE_BPS,
    ):
        self._store = state_store or RuntimeStateStore()
        self._freeze = freeze_switch or FreezeSwitch()
        self._initial_equity = initial_equity
        self._fee_bps = fee_bps
        self._slippage_bps = slippage_bps

    def update(
        self,
        symbol: str,
        target_weight: float,
        current_price: float,
        trade_date: pd.Timestamp,
        daily_return: float = 0.0,
    ) -> PaperSimResult:
        """
        执行一次 paper_sim 更新

        Parameters
        ----------
        symbol : 标的代码
        target_weight : 目标仓位权重 [0, 1]
        current_price : 当前价格
        trade_date : 交易日期
        daily_return : 当日收益率（用于更新未调仓时的权益变化）

        Returns
        -------
        PaperSimResult : 本次更新结果
        """
        # 检查冻结
        if self._freeze.is_frozen:
            logger.warning(f"PaperSim: frozen ({self._freeze.state.freeze_reason}), skipping rebalance")
            return PaperSimResult()

        # 加载当前状态
        state = self._store.load()
        equity_before = state.equity if state.equity > 0 else self._initial_equity

        # 先更新持仓市值（基于当前价格）
        unrealized_pnl = 0.0
        for pos in state.paper_positions:
            if pos["symbol"] == symbol:
                old_price = pos.get("current_price", pos["entry_price"])
                pos["current_price"] = current_price
                pos["unrealized_pnl"] = (current_price - pos["entry_price"]) * pos["shares"]
                unrealized_pnl = pos["unrealized_pnl"]

        # 更新权益（持仓收益）
        position_value = sum(
            p["current_price"] * p["shares"]
            for p in state.paper_positions
            if p["direction"] == "long"
        )
        cash = equity_before - sum(
            p["entry_price"] * p["shares"]
            for p in state.paper_positions
            if p["direction"] == "long"
        )
        equity_after = cash + position_value

        # 日内亏损检查
        daily_pnl = equity_after - equity_before
        if equity_before > 0 and daily_pnl < 0:
            if self._freeze.check_freeze_daily_loss(daily_pnl, equity_before, MAX_DAILY_LOSS_PCT):
                logger.warning(f"PaperSim: daily loss triggered freeze, pnl={daily_pnl:.2f}")
                return PaperSimResult(equity_before=equity_before, equity_after=equity_after)

        # 计算当前仓位权重
        current_weight = position_value / equity_after if equity_after > 0 else 0.0

        # 计算目标股数
        target_shares = int(np.floor(target_weight * equity_after / current_price)) if current_price > 0 else 0
        current_shares = sum(
            p["shares"] for p in state.paper_positions if p["symbol"] == symbol and p["direction"] == "long"
        )
        delta_shares = target_shares - current_shares

        result = PaperSimResult(
            equity_before=equity_before,
            equity_after=equity_after,
            daily_return=(equity_after - equity_before) / equity_before if equity_before > 0 else 0.0,
            current_weight=current_weight,
            target_weight=target_weight,
            positions=[PaperPosition.from_dict(p) for p in state.paper_positions],
        )

        # 调仓（delta > 1 股才执行，避免频繁微调）
        if abs(delta_shares) > 1:
            result.was_rebalanced = True
            record = self._execute_rebalance(
                symbol=symbol,
                delta_shares=delta_shares,
                price=current_price,
                target_weight=target_weight,
                previous_weight=current_weight,
                trade_date=trade_date,
                state=state,
            )
            result.rebalance_records.append(record)

            # 更新权益（扣除手续费和滑点）
            total_cost = record.fee + record.slippage_cost
            equity_after -= total_cost
            result.equity_after = equity_after
            result.daily_return = (equity_after - equity_before) / equity_before if equity_before > 0 else 0.0

        # 持久化
        state.equity = equity_after
        state.latest_target_weight = target_weight
        state.last_successful_run_at = trade_date.isoformat()
        state.paper_positions = [p.to_dict() if isinstance(p, PaperPosition) else p for p in state.paper_positions]
        self._store.save(state)
        self._store.append_equity(
            date=trade_date,
            equity=equity_after,
            daily_return=result.daily_return,
            target_weight=target_weight,
        )

        result.positions = [PaperPosition.from_dict(p) for p in state.paper_positions]
        return result

    def _execute_rebalance(
        self,
        symbol: str,
        delta_shares: int,
        price: float,
        target_weight: float,
        previous_weight: float,
        trade_date: pd.Timestamp,
        state: RuntimeState,
    ) -> RebalanceRecord:
        """执行模拟调仓"""
        direction = "buy" if delta_shares > 0 else "sell"
        trade_value = abs(delta_shares) * price

        # 手续费
        fee = trade_value * self._fee_bps / 10000

        # 滑点成本
        slippage_cost = trade_value * self._slippage_bps / 10000

        # 更新持仓
        existing_pos = None
        for p in state.paper_positions:
            if p["symbol"] == symbol and p["direction"] == "long":
                existing_pos = p
                break

        if existing_pos:
            existing_pos["shares"] += delta_shares
            existing_pos["current_price"] = price
            existing_pos["unrealized_pnl"] = (price - existing_pos["entry_price"]) * existing_pos["shares"]
            if existing_pos["shares"] <= 0:
                state.paper_positions.remove(existing_pos)
        elif delta_shares > 0:
            state.paper_positions.append(
                PaperPosition(
                    symbol=symbol,
                    direction="long",
                    shares=delta_shares,
                    entry_price=price,
                    entry_date=trade_date.isoformat(),
                    current_price=price,
                ).to_dict()
            )

        record = RebalanceRecord(
            date=trade_date,
            symbol=symbol,
            direction=direction,
            shares_delta=abs(delta_shares),
            price=price,
            fee=fee,
            slippage_cost=slippage_cost,
            target_weight=target_weight,
            previous_weight=previous_weight,
        )

        logger.info(
            f"PaperSim rebalance: {direction} {abs(delta_shares)} shares @ {price:.2f}, "
            f"fee={fee:.2f}, slippage={slippage_cost:.2f}, "
            f"weight: {previous_weight:.2%} → {target_weight:.2%}"
        )

        return record
