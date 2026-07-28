"""
阶段四运行化 CLI 入口

子命令：
  status   : 查看系统状态
  signal   : 手动触发一次信号生成（不下单）
  paper    : 手动跑一次 paper-sim 更新
  report   : 生成日报
  freeze   : 手动冻结
  unfreeze : 人工确认解冻
  health   : 执行健康检查
  parity   : 运行一致性检查
"""

from __future__ import annotations

import argparse
import sys
from datetime import date

from loguru import logger


def cmd_status(args):
    """查看系统状态"""
    from gex_crowding.monitoring.dashboard import SystemMonitor
    monitor = SystemMonitor()
    print(monitor.format_status())


def cmd_signal(args):
    """手动触发信号生成"""
    from gex_crowding.runtime.live_pipeline import LiveSignalPipeline
    pipeline = LiveSignalPipeline()
    trade_date = date.fromisoformat(args.date) if args.date else None
    decision = pipeline.run(trade_date=trade_date)
    print(f"\n=== Signal Decision ===")
    print(f"  Date:           {decision.date.strftime('%Y-%m-%d')}")
    print(f"  Direction:      {decision.signal_direction}")
    print(f"  Regime:         {decision.regime_state}")
    print(f"  Crowding:       {decision.crowding_score}")
    print(f"  Target Weight:  {decision.target_weight:.4f}")
    print(f"  Neg Streak:     {decision.neg_gex_streak}")
    print(f"  Gamma Flip:     {decision.gamma_flip}")
    print(f"  PIT Passed:     {decision.pit_passed}")
    print(f"  Freeze:         {decision.freeze_triggered}")
    print(f"  Mode:           {decision.mode}")


def cmd_paper(args):
    """手动跑一次 paper-sim"""
    from gex_crowding.runtime.mode_manager import RuntimeMode, RuntimeModeManager
    from gex_crowding.runtime.live_pipeline import LiveSignalPipeline

    # 确保 paper_sim 模式
    mm = RuntimeModeManager()
    if not mm.is_paper_sim:
        print(f"Current mode is {mm.mode.value}. Use --force to run paper-sim anyway.")
        if not args.force:
            return

    pipeline = LiveSignalPipeline(mode_manager=mm)
    decision = pipeline.run()
    print(f"\n=== Paper Sim Result ===")
    print(f"  Signal:         {decision.signal_direction}")
    print(f"  Weight:         {decision.target_weight:.4f}")
    print(f"  Rebalanced:     {decision.paper_rebalanced}")


def cmd_report(args):
    """生成日报"""
    from gex_crowding.monitoring.daily_report import DailyReportGenerator
    import pandas as pd

    gen = DailyReportGenerator()
    trade_date = pd.Timestamp(args.date) if args.date else None
    report = gen.generate(trade_date=trade_date)
    print(report.format_text())


def cmd_freeze(args):
    """手动冻结"""
    from gex_crowding.runtime.freeze_switch import FreezeReason, FreezeSwitch

    fs = FreezeSwitch()
    reason = FreezeReason(args.reason) if args.reason else FreezeReason.MANUAL
    state = fs.freeze(reason=reason, message=f"Manual freeze via CLI: {args.message or ''}")
    print(f"Frozen: reason={state.freeze_reason.value}, at={state.frozen_at}")


def cmd_unfreeze(args):
    """人工确认解冻"""
    from gex_crowding.runtime.freeze_switch import FreezeSwitch

    fs = FreezeSwitch()
    if not args.confirmation:
        print("Error: --confirmation required for unfreeze")
        return

    state = fs.unfreeze(confirmation=args.confirmation)
    if not state.is_frozen:
        print("Unfrozen successfully")
    else:
        print("Still frozen — unfreeze failed")


def cmd_health(args):
    """执行健康检查"""
    from gex_crowding.monitoring.health_check import HealthChecker
    checker = HealthChecker()
    report = checker.run_all_checks()
    for item in report.items:
        status = "✅" if item.passed else "❌"
        print(f"  {status} {item.name}: {item.message}")
    print(f"\nAll passed: {report.all_passed}")


def cmd_parity(args):
    """运行一致性检查"""
    from gex_crowding.runtime.parity_check import FeatureParityChecker
    print("Parity check requires runtime and backtest data — run with actual data to compare.")
    checker = FeatureParityChecker()
    # 简单自检
    result = checker.check_single(
        {"regime_state": "negative", "crowding_score": 50.0},
        {"regime_state": "negative", "crowding_score": 50.0},
    )
    print(f"Self-check parity: passed={result.passed}")


def main():
    parser = argparse.ArgumentParser(
        prog="run_live",
        description="GEX-Crowding 阶段四运行化 CLI",
    )
    subparsers = parser.add_subparsers(dest="command", help="可用子命令")

    # status
    subparsers.add_parser("status", help="查看系统状态")

    # signal
    p_signal = subparsers.add_parser("signal", help="手动触发信号生成")
    p_signal.add_argument("--date", type=str, default=None, help="交易日期 (YYYY-MM-DD)")

    # paper
    p_paper = subparsers.add_parser("paper", help="手动跑一次 paper-sim")
    p_paper.add_argument("--force", action="store_true", help="强制执行（即使非 paper_sim 模式）")

    # report
    p_report = subparsers.add_parser("report", help="生成日报")
    p_report.add_argument("--date", type=str, default=None, help="日期 (YYYY-MM-DD)")

    # freeze
    p_freeze = subparsers.add_parser("freeze", help="手动冻结")
    p_freeze.add_argument("--reason", type=str, default="manual", help="冻结原因")
    p_freeze.add_argument("--message", type=str, default="", help="冻结说明")

    # unfreeze
    p_unfreeze = subparsers.add_parser("unfreeze", help="人工确认解冻")
    p_unfreeze.add_argument("--confirmation", type=str, required=True, help="确认码")

    # health
    subparsers.add_parser("health", help="执行健康检查")

    # parity
    subparsers.add_parser("parity", help="运行一致性检查")

    args = parser.parse_args()

    if not args.command:
        parser.print_help()
        sys.exit(1)

    # 配置日志
    logger.remove()
    logger.add(sys.stderr, format="<green>{time:HH:mm:ss}</green> | <level>{level:<8}</level> | {message}", level="INFO")

    cmd_map = {
        "status": cmd_status,
        "signal": cmd_signal,
        "paper": cmd_paper,
        "report": cmd_report,
        "freeze": cmd_freeze,
        "unfreeze": cmd_unfreeze,
        "health": cmd_health,
        "parity": cmd_parity,
    }

    handler = cmd_map.get(args.command)
    if handler:
        handler(args)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
