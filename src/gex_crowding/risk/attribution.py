"""
风控归因分析模块 — 逐层剥离分析

对同一组信号，分别运行 5 种配置：
  ① Raw signal（无风控，固定仓位）
  ② + Vol targeting only
  ③ + Kelly guardrail
  ④ + Heat cap
  ⑤ + Circuit breaker（全开）

每层输出：
  年化收益、Sharpe、MaxDD、Calmar、年换手率、交易笔数

归因表：
  对比相邻配置的差异值，明确每层风控对收益、回撤、换手的边际贡献。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import pandas as pd
from loguru import logger

from gex_crowding.backtest.engine import BacktestEngine, BacktestSignalInput
from gex_crowding.backtest.metrics import compute_performance_metrics
from gex_crowding.risk.drawdown_control import DrawdownController
from gex_crowding.risk.enhanced_engine import RiskManagedBacktestEngine
from gex_crowding.risk.portfolio_heat import PortfolioHeatManager
from gex_crowding.risk.position_sizing import KellySizer, VolTargetSizer
from gex_crowding.risk.stop_loss import RegimeAwareStopManager


@dataclass
class AttributionLayer:
    """归因层结果"""
    layer_name: str
    config_description: str
    annual_return: float
    sharpe_ratio: float
    max_drawdown: float
    calmar_ratio: float
    annual_turnover: float
    total_trades: int


class RiskAttributionAnalyzer:
    """
    风控归因分析器
    
    逐层剥离分析：
      ① Raw signal（无风控）
      ② + Vol targeting only
      ③ + Kelly guardrail
      ④ + Heat cap
      ⑤ + Circuit breaker（全开）
    """
    
    def __init__(self):
        pass
    
    def run_attribution(
        self,
        si: BacktestSignalInput,
        regime_state: Optional[pd.Series] = None,
        neg_gex_streak: Optional[pd.Series] = None,
        realized_vol: Optional[pd.Series] = None,
        atr: Optional[pd.Series] = None,
    ) -> list[AttributionLayer]:
        """
        运行 5 层归因分析
        
        Returns
        -------
        list[AttributionLayer] : 5 层结果
        """
        layers = []
        
        # ① Raw signal（无风控，固定仓位 = 1.0）
        logger.info("[Attribution] Layer 1: Raw signal (no risk management)")
        base_engine = BacktestEngine()
        base_result = base_engine.run(si)
        base_perf = compute_performance_metrics(base_result)
        layers.append(AttributionLayer(
            layer_name="Raw Signal",
            config_description="固定仓位=1.0，无风控",
            annual_return=base_perf["annual_return"],
            sharpe_ratio=base_perf["sharpe_ratio"],
            max_drawdown=base_perf["max_drawdown"],
            calmar_ratio=base_perf["calmar_ratio"],
            annual_turnover=0.0,  # 固定仓位无换手
            total_trades=base_perf["total_trades"],
        ))
        
        # ② + Vol targeting only
        logger.info("[Attribution] Layer 2: + Vol targeting only")
        engine_vol = RiskManagedBacktestEngine(
            vol_sizer=VolTargetSizer(),
            kelly_sizer=KellySizer(),
            stop_manager=RegimeAwareStopManager(),
            drawdown_controller=DrawdownController(),
            heat_manager=PortfolioHeatManager(),
            enable_kelly=False,  # 禁用 Kelly
            enable_heat=False,   # 禁用热度
            enable_circuit_breaker=False,  # 禁用熔断
        )
        result_vol = engine_vol.run(si, regime_state, neg_gex_streak, realized_vol, atr)
        perf_vol = compute_performance_metrics(result_vol.base_result)
        layers.append(AttributionLayer(
            layer_name="+ Vol Targeting",
            config_description="仅 VolTargetSizer，其他风控关闭",
            annual_return=perf_vol["annual_return"],
            sharpe_ratio=perf_vol["sharpe_ratio"],
            max_drawdown=perf_vol["max_drawdown"],
            calmar_ratio=perf_vol["calmar_ratio"],
            annual_turnover=result_vol.turnover_stats.get("annual_turnover", 0),
            total_trades=perf_vol["total_trades"],
        ))
        
        # ③ + Kelly guardrail
        logger.info("[Attribution] Layer 3: + Kelly guardrail")
        engine_kelly = RiskManagedBacktestEngine(
            vol_sizer=VolTargetSizer(),
            kelly_sizer=KellySizer(),
            stop_manager=RegimeAwareStopManager(),
            drawdown_controller=DrawdownController(),
            heat_manager=PortfolioHeatManager(),
            enable_kelly=True,   # 启用 Kelly
            enable_heat=False,
            enable_circuit_breaker=False,
        )
        result_kelly = engine_kelly.run(si, regime_state, neg_gex_streak, realized_vol, atr)
        perf_kelly = compute_performance_metrics(result_kelly.base_result)
        layers.append(AttributionLayer(
            layer_name="+ Kelly Guardrail",
            config_description="VolTarget + Kelly（双重保守）",
            annual_return=perf_kelly["annual_return"],
            sharpe_ratio=perf_kelly["sharpe_ratio"],
            max_drawdown=perf_kelly["max_drawdown"],
            calmar_ratio=perf_kelly["calmar_ratio"],
            annual_turnover=result_kelly.turnover_stats.get("annual_turnover", 0),
            total_trades=perf_kelly["total_trades"],
        ))
        
        # ④ + Heat cap
        logger.info("[Attribution] Layer 4: + Heat cap")
        engine_heat = RiskManagedBacktestEngine(
            vol_sizer=VolTargetSizer(),
            kelly_sizer=KellySizer(),
            stop_manager=RegimeAwareStopManager(),
            drawdown_controller=DrawdownController(),
            heat_manager=PortfolioHeatManager(),
            enable_kelly=True,
            enable_heat=True,    # 启用热度
            enable_circuit_breaker=False,
        )
        result_heat = engine_heat.run(si, regime_state, neg_gex_streak, realized_vol, atr)
        perf_heat = compute_performance_metrics(result_heat.base_result)
        layers.append(AttributionLayer(
            layer_name="+ Heat Cap",
            config_description="VolTarget + Kelly + PortfolioHeat",
            annual_return=perf_heat["annual_return"],
            sharpe_ratio=perf_heat["sharpe_ratio"],
            max_drawdown=perf_heat["max_drawdown"],
            calmar_ratio=perf_heat["calmar_ratio"],
            annual_turnover=result_heat.turnover_stats.get("annual_turnover", 0),
            total_trades=perf_heat["total_trades"],
        ))
        
        # ⑤ + Circuit breaker（全开）
        logger.info("[Attribution] Layer 5: + Circuit breaker (all enabled)")
        engine_full = RiskManagedBacktestEngine(
            vol_sizer=VolTargetSizer(),
            kelly_sizer=KellySizer(),
            stop_manager=RegimeAwareStopManager(),
            drawdown_controller=DrawdownController(),
            heat_manager=PortfolioHeatManager(),
            enable_kelly=True,
            enable_heat=True,
            enable_circuit_breaker=True,  # 启用熔断
        )
        result_full = engine_full.run(si, regime_state, neg_gex_streak, realized_vol, atr)
        perf_full = compute_performance_metrics(result_full.base_result)
        layers.append(AttributionLayer(
            layer_name="+ Circuit Breaker",
            config_description="全风控开启（VolTarget + Kelly + Heat + CB）",
            annual_return=perf_full["annual_return"],
            sharpe_ratio=perf_full["sharpe_ratio"],
            max_drawdown=perf_full["max_drawdown"],
            calmar_ratio=perf_full["calmar_ratio"],
            annual_turnover=result_full.turnover_stats.get("annual_turnover", 0),
            total_trades=perf_full["total_trades"],
        ))
        
        return layers
    
    def format_attribution_table(self, layers: list[AttributionLayer]) -> str:
        """格式化为 Markdown 归因对比表"""
        lines = [
            "",
            "=" * 100,
            "  风控归因分析表",
            "=" * 100,
            f"  {'层级':<22s} {'年化收益':>10s} {'夏普':>8s} {'最大回撤':>10s} "
            f"{'Calmar':>8s} {'年换手':>10s} {'交易数':>8s}",
            "-" * 100,
        ]
        
        for i, layer in enumerate(layers):
            lines.append(
                f"  {layer.layer_name:<22s} "
                f"{layer.annual_return:>9.2%} "
                f"{layer.sharpe_ratio:>8.3f} "
                f"{layer.max_drawdown:>9.2%} "
                f"{layer.calmar_ratio:>8.3f} "
                f"{layer.annual_turnover:>9.2f} "
                f"{layer.total_trades:>7d}"
            )
            
            # 添加边际贡献说明
            if i > 0:
                prev = layers[i - 1]
                delta_ret = layer.annual_return - prev.annual_return
                delta_dd = layer.max_drawdown - prev.max_drawdown
                delta_turnover = layer.annual_turnover - prev.annual_turnover
                
                lines.append(
                    f"    └─ 边际贡献: Δ收益={delta_ret:+.2%}, Δ回撤={delta_dd:+.2%}, "
                    f"Δ换手={delta_turnover:+.2f}"
                )
        
        lines.append("=" * 100)
        output = "\n".join(lines)
        logger.info("\n" + output)
        return output
