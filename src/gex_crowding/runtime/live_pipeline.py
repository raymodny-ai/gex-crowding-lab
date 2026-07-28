"""
端到端信号运行管道 — LiveSignalPipeline

执行流程（每日 17:00 ET 触发）：
  ① 拉取/读取当日 GEX 数据
  ② 拉取 PCR / NAAIM / AAII
  ③ 更新 crowding score
  ④ Gamma Flip 判定
  ⑤ 二维信号矩阵生成
  ⑥ 风控仓位计算
  ⑦ PIT/新鲜度/质量校验
  ⑧ 输出 SignalDecision
  ⑨ 若为 paper_sim，交给 PaperSimulationRunner
  ⑩ 推送通知与落审计日志
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Optional

import numpy as np
import pandas as pd
from loguru import logger

from gex_crowding.config import (
    DEFAULT_SYMBOLS,
    SIGNAL_FREEZE_AFTER_FAILURE,
    VOL_TARGET_ANNUAL,
)
from gex_crowding.runtime.audit import RuntimeAuditLogger
from gex_crowding.runtime.event_schema import EventType, Severity
from gex_crowding.runtime.freeze_switch import FreezeReason, FreezeSwitch
from gex_crowding.runtime.mode_manager import RuntimeMode, RuntimeModeManager
from gex_crowding.runtime.paper_simulator import PaperSimulationRunner
from gex_crowding.runtime.pit_guard import PITCheckResult, PITGuard
from gex_crowding.runtime.resilience import ResilienceManager
from gex_crowding.runtime.shadow_runner import ShadowRunner
from gex_crowding.runtime.state_store import RuntimeStateStore


@dataclass
class SignalDecision:
    """信号决策输出"""
    date: pd.Timestamp
    regime_state: str  # positive / negative / neutral
    crowding_score: float
    signal_direction: str  # SHORT_SIGNAL / LONG_SIGNAL / VOLATILITY_ONLY / MEAN_REVERSION / NEUTRAL
    target_weight: float
    neg_gex_streak: int
    gamma_flip: bool
    freeze_triggered: bool = False
    pit_passed: bool = True
    mode: str = "signal_only"
    paper_rebalanced: bool = False
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "date": self.date.isoformat(),
            "regime_state": self.regime_state,
            "crowding_score": self.crowding_score,
            "signal_direction": self.signal_direction,
            "target_weight": self.target_weight,
            "neg_gex_streak": self.neg_gex_streak,
            "gamma_flip": self.gamma_flip,
            "freeze_triggered": self.freeze_triggered,
            "pit_passed": self.pit_passed,
            "mode": self.mode,
            "paper_rebalanced": self.paper_rebalanced,
            "details": self.details,
        }


class LiveSignalPipeline:
    """
    端到端信号运行管道

    整合数据管道、信号生成、风控计算、PIT 校验、模式管理和审计日志。
    """

    def __init__(
        self,
        state_store: Optional[RuntimeStateStore] = None,
        mode_manager: Optional[RuntimeModeManager] = None,
        freeze_switch: Optional[FreezeSwitch] = None,
        pit_guard: Optional[PITGuard] = None,
        audit_logger: Optional[RuntimeAuditLogger] = None,
        paper_simulator: Optional[PaperSimulationRunner] = None,
        shadow_runner: Optional[ShadowRunner] = None,
        resilience_manager: Optional[ResilienceManager] = None,
    ):
        self._store = state_store or RuntimeStateStore()
        self._mode = mode_manager or RuntimeModeManager()
        self._freeze = freeze_switch or FreezeSwitch()
        self._pit = pit_guard or PITGuard()
        self._audit = audit_logger or RuntimeAuditLogger()
        self._paper = paper_simulator or PaperSimulationRunner(
            state_store=self._store,
            freeze_switch=self._freeze,
        )
        self._shadow = shadow_runner or ShadowRunner()
        self._resilience = resilience_manager or ResilienceManager(freeze_switch=self._freeze)

    def run(
        self,
        symbols: list[str] | None = None,
        trade_date: Optional[date] = None,
    ) -> SignalDecision:
        """
        执行一次完整的信号管道运行

        Parameters
        ----------
        symbols : 标的列表
        trade_date : 交易日期（默认今天）

        Returns
        -------
        SignalDecision
        """
        symbols = symbols or DEFAULT_SYMBOLS
        if trade_date is None:
            trade_date = date.today()

        run_id = self._audit.run_id
        ts = pd.Timestamp(trade_date)

        # ① 管道启动
        self._audit.log(EventType.PIPELINE_STARTED, symbol_scope=",".join(symbols), payload={
            "trade_date": str(trade_date),
            "mode": self._mode.mode.value,
        })

        # 检查冻结状态
        if self._freeze.is_frozen:
            logger.warning(f"Pipeline: system is frozen ({self._freeze.state.freeze_reason}), returning empty signal")
            return SignalDecision(
                date=ts,
                regime_state="unknown",
                crowding_score=0.0,
                signal_direction="NEUTRAL",
                target_weight=0.0,
                neg_gex_streak=0,
                gamma_flip=False,
                freeze_triggered=True,
                mode=self._mode.mode.value,
            )

        try:
            decision = self._execute_pipeline(symbols, trade_date, ts, run_id)

            # 记录成功运行
            state = self._store.load()
            state.latest_signal = decision.to_dict()
            state.run_count += 1
            state.last_successful_run_at = ts.isoformat()
            self._store.save(state)

            self._mode.record_successful_run()
            self._resilience.record_success("pipeline")

            # 审计日志
            self._audit.log(EventType.SIGNAL_GENERATED, symbol_scope=",".join(symbols), payload=decision.to_dict())

            return decision

        except Exception as e:
            logger.error(f"Pipeline failed: {e}")
            self._resilience.record_failure("pipeline", e, auto_freeze=SIGNAL_FREEZE_AFTER_FAILURE)
            self._audit.log(
                EventType.PIPELINE_FAILED,
                severity=Severity.ERROR,
                payload={"error": str(e), "trade_date": str(trade_date)},
            )
            return SignalDecision(
                date=ts,
                regime_state="error",
                crowding_score=0.0,
                signal_direction="NEUTRAL",
                target_weight=0.0,
                neg_gex_streak=0,
                gamma_flip=False,
                freeze_triggered=self._freeze.is_frozen,
                mode=self._mode.mode.value,
                details={"error": str(e)},
            )

    def _execute_pipeline(
        self,
        symbols: list[str],
        trade_date: date,
        ts: pd.Timestamp,
        run_id: str,
    ) -> SignalDecision:
        """执行管道核心逻辑"""
        from gex_crowding.storage import DataStore

        store = DataStore()

        # ② 读取 GEX 和情绪数据
        gex_data = {}
        for symbol in symbols:
            gex_df = store.read_gex_daily(symbol=symbol)
            if not gex_df.empty:
                gex_data[symbol] = gex_df

        sentiment_df = store.read_sentiment()

        # 审计：数据加载
        self._audit.log(EventType.DATA_LOADED, payload={
            "gex_symbols": list(gex_data.keys()),
            "gex_rows": sum(len(v) for v in gex_data.values()),
            "sentiment_rows": len(sentiment_df),
        })

        # ③ 提取最新数据
        primary_symbol = symbols[0]
        gex_df = gex_data.get(primary_symbol, pd.DataFrame())

        if gex_df.empty:
            raise ValueError(f"No GEX data for {primary_symbol}")

        # 获取最新行
        gex_df["trade_date"] = pd.to_datetime(gex_df["trade_date"])
        latest_gex = gex_df.iloc[-1]
        latest_date = pd.Timestamp(latest_gex["trade_date"])

        regime_state = latest_gex.get("gamma_regime", "neutral")
        net_gex = latest_gex.get("net_gex", 0.0)
        zero_gamma_flip = latest_gex.get("zero_gamma_flip", 0.0)

        # 计算 neg_gex_streak
        neg_streak = 0
        if "gamma_regime" in gex_df.columns:
            for i in range(len(gex_df) - 1, -1, -1):
                if gex_df.iloc[i].get("gamma_regime") == "negative":
                    neg_streak += 1
                else:
                    break

        gamma_flip = regime_state == "negative" and neg_streak <= 2

        # ④ 获取 crowding score
        crowding_score = 50.0  # 默认中性
        if not sentiment_df.empty:
            sentiment_df["trade_date"] = pd.to_datetime(sentiment_df["trade_date"])
            latest_sent = sentiment_df.iloc[-1]
            cs = latest_sent.get("crowding_score")
            if cs is not None and pd.notna(cs):
                crowding_score = float(cs)

        # ⑤ 信号矩阵判定（复用 SignalMatrix 逻辑）
        signal_direction = self._determine_signal(
            regime_state, crowding_score, gamma_flip, neg_streak
        )

        # ⑥ 风控仓位计算
        target_weight = self._compute_target_weight(
            regime_state=regime_state,
            signal_direction=signal_direction,
            neg_gex_streak=neg_streak,
            gex_df=gex_df,
        )

        # ⑦ PIT 校验
        pit_result = self._run_pit_check(latest_date, gex_df, sentiment_df)

        if not pit_result.passed:
            self._audit.log(
                EventType.PIT_VALIDATED,
                severity=Severity.WARNING,
                payload=pit_result.to_dict(),
            )
            # PIT 失败 → 检查是否应触发冻结
            frozen = self._freeze.check_freeze_pit_failure(pit_passed=False, threshold=1)
            if frozen:
                self._audit.log(
                    EventType.FREEZE_TRIGGERED,
                    severity=Severity.CRITICAL,
                    payload={"reason": "pit_failure", "issues": pit_result.issues},
                )
            self._resilience.record_failure("pit_guard", f"PIT failed: {pit_result.issues}")
        else:
            self._audit.log(EventType.PIT_VALIDATED, payload=pit_result.to_dict())

        # ⑧ 信号决策
        decision = SignalDecision(
            date=latest_date,
            regime_state=regime_state,
            crowding_score=crowding_score,
            signal_direction=signal_direction,
            target_weight=target_weight,
            neg_gex_streak=neg_streak,
            gamma_flip=gamma_flip,
            freeze_triggered=self._freeze.is_frozen,
            pit_passed=pit_result.passed,
            mode=self._mode.mode.value,
            details={
                "net_gex": net_gex,
                "zero_gamma_flip": zero_gamma_flip,
                "data_age": pit_result.data_age_hours,
            },
        )

        # ⑨ 影子轨道记录（总是记录）
        self._shadow.record(
            date=latest_date,
            regime_state=regime_state,
            crowding_score=crowding_score,
            signal_direction=signal_direction,
            target_weight=target_weight,
            price=float(latest_gex.get("spot_price", 0)),
        )

        # ⑩ paper_sim 模式处理
        if self._mode.should_run_paper_sim() and pit_result.passed and not self._freeze.is_frozen:
            price = float(latest_gex.get("spot_price", 0))
            if price > 0:
                sim_result = self._paper.update(
                    symbol=primary_symbol,
                    target_weight=target_weight,
                    current_price=price,
                    trade_date=latest_date,
                )
                decision.paper_rebalanced = sim_result.was_rebalanced
                if sim_result.was_rebalanced:
                    self._audit.log(EventType.PAPER_REBALANCED, payload={
                        "rebalance_records": [r.to_dict() for r in sim_result.rebalance_records],
                        "equity_after": sim_result.equity_after,
                    })

        return decision

    def _determine_signal(
        self,
        regime_state: str,
        crowding_score: float,
        gamma_flip: bool,
        neg_gex_streak: int,
    ) -> str:
        """根据 GEX regime 和 crowding score 确定信号方向"""
        from gex_crowding.config import CROWDING_HIGH_THRESHOLD, CROWDING_LOW_THRESHOLD

        if regime_state == "positive":
            return "MEAN_REVERSION"

        if regime_state == "negative":
            if crowding_score > CROWDING_HIGH_THRESHOLD:
                return "SHORT_SIGNAL"
            elif crowding_score < CROWDING_LOW_THRESHOLD:
                return "LONG_SIGNAL"
            else:
                return "VOLATILITY_ONLY"

        return "NEUTRAL"

    def _compute_target_weight(
        self,
        regime_state: str,
        signal_direction: str,
        neg_gex_streak: int,
        gex_df: pd.DataFrame,
    ) -> float:
        """计算目标仓位权重"""
        from gex_crowding.risk.position_sizing import VolTargetSizer

        if signal_direction in ("NEUTRAL", "VOLATILITY_ONLY"):
            return 0.0

        # 使用 VolTargetSizer 计算基础权重
        sizer = VolTargetSizer()

        # 计算 realized vol（使用 GEX 日收益率）
        if "spot_price" in gex_df.columns and len(gex_df) > 20:
            prices = gex_df["spot_price"].astype(float).values
            returns = np.diff(np.log(prices))
            rv = np.std(returns[-20:]) * np.sqrt(252) if len(returns) >= 20 else VOL_TARGET_ANNUAL
        else:
            rv = VOL_TARGET_ANNUAL

        weight = sizer.get_weight(
            realized_vol=rv,
            regime_state=regime_state,
        )

        # 负 Gamma 环境降权
        if regime_state == "negative":
            weight *= 0.7

        return round(min(max(weight, 0.0), 1.0), 4)

    def _run_pit_check(
        self,
        decision_time: pd.Timestamp,
        gex_df: pd.DataFrame,
        sentiment_df: pd.DataFrame,
    ) -> PITCheckResult:
        """运行 PIT 校验"""
        data = {}

        # GEX 数据时间戳
        if not gex_df.empty:
            gex_date = pd.to_datetime(gex_df.iloc[-1]["trade_date"])
            data["gex"] = {"value": "latest", "available_at": gex_date}

        # 情绪数据时间戳
        if not sentiment_df.empty:
            sent_date = pd.to_datetime(sentiment_df.iloc[-1]["trade_date"])
            data["sentiment"] = {"value": "latest", "available_at": sent_date}

        return self._pit.check(
            data=data,
            decision_time=decision_time,
            required_fields=["gex", "sentiment"],
        )
