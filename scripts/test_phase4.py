"""
阶段四测试脚本 — 三层测试体系

单元测试：
  ① PITGuard 校验
  ② FeatureParityChecker 一致性
  ③ RuntimeStateStore 读写
  ④ FreezeSwitch 状态切换
  ⑤ NotificationManager mock

集成测试：
  ⑥ LiveSignalPipeline 端到端（需有数据）
  ⑦ paper_sim 更新组合状态
  ⑧ 报告生成
  ⑨ 崩溃恢复

异常测试：
  ⑩ 数据陈旧
  ⑪ PIT 失败
  ⑫ 状态损坏
  ⑬ freeze 后禁止继续调仓
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

# 将项目根目录加入 path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))


# ══════════════════════════════════════════════════════════════
# 辅助工具
# ══════════════════════════════════════════════════════════════

def make_temp_dir():
    """创建临时目录"""
    return Path(tempfile.mkdtemp(prefix="p4test_"))


def cleanup_temp_dir(path: Path):
    """清理临时目录"""
    import shutil
    if path.exists():
        shutil.rmtree(path, ignore_errors=True)


passed = 0
failed = 0


def run_test(name, func):
    global passed, failed
    try:
        func()
        passed += 1
        print(f"  [PASS] {name}")
    except Exception as e:
        failed += 1
        print(f"  [FAIL] {name}: {e}")


# ══════════════════════════════════════════════════════════════
# 单元测试
# ══════════════════════════════════════════════════════════════

def test_pit_guard_basic():
    """① PITGuard 基本校验"""
    from gex_crowding.runtime.pit_guard import PITGuard

    guard = PITGuard(max_stale_hours=48)
    now = pd.Timestamp.now(tz="UTC")

    # 合法数据
    data = {
        "gex": {"value": 100.0, "available_at": now - pd.Timedelta(hours=2)},
        "sentiment": {"value": 50.0, "available_at": now - pd.Timedelta(hours=24)},
    }
    result = guard.check(data, decision_time=now, required_fields=["gex", "sentiment"])
    assert result.passed, f"Should pass but got issues: {result.issues}"

    # 未来数据
    data_future = {
        "gex": {"value": 100.0, "available_at": now + pd.Timedelta(hours=1)},
    }
    result2 = guard.check(data_future, decision_time=now)
    assert not result2.passed, "Should fail with future data"

    # 缺失字段
    data_missing = {"gex": None}
    result3 = guard.check(data_missing, decision_time=now, required_fields=["gex", "sentiment"])
    assert not result3.passed, "Should fail with missing field"


def test_pit_guard_stale_data():
    """⑩ 数据陈旧检测"""
    from gex_crowding.runtime.pit_guard import PITGuard

    guard = PITGuard(max_stale_hours=48)
    now = pd.Timestamp.now(tz="UTC")

    # 超龄数据
    data = {
        "gex": {"value": 100.0, "available_at": now - pd.Timedelta(hours=72)},
    }
    result = guard.check(data, decision_time=now)
    assert not result.passed, "Should fail with stale data"
    assert any("STALE_DATA" in issue for issue in result.issues)


def test_pit_guard_no_timestamp():
    """⑪ PIT 失败（无时间戳）"""
    from gex_crowding.runtime.pit_guard import PITGuard

    guard = PITGuard(max_stale_hours=48)
    now = pd.Timestamp.now(tz="UTC")

    # 无 available_at
    data = {"gex": {"value": 100.0}}  # no available_at key
    result = guard.check(data, decision_time=now)
    assert not result.passed, "Should fail without timestamp"
    assert any("NO_TIMESTAMP" in issue for issue in result.issues)


def test_parity_checker():
    """② FeatureParityChecker 一致性"""
    from gex_crowding.runtime.parity_check import FeatureParityChecker

    checker = FeatureParityChecker()

    # 完全一致
    result = checker.check_single(
        {"regime_state": "negative", "crowding_score": 75.0, "target_weight": 0.5},
        {"regime_state": "negative", "crowding_score": 75.0, "target_weight": 0.5},
    )
    assert result.passed, "Should pass with identical signals"

    # 不一致
    result2 = checker.check_single(
        {"regime_state": "negative", "crowding_score": 75.0},
        {"regime_state": "positive", "crowding_score": 75.0},
    )
    assert not result2.passed, "Should fail with different regime"

    # DataFrame 对比
    dates = pd.date_range("2024-01-01", periods=5, freq="D")
    rt_df = pd.DataFrame({"date": dates, "regime_state": ["negative"]*5, "target_weight": [0.5]*5})
    bt_df = pd.DataFrame({"date": dates, "regime_state": ["negative"]*5, "target_weight": [0.5]*5})
    result3 = checker.check(rt_df, bt_df, key_columns=["regime_state", "target_weight"])
    assert result3.passed, "DataFrame parity should pass"


def test_state_store():
    """③ RuntimeStateStore 读写"""
    from gex_crowding.runtime.state_store import RuntimeStateStore, RuntimeState

    tmp = make_temp_dir()
    try:
        store = RuntimeStateStore(state_dir=tmp)

        # 初始状态
        state = store.load()
        assert state.equity == 100_000.0
        assert state.run_count == 0

        # 保存并加载
        state.equity = 95_000.0
        state.run_count = 5
        state.last_successful_run_at = "2026-07-28T17:00:00+00:00"
        store.save(state)

        loaded = store.load()
        assert loaded.equity == 95_000.0
        assert loaded.run_count == 5

        # 权益曲线
        store.append_equity(
            date=pd.Timestamp("2026-07-28"),
            equity=95_000.0,
            daily_return=-0.05,
            target_weight=0.5,
        )
        curve = store.load_equity_curve()
        assert len(curve) == 1
        assert curve.iloc[0]["equity"] == 95_000.0
    finally:
        cleanup_temp_dir(tmp)


def test_state_store_corruption():
    """⑫ 状态损坏处理"""
    from gex_crowding.runtime.state_store import RuntimeStateStore

    tmp = make_temp_dir()
    try:
        store = RuntimeStateStore(state_dir=tmp)

        # 写入损坏的 JSON
        state_file = store.state_file
        state_file.write_text("{invalid json!!!", encoding="utf-8")

        # 加载应返回初始状态
        state = store.load()
        assert state.equity == 100_000.0
        assert state.run_count == 0
    finally:
        cleanup_temp_dir(tmp)


def test_freeze_switch():
    """④ FreezeSwitch 状态切换"""
    from gex_crowding.runtime.freeze_switch import FreezeReason, FreezeSwitch

    fs = FreezeSwitch()
    assert not fs.is_frozen

    # 冻结
    state = fs.freeze(reason=FreezeReason.MANUAL, message="test freeze")
    assert fs.is_frozen
    assert state.freeze_reason == FreezeReason.MANUAL

    # 重复冻结被忽略
    state2 = fs.freeze(reason=FreezeReason.PIT_FAILURE)
    assert state2.freeze_reason == FreezeReason.MANUAL  # 保持原原因

    # 解冻
    state3 = fs.unfreeze(confirmation="yes")
    assert not fs.is_frozen

    # 无确认码解冻失败
    fs.freeze(reason=FreezeReason.STALE_DATA)
    state4 = fs.unfreeze(confirmation="")
    assert fs.is_frozen  # 仍然冻结


def test_freeze_after_pit_failure():
    """⑬ freeze 后禁止继续调仓"""
    from gex_crowding.runtime.freeze_switch import FreezeReason, FreezeSwitch
    from gex_crowding.runtime.paper_simulator import PaperSimulationRunner
    from gex_crowding.runtime.state_store import RuntimeStateStore

    tmp = make_temp_dir()
    try:
        store = RuntimeStateStore(state_dir=tmp)
        fs = FreezeSwitch()
        fs.freeze(reason=FreezeReason.PIT_FAILURE, message="PIT fail")

        sim = PaperSimulationRunner(state_store=store, freeze_switch=fs)
        result = sim.update(
            symbol="SPY",
            target_weight=0.5,
            current_price=500.0,
            trade_date=pd.Timestamp("2026-07-28"),
        )
        # 冻结状态下不应调仓
        assert not result.was_rebalanced
    finally:
        cleanup_temp_dir(tmp)


def test_freeze_daily_loss():
    """日内亏损触发冻结"""
    from gex_crowding.runtime.freeze_switch import FreezeReason, FreezeSwitch

    fs = FreezeSwitch()

    # 正常 PnL
    triggered = fs.check_freeze_daily_loss(-500, 100_000, max_loss_pct=0.03)
    assert not triggered, "0.5% loss should not trigger freeze at 3% threshold"

    # 超限 PnL
    triggered2 = fs.check_freeze_daily_loss(-4000, 100_000, max_loss_pct=0.03)
    assert triggered2, "4% loss should trigger freeze at 3% threshold"
    assert fs.is_frozen


def test_event_schema():
    """AuditEvent 序列化"""
    from gex_crowding.runtime.event_schema import AuditEvent, EventType, Severity, make_event

    event = make_event(
        event_type=EventType.SIGNAL_GENERATED,
        run_id="test-001",
        symbol_scope="SPY",
        payload={"direction": "LONG_SIGNAL", "weight": 0.5},
    )
    assert event.event_type == EventType.SIGNAL_GENERATED
    assert event.severity == Severity.INFO

    d = event.to_dict()
    assert d["event_type"] == "signal_generated"

    restored = AuditEvent.from_dict(d)
    assert restored.event_type == EventType.SIGNAL_GENERATED
    assert restored.run_id == "test-001"


def test_mode_manager():
    """RuntimeModeManager 模式切换"""
    from gex_crowding.runtime.mode_manager import RuntimeMode, RuntimeModeManager

    mm = RuntimeModeManager()
    assert mm.is_signal_only

    # signal_only → paper_sim 需要条件
    try:
        mm.switch_mode(RuntimeMode.PAPER_SIM, confirmation="")
        assert False, "Should raise without confirmation"
    except ValueError:
        pass

    # 稳定运行次数不够
    try:
        mm.switch_mode(RuntimeMode.PAPER_SIM, confirmation="yes")
        assert False, "Should raise without enough stable runs"
    except ValueError:
        pass

    # 记录足够运行次数
    for _ in range(10):
        mm.record_successful_run()

    mm.switch_mode(RuntimeMode.PAPER_SIM, confirmation="yes")
    assert mm.is_paper_sim


def test_notification_manager_mock():
    """⑤ NotificationManager（本地日志模式）"""
    from gex_crowding.monitoring.notifier import AlertLevel, NotificationManager

    # 不配置 Telegram/SMTP，只使用本地日志
    nm = NotificationManager(telegram_token="", smtp_host="")
    result = nm.send_alert(
        level=AlertLevel.WARNING,
        title="Test Alert",
        message="This is a test alert",
        tags=["test"],
    )
    assert result, "Should succeed with local log"

    # 限流测试
    result2 = nm.send_alert(
        level=AlertLevel.WARNING,
        title="Test Alert",
        message="Duplicate within cooldown",
        tags=["test"],
    )
    assert not result2, "Should be throttled"


def test_session_calendar():
    """SessionCalendar 交易日判断"""
    from gex_crowding.runtime.session_calendar import SessionCalendar
    from datetime import date

    cal = SessionCalendar()

    # 工作日是交易日
    monday = date(2026, 7, 27)
    assert cal.is_trading_day(monday), "Monday should be a trading day"

    # 周末不是交易日
    saturday = date(2026, 7, 25)
    assert not cal.is_trading_day(saturday), "Saturday should not be a trading day"

    # 下一个交易日
    friday = date(2026, 7, 24)
    next_td = cal.next_trading_day(friday)
    assert cal.is_trading_day(next_td)
    assert next_td > friday


def test_alert_rules():
    """告警规则定义"""
    from gex_crowding.monitoring.alert_rules import ALL_RULES, PIT_FAILURE_RULE, get_rule

    assert len(ALL_RULES) >= 6
    assert PIT_FAILURE_RULE.max_consecutive_failures == 1
    assert PIT_FAILURE_RULE.auto_freeze is True

    rule = get_rule("signal_failure")
    assert rule is not None
    assert rule.max_consecutive_failures == 2


# ══════════════════════════════════════════════════════════════
# 集成测试
# ══════════════════════════════════════════════════════════════

def test_paper_sim_basic():
    """⑦ paper_sim 更新组合状态"""
    from gex_crowding.runtime.freeze_switch import FreezeSwitch
    from gex_crowding.runtime.paper_simulator import PaperSimulationRunner
    from gex_crowding.runtime.state_store import RuntimeStateStore

    tmp = make_temp_dir()
    try:
        store = RuntimeStateStore(state_dir=tmp)
        fs = FreezeSwitch()
        sim = PaperSimulationRunner(state_store=store, freeze_switch=fs)

        # 第一次调仓
        result = sim.update(
            symbol="SPY",
            target_weight=0.5,
            current_price=500.0,
            trade_date=pd.Timestamp("2026-07-28"),
        )
        assert result.equity_after > 0
        assert result.target_weight == 0.5

        # 检查状态持久化
        state = store.load()
        assert state.latest_target_weight == 0.5
        assert len(state.paper_positions) > 0

        # 检查权益曲线
        curve = store.load_equity_curve()
        assert len(curve) == 1
    finally:
        cleanup_temp_dir(tmp)


def test_audit_logger():
    """审计日志器"""
    from gex_crowding.runtime.audit import RuntimeAuditLogger
    from gex_crowding.runtime.event_schema import EventType

    tmp = make_temp_dir()
    try:
        audit = RuntimeAuditLogger(log_dir=tmp, run_id="test-run")

        event1 = audit.log(EventType.PIPELINE_STARTED, symbol_scope="SPY", payload={"test": True})
        event2 = audit.log(EventType.SIGNAL_GENERATED, symbol_scope="SPY", payload={"direction": "LONG"})

        assert len(audit.events) == 2

        # 加载事件
        loaded = audit.load_events()
        assert len(loaded) == 2

        # 按类型过滤
        pipeline_events = audit.load_events(event_type=EventType.PIPELINE_STARTED)
        assert len(pipeline_events) == 1
    finally:
        cleanup_temp_dir(tmp)


def test_crash_recovery():
    """⑨ 崩溃恢复"""
    from gex_crowding.runtime.audit import RuntimeAuditLogger
    from gex_crowding.runtime.crash_recovery import CrashRecovery
    from gex_crowding.runtime.state_store import RuntimeState, RuntimeStateStore

    tmp = make_temp_dir()
    try:
        store = RuntimeStateStore(state_dir=tmp)
        audit = RuntimeAuditLogger(log_dir=tmp)

        # 无历史状态
        recovery = CrashRecovery(state_store=store, audit_logger=audit)
        result = recovery.recover()
        assert not result.recovered
        assert result.previous_run_was_clean

        # 有历史状态（正常退出）
        state = RuntimeState(equity=95_000, run_count=10, last_successful_run_at="2026-07-28T17:00:00")
        store.save(state)

        result2 = recovery.recover()
        assert result2.recovered
        assert result2.previous_run_was_clean
        assert result2.state_loaded

        # 有历史状态（可能崩溃）
        state2 = RuntimeState(equity=90_000, run_count=15, last_successful_run_at=None)
        store.save(state2)

        result3 = recovery.recover()
        assert result3.recovered
        assert not result3.previous_run_was_clean
    finally:
        cleanup_temp_dir(tmp)


def test_reconciliation():
    """运行时对账"""
    from gex_crowding.runtime.reconciliation import RuntimeReconciler
    from gex_crowding.runtime.state_store import RuntimeState, RuntimeStateStore

    tmp = make_temp_dir()
    try:
        store = RuntimeStateStore(state_dir=tmp)

        # 空状态对账
        recon = RuntimeReconciler(state_store=store)
        result = recon.reconcile()
        assert result.is_consistent  # 初始状态应一致

        # 有权益的对账
        state = RuntimeState(equity=95_000, run_count=5, last_successful_run_at="2026-07-28T17:00:00")
        store.save(state)
        store.append_equity(pd.Timestamp("2026-07-28"), 95_000, 0.0, 0.5)

        result2 = recon.reconcile()
        assert result2.is_consistent

        # 不一致的情况
        state2 = RuntimeState(equity=90_000, run_count=5)  # equity 与曲线不一致
        store.save(state2)
        result3 = recon.reconcile()
        assert not result3.is_consistent
        assert any("mismatch" in issue.lower() for issue in result3.issues)
    finally:
        cleanup_temp_dir(tmp)


def test_report_generation():
    """⑧ 报告生成"""
    from gex_crowding.monitoring.daily_report import DailyReportGenerator
    from gex_crowding.runtime.audit import RuntimeAuditLogger
    from gex_crowding.runtime.freeze_switch import FreezeSwitch
    from gex_crowding.runtime.state_store import RuntimeState, RuntimeStateStore

    tmp = make_temp_dir()
    try:
        store = RuntimeStateStore(state_dir=tmp)
        # 写入测试信号
        state = store.load()
        state.latest_signal = {
            "signal_direction": "LONG_SIGNAL",
            "regime_state": "negative",
            "crowding_score": 25.0,
            "target_weight": 0.6,
            "neg_gex_streak": 3,
            "gamma_flip": True,
            "pit_passed": True,
            "mode": "signal_only",
            "details": {"net_gex": -500000, "zero_gamma_flip": 520.5},
        }
        store.save(state)

        audit = RuntimeAuditLogger(log_dir=tmp)
        fs = FreezeSwitch()
        gen = DailyReportGenerator(
            state_store=store,
            freeze_switch=fs,
            audit_logger=audit,
            report_dir=tmp / "reports",
        )
        report = gen.generate()
        assert report.date != ""
        assert report.signal.get("signal_direction") == "LONG_SIGNAL"

        text = report.format_text()
        assert "LONG_SIGNAL" in text
    finally:
        cleanup_temp_dir(tmp)


def test_resilience_manager():
    """弹性管理器"""
    from gex_crowding.runtime.freeze_switch import FreezeSwitch
    from gex_crowding.runtime.resilience import ResilienceManager

    fs = FreezeSwitch()
    rm = ResilienceManager(freeze_switch=fs, max_consecutive_failures=2)

    # 第一次失败不冻结
    triggered = rm.record_failure("pipeline", "test error")
    assert not triggered
    assert not fs.is_frozen

    # 第二次失败触发冻结
    triggered2 = rm.record_failure("pipeline", "test error 2")
    assert triggered2
    assert fs.is_frozen

    # 恢复
    rm.record_success("pipeline")
    status = rm.get_status()
    assert status["consecutive_failures"]["pipeline"] == 0


def test_shadow_runner():
    """影子运行器"""
    from gex_crowding.runtime.shadow_runner import ShadowRunner

    tmp = make_temp_dir()
    try:
        runner = ShadowRunner(log_dir=tmp)

        snap = runner.record(
            date=pd.Timestamp("2026-07-28"),
            regime_state="negative",
            crowding_score=25.0,
            signal_direction="LONG_SIGNAL",
            target_weight=0.5,
            price=500.0,
        )
        assert snap.regime_state == "negative"

        track = runner.load_track()
        assert len(track) == 1
    finally:
        cleanup_temp_dir(tmp)


# ══════════════════════════════════════════════════════════════
# 主入口
# ══════════════════════════════════════════════════════════════

if __name__ == "__main__":
    print("=" * 60)
    print("  Phase 4 Test Suite")
    print("=" * 60)
    print()

    print("── Unit Tests ──")
    run_test("PITGuard basic", test_pit_guard_basic)
    run_test("PITGuard stale data", test_pit_guard_stale_data)
    run_test("PITGuard no timestamp", test_pit_guard_no_timestamp)
    run_test("FeatureParityChecker", test_parity_checker)
    run_test("RuntimeStateStore", test_state_store)
    run_test("State corruption handling", test_state_store_corruption)
    run_test("FreezeSwitch", test_freeze_switch)
    run_test("Freeze daily loss", test_freeze_daily_loss)
    run_test("AuditEvent schema", test_event_schema)
    run_test("RuntimeModeManager", test_mode_manager)
    run_test("NotificationManager mock", test_notification_manager_mock)
    run_test("SessionCalendar", test_session_calendar)
    run_test("AlertRules", test_alert_rules)

    print()
    print("── Integration Tests ──")
    run_test("PaperSim basic", test_paper_sim_basic)
    run_test("AuditLogger", test_audit_logger)
    run_test("CrashRecovery", test_crash_recovery)
    run_test("Reconciliation", test_reconciliation)
    run_test("Report generation", test_report_generation)
    run_test("ResilienceManager", test_resilience_manager)
    run_test("ShadowRunner", test_shadow_runner)

    print()
    print("── Anomaly Tests ──")
    run_test("Freeze blocks rebalance", test_freeze_after_pit_failure)

    print()
    print("=" * 60)
    print(f"  Results: {passed} passed, {failed} failed, {passed+failed} total")
    print("=" * 60)

    if failed > 0:
        sys.exit(1)
