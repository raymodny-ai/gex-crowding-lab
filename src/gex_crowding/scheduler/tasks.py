"""
定时任务调度器

使用 APScheduler 配置自动化数据管道：
- GEX 数据：每交易日 17:00 ET（盘后拉取当日期权链）
- NAAIM 数据：每周三 20:00 ET（NAAIM 发布日）
- AAII 数据：每周四 20:00 ET（AAII 发布日）
- PCR 数据：每交易日 17:00 ET（盘后拉取）
- Parquet 导出：每周日 02:00 ET
"""

from __future__ import annotations

import sys
from datetime import date, datetime

from loguru import logger

from gex_crowding.config import SCHEDULER_TIMEZONE


def run_daily_pipeline():
    """
    每日数据管道主任务。

    执行顺序：
    1. GEX 计算并入库
    2. PCR 拉取并入库
    3. 情绪数据对齐 + 拥挤度分数更新
    4. 数据质量校验
    """
    from gex_crowding.main import run_pipeline
    logger.info("=== Scheduled: Daily Pipeline started ===")
    try:
        run_pipeline()
    except Exception as e:
        logger.error(f"Daily pipeline failed: {e}")
        raise


def run_weekly_naaim():
    """周频 NAAIM 数据拉取（周三）"""
    from gex_crowding.data.naaim import NaaimFetcher
    from gex_crowding.storage import DataStore

    logger.info("=== Scheduled: Weekly NAAIM update ===")
    fetcher = NaaimFetcher()
    raw = fetcher.fetch_raw()
    if not raw.empty:
        daily = fetcher.to_daily(raw)
        store = DataStore()
        # 仅更新 naaim 字段（通过 upsert_sentiment 部分更新）
        sentiment_df = daily[["trade_date", "naaim_raw"]].copy()
        sentiment_df["trade_date"] = pd.to_datetime(sentiment_df["trade_date"]).dt.date
        store.upsert_sentiment(sentiment_df)
    else:
        logger.warning("NAAIM: no data fetched")


def run_weekly_aaii():
    """周频 AAII 数据拉取（周四）"""
    from gex_crowding.data.aaii import AaiiFetcher
    from gex_crowding.storage import DataStore

    logger.info("=== Scheduled: Weekly AAII update ===")
    fetcher = AaiiFetcher()
    raw = fetcher.fetch_raw()
    if not raw.empty:
        daily = fetcher.to_daily(raw)
        store = DataStore()
        sentiment_df = daily[["trade_date", "aaii_bull", "aaii_bear", "aaii_bull_bear_spread"]].copy()
        sentiment_df["trade_date"] = pd.to_datetime(sentiment_df["trade_date"]).dt.date
        store.upsert_sentiment(sentiment_df)
    else:
        logger.warning("AAII: no data fetched")


def run_weekly_export():
    """周频 Parquet 导出"""
    from gex_crowding.storage import DataStore

    logger.info("=== Scheduled: Weekly Parquet export ===")
    store = DataStore()
    store.export_to_parquet("gex_daily")
    store.export_to_parquet("sentiment_daily")


