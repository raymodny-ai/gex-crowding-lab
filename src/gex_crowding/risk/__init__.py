"""风险管理子包"""

from gex_crowding.risk.attribution import RiskAttributionAnalyzer
from gex_crowding.risk.data_contracts import PITViolationError, RiskInputSnapshot
from gex_crowding.risk.drawdown_control import (
    CircuitBreakerEvent,
    DrawdownController,
    DrawdownState,
)
from gex_crowding.risk.enhanced_engine import (
    RiskAction,
    RiskManagedBacktestEngine,
    RiskManagedResult,
)
from gex_crowding.risk.portfolio_heat import HeatCheckResult, PortfolioHeatManager
from gex_crowding.risk.position_sizing import (
    KellySizer,
    PositionSizingResult,
    VolTargetSizer,
    compute_combined_weight,
)
from gex_crowding.risk.stop_loss import RegimeAwareStopManager, StopLossResult
from gex_crowding.risk.stress_test import (
    OOSValidationResult,
    RiskStressTester,
    StressTestResult,
)

__all__ = [
    # 数据契约
    "RiskInputSnapshot",
    "PITViolationError",
    # 仓位管理
    "VolTargetSizer",
    "KellySizer",
    "PositionSizingResult",
    "compute_combined_weight",
    # 止损管理
    "RegimeAwareStopManager",
    "StopLossResult",
    # 回撤控制
    "DrawdownController",
    "DrawdownState",
    "CircuitBreakerEvent",
    # 组合热度
    "PortfolioHeatManager",
    "HeatCheckResult",
    # 增强引擎
    "RiskManagedBacktestEngine",
    "RiskManagedResult",
    "RiskAction",
    # 归因分析
    "RiskAttributionAnalyzer",
    # 压力测试
    "RiskStressTester",
    "StressTestResult",
    "OOSValidationResult",
]
