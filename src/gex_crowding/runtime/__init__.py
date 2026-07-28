"""运行化子包 — 阶段四核心模块"""

from gex_crowding.runtime.audit import RuntimeAuditLogger
from gex_crowding.runtime.crash_recovery import CrashRecovery, RecoveryResult
from gex_crowding.runtime.event_schema import AuditEvent, EventType, Severity, make_event
from gex_crowding.runtime.freeze_switch import FreezeReason, FreezeState, FreezeSwitch
from gex_crowding.runtime.live_pipeline import LiveSignalPipeline, SignalDecision
from gex_crowding.runtime.mode_manager import ModeState, RuntimeMode, RuntimeModeManager
from gex_crowding.runtime.paper_simulator import PaperSimulationRunner, PaperSimResult, RebalanceRecord
from gex_crowding.runtime.parity_check import FeatureParityChecker, ParityResult
from gex_crowding.runtime.pit_guard import PITCheckResult, PITGuard
from gex_crowding.runtime.reconciliation import ReconciliationResult, RuntimeReconciler
from gex_crowding.runtime.resilience import FailureRecord, ResilienceManager
from gex_crowding.runtime.session_calendar import SessionCalendar, SessionInfo
from gex_crowding.runtime.shadow_runner import ShadowRunner, ShadowSnapshot
from gex_crowding.runtime.state_store import PaperPosition, RuntimeState, RuntimeStateStore

__all__ = [
    # 事件结构
    "AuditEvent", "EventType", "Severity", "make_event",
    # 审计
    "RuntimeAuditLogger",
    # 冻结
    "FreezeSwitch", "FreezeState", "FreezeReason",
    # 模式管理
    "RuntimeModeManager", "RuntimeMode", "ModeState",
    # 状态存储
    "RuntimeStateStore", "RuntimeState", "PaperPosition",
    # 日历
    "SessionCalendar", "SessionInfo",
    # PaperSim
    "PaperSimulationRunner", "PaperSimResult", "RebalanceRecord",
    # 影子轨道
    "ShadowRunner", "ShadowSnapshot",
    # 对账
    "RuntimeReconciler", "ReconciliationResult",
    # 崩溃恢复
    "CrashRecovery", "RecoveryResult",
    # PIT 守卫
    "PITGuard", "PITCheckResult",
    # 一致性检查
    "FeatureParityChecker", "ParityResult",
    # 信号管道
    "LiveSignalPipeline", "SignalDecision",
    # 弹性管理
    "ResilienceManager", "FailureRecord",
]