def run_scheduler():
    """启动 APScheduler 定时任务"""
    from apscheduler.schedulers.blocking import BlockingScheduler
    from apscheduler.triggers.cron import CronTrigger

    scheduler = BlockingScheduler(timezone=SCHEDULER_TIMEZONE)

    # GEX + PCR：每交易日（周一到周五）17:00 ET
    scheduler.add_job(
        run_daily_pipeline,
        CronTrigger(day_of_week="mon-fri", hour=17, minute=0),
        id="daily_pipeline",
        name="Daily GEX + Sentiment Pipeline",
        replace_existing=True,
    )

    # NAAIM：每周三 20:00 ET
    scheduler.add_job(
        run_weekly_naaim,
        CronTrigger(day_of_week="wed", hour=20, minute=0),
        id="weekly_naaim",
        name="Weekly NAAIM Update",
        replace_existing=True,
    )

    # AAII：每周四 20:00 ET
    scheduler.add_job(
        run_weekly_aaii,
        CronTrigger(day_of_week="thu", hour=20, minute=0),
        id="weekly_aaii",
        name="Weekly AAII Update",
        replace_existing=True,
    )

    # Parquet 导出：每周日 02:00 ET
    scheduler.add_job(
        run_weekly_export,
        CronTrigger(day_of_week="sun", hour=2, minute=0),
        id="weekly_export",
        name="Weekly Parquet Export",
        replace_existing=True,
    )

    # ══ 阶段四：运行化定时任务 ═════════════════════════
    # 信号管道：每交易日 17:00 ET（盘后生成信号）
    scheduler.add_job(
        run_live_signal_pipeline,
        CronTrigger(day_of_week="mon-fri", hour=17, minute=0),
        id="live_signal_pipeline",
        name="Live Signal Pipeline",
        replace_existing=True,
    )

    # 日报：每交易日 17:10 ET
    scheduler.add_job(
        run_daily_report,
        CronTrigger(day_of_week="mon-fri", hour=17, minute=10),
        id="daily_report",
        name="Daily Report Generation",
        replace_existing=True,
    )

    # 健康检查：每 30 分钟
    scheduler.add_job(
        run_health_check,
        "interval",
        minutes=30,
        id="health_check",
        name="System Health Check",
        replace_existing=True,
    )

    # 运行时对账：每交易日 17:15 ET
    scheduler.add_job(
        run_runtime_reconcile,
        CronTrigger(day_of_week="mon-fri", hour=17, minute=15),
        id="runtime_reconcile",
        name="Runtime Reconciliation",
        replace_existing=True,
    )

    logger.info("Scheduler started. Press Ctrl+C to exit.")
    logger.info(f"Timezone: {SCHEDULER_TIMEZONE}")
    for job in scheduler.get_jobs():
        logger.info(f"  Job: {job.id} → {job.next_run_time}")

    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        logger.info("Scheduler stopped.")


# ══════════════════════════════════════════════════════════════
# 阶段四：运行化定时任务
# ══════════════════════════════════════════════════════════════

def run_live_signal_pipeline():
    """盘后信号生成管道（17:00 ET）"""
    from gex_crowding.runtime.live_pipeline import LiveSignalPipeline
    logger.info("=== Scheduled: Live Signal Pipeline ===")
    try:
        pipeline = LiveSignalPipeline()
        decision = pipeline.run()
        logger.info(
            f"Signal: {decision.signal_direction} | "
            f"Regime: {decision.regime_state} | "
            f"Weight: {decision.target_weight:.2%} | "
            f"PIT: {'PASS' if decision.pit_passed else 'FAIL'}"
        )
    except Exception as e:
        logger.error(f"Live signal pipeline failed: {e}")


def run_daily_report():
    """每日报告生成（17:10 ET）"""
    from gex_crowding.monitoring.daily_report import DailyReportGenerator
    logger.info("=== Scheduled: Daily Report ===")
    try:
        gen = DailyReportGenerator()
        report = gen.generate()
        logger.info(f"Daily report generated for {report.date}")
    except Exception as e:
        logger.error(f"Daily report generation failed: {e}")


def run_health_check():
    """系统健康检查（每 30 分钟）"""
    from gex_crowding.monitoring.health_check import HealthChecker
    try:
        checker = HealthChecker()
        report = checker.run_all_checks()
        if not report.all_passed:
            failed = [i.name for i in report.items if not i.passed]
            logger.warning(f"Health check: {len(failed)} items failed: {failed}")
    except Exception as e:
        logger.error(f"Health check failed: {e}")


def run_runtime_reconcile():
    """运行时状态对账"""
    from gex_crowding.runtime.reconciliation import RuntimeReconciler
    logger.info("=== Scheduled: Runtime Reconciliation ===")
    try:
        reconciler = RuntimeReconciler()
        result = reconciler.reconcile()
        if not result.is_consistent:
            logger.warning(f"Reconciliation issues: {result.issues}")
        else:
            logger.info("Reconciliation passed")
    except Exception as e:
        logger.error(f"Runtime reconciliation failed: {e}")


# ── 辅助导入 ────────────────────────────────────────
import pandas as pd  # noqa: E402 (needed in weekly tasks)
