"""
GEX 翻负信号 × 情绪拥挤度模型 — 数据管道主入口

用法：
    python -m gex_crowding.main              # 运行一次完整管道
    python -m gex_crowding.main --scheduler  # 启动定时调度器
"""

from __future__ import annotations

import sys
from datetime import date

import pandas as pd
from loguru import logger

from gex_crowding.config import DEFAULT_SYMBOLS
from gex_crowding.storage import DataStore
from gex_crowding.data.gex_calculator import GexCalculator
from gex_crowding.data.naaim import NaaimFetcher
from gex_crowding.data.aaii import AaiiFetcher
from gex_crowding.data.pcr import PcrFetcher
from gex_crowding.data.crowding_score import CrowdingScoreCalculator
from gex_crowding.quality.validators import DataValidator


def run_pipeline(symbols: list[str] | None = None):
    """
    执行一次完整的数据管道：

    1. GEX 计算 → 入库
    2. 情绪数据拉取 → 日频对齐 → 入库
    3. 拥挤度分数合成 → 入库
    4. 数据质量校验
    """
    symbols = symbols or DEFAULT_SYMBOLS
    store = DataStore()
    validator = DataValidator()
    today = date.today()

    logger.info(f"{'='*60}")
    logger.info(f"GEX-Crowding Pipeline — {today}")
    logger.info(f"Symbols: {symbols}")
    logger.info(f"{'='*60}")

    # ════════════════════════════════════════════════
    # STEP 1: GEX 计算
    # ════════════════════════════════════════════════
    logger.info("[Step 1/4] Computing GEX...")
    for symbol in symbols:
        try:
            calc = GexCalculator(symbol=symbol)
            result = calc.compute(trade_date=today)

            # 入库日频汇总
            summary_df = calc.to_summary_df(result)
            store.upsert_gex_daily(summary_df)

            # 入库逐行权价明细
            strike_df = calc.to_strike_df(result)
            store.upsert_gex_by_strike(strike_df)

            logger.info(
                f"  {symbol}: Net GEX={result['net_gex']:,.0f} "
                f"({result['gamma_regime']}), "
                f"Flip={result['zero_gamma_flip']:.2f}"
            )
        except Exception as e:
            logger.error(f"  {symbol}: GEX computation failed — {e}")

    # ════════════════════════════════════════════════
    # STEP 2: 情绪数据拉取
    # ════════════════════════════════════════════════
    logger.info("[Step 2/4] Fetching sentiment data...")

    # NAAIM
    naaim_fetcher = NaaimFetcher()
    naaim_raw = naaim_fetcher.fetch_raw()
    naaim_daily = naaim_fetcher.to_daily(naaim_raw) if not naaim_raw.empty else pd.DataFrame()
    logger.info(f"  NAAIM: {len(naaim_daily)} daily rows")

    # AAII
    aaii_fetcher = AaiiFetcher()
    aaii_raw = aaii_fetcher.fetch_raw()
    aaii_daily = aaii_fetcher.to_daily(aaii_raw) if not aaii_raw.empty else pd.DataFrame()
    logger.info(f"  AAII: {len(aaii_daily)} daily rows")

    # PCR
    pcr_fetcher = PcrFetcher()
    pcr_raw = pcr_fetcher.fetch_raw()
    pcr_daily = pcr_fetcher.to_daily(pcr_raw) if not pcr_raw.empty else pd.DataFrame()
    logger.info(f"  PCR: {len(pcr_daily)} daily rows")

    # ════════════════════════════════════════════════
    # STEP 3: 拥挤度分数合成
    # ════════════════════════════════════════════════
    logger.info("[Step 3/4] Computing crowding score...")
    crowding_calc = CrowdingScoreCalculator()
    crowding_df = crowding_calc.compute(naaim_daily, aaii_daily, pcr_daily)

    if not crowding_df.empty:
        # 将拥挤度分数写回 sentiment_daily 表
        sentiment_df = crowding_df.copy()
        sentiment_df["trade_date"] = pd.to_datetime(sentiment_df["trade_date"]).dt.date

        # 合并情绪原始值
        if not naaim_daily.empty:
            naaim_map = dict(zip(
                pd.to_datetime(naaim_daily["trade_date"]).dt.date,
                naaim_daily["naaim_raw"],
            ))
            sentiment_df["naaim_raw"] = sentiment_df["trade_date"].map(naaim_map)

        if not aaii_daily.empty:
            for col in ["aaii_bull", "aaii_bear", "aaii_bull_bear_spread"]:
                if col in aaii_daily.columns:
                    col_map = dict(zip(
                        pd.to_datetime(aaii_daily["trade_date"]).dt.date,
                        aaii_daily[col],
                    ))
                    sentiment_df[col] = sentiment_df["trade_date"].map(col_map)

        if not pcr_daily.empty:
            for col in ["pcr_volume", "pcr_oi"]:
                if col in pcr_daily.columns:
                    col_map = dict(zip(
                        pd.to_datetime(pcr_daily["trade_date"]).dt.date,
                        pcr_daily[col],
                    ))
                    sentiment_df[col] = sentiment_df["trade_date"].map(col_map)

        store.upsert_sentiment(sentiment_df)

        # 输出最新信号摘要
        summary = crowding_calc.get_signal_summary(crowding_df)
        logger.info(f"  Latest crowding: {summary}")

    # ════════════════════════════════════════════════
    # STEP 4: 数据质量校验
    # ════════════════════════════════════════════════
    logger.info("[Step 4/4] Data quality validation...")

    for symbol in symbols:
        gex_df = store.read_gex_daily(symbol=symbol)
        if not gex_df.empty:
            validator.validate_gex_daily(gex_df)

    sent_df = store.read_sentiment()
    if not sent_df.empty:
        validator.validate_sentiment(sent_df)

    # 对齐校验
    for symbol in symbols:
        gex_df = store.read_gex_daily(symbol=symbol)
        if not gex_df.empty and not sent_df.empty:
            validator.validate_alignment(gex_df, sent_df)

    # Parquet 导出
    store.export_to_parquet("gex_daily")
    store.export_to_parquet("sentiment_daily")

    logger.info(f"{'='*60}")
    logger.info("Pipeline completed successfully!")
    logger.info(f"{'='*60}")


def main():
    """CLI 入口"""
    # 配置日志
    logger.remove()
    logger.add(
        sys.stderr,
        format="<green>{time:HH:mm:ss}</green> | <level>{level:<8}</level> | {message}",
        level="INFO",
    )

    if "--scheduler" in sys.argv:
        from gex_crowding.scheduler import run_scheduler
        run_scheduler()
    else:
        run_pipeline()


if __name__ == "__main__":
    main()
