"""
回测 CLI 入口脚本

用法：
  # 运行全部 6 组回测（默认参数）
  python scripts/run_backtest.py

  # 指定单组
  python scripts/run_backtest.py --mode A

  # 自定义参数
  python scripts/run_backtest.py --mode A --proxy-mode hybrid --flip-n 2 --oos-split 0.3

  # 运行参数敏感度分析
  python scripts/run_backtest.py --sensitivity

  # 运行完整分析（6 组 + 统计检验 + 敏感度）
  python scripts/run_backtest.py --full
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# 将 src 加入路径
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import numpy as np
import pandas as pd
from loguru import logger

logger.remove()
logger.add(
    sys.stderr,
    format="<green>{time:HH:mm:ss}</green> | <level>{level:<8}</level> | {message}",
    level="INFO",
)


def parse_args():
    parser = argparse.ArgumentParser(
        description="GEX 翻负信号 × 情绪拥挤度 — 回测 CLI"
    )
    parser.add_argument(
        "--mode",
        type=str,
        default="ALL",
        help="回测组别: A/B/C/D/E/F 或 ALL（默认 ALL）",
    )
    parser.add_argument(
        "--proxy-mode",
        type=str,
        default="hybrid",
        choices=["hard", "proxy", "hybrid"],
        help="GEX 代理标签模式（默认 hybrid）",
    )
    parser.add_argument(
        "--flip-n",
        type=int,
        default=2,
        help="Gamma Flip 连续天数（默认 2）",
    )
    parser.add_argument(
        "--oos-split",
        type=float,
        default=0.3,
        help="OOS 样本比例（默认 0.3）",
    )
    parser.add_argument(
        "--signal-mode",
        type=str,
        default="contrarian",
        choices=["contrarian", "trend_safe"],
        help="信号模式（默认 contrarian）",
    )
    parser.add_argument(
        "--sensitivity",
        action="store_true",
        help="运行参数敏感度分析",
    )
    parser.add_argument(
        "--stat-tests",
        action="store_true",
        help="运行统计检验（事件窗 + 分层 + 置换）",
    )
    parser.add_argument(
        "--full",
        action="store_true",
        help="运行完整分析（6 组 + 统计检验 + 敏感度）",
    )
    parser.add_argument(
        "--start-date",
        type=str,
        default="2015-01-01",
        help="回测起始日（默认 2015-01-01）",
    )
    return parser.parse_args()


def prepare_data(args) -> pd.DataFrame:
    """拉取并合并回测数据"""
    from gex_crowding.backtest.data_prep import BacktestDataFetcher
    from gex_crowding.backtest.merge_data import merge_backtest_data
    from gex_crowding.labels.proxy_labels import ProxyLabelGenerator

    # 拉取 OHLCV + VIX
    fetcher = BacktestDataFetcher(start_date=args.start_date)
    dataset = fetcher.fetch_all(include_spx=True)

    # 生成代理标签（使用 SPX 数据定义 regime）
    ohlcv_for_proxy = dataset.spx_ohlcv if dataset.spx_ohlcv is not None else dataset.spy_ohlcv
    proxy_gen = ProxyLabelGenerator()
    proxy_result = proxy_gen.generate(
        ohlcv=ohlcv_for_proxy,
        vix=dataset.vix,
    )
    logger.info(f"Proxy labels: {proxy_result.summary()}")

    # 合并（无 crowding_score 时使用中性值，因为阶段一数据是实时的）
    merged = merge_backtest_data(
        ohlcv=dataset.spy_ohlcv,
        vix=dataset.vix,
        crowding_score=None,  # 使用中性值占位（对照组逻辑）
        proxy_result=proxy_result,
        proxy_mode=args.proxy_mode,
    )

    return merged


def run_backtest_groups(merged_data: pd.DataFrame, args):
    """运行回测组"""
    from gex_crowding.backtest.groups import (
        print_comparison_table,
        run_all_groups,
        run_group,
    )
    from gex_crowding.backtest.metrics import format_metrics_table

    if args.mode.upper() == "ALL":
        results = run_all_groups(merged_data)
        print_comparison_table(results)
    else:
        for mode in args.mode.upper():
            if mode not in "ABCDEF":
                logger.warning(f"Unknown mode: {mode}, skipping")
                continue
            result = run_group(mode, merged_data)
            perf = result["perf"]
            diag = result["diag"]
            print(format_metrics_table(perf, diag))

    return results if args.mode.upper() == "ALL" else {args.mode.upper(): result}


def run_stat_tests(merged_data: pd.DataFrame, results: dict):
    """运行统计检验"""
    from gex_crowding.backtest.stat_tests import (
        confidence_stratification,
        event_window_test,
        permutation_test,
    )

    logger.info("═══ 统计检验 ═══")

    # 获取 Group A 的结果用于置换检验
    group_a = results.get("A")

    # 1. 事件窗检验（使用 flip_cross_down 事件）
    # 用 GEX 标签变化模拟 flip 事件
    gex_label = merged_data["gex_label"].astype(bool)
    flip_events = gex_label & ~gex_label.shift(1, fill_value=False)
    event_df = event_window_test(
        prices=merged_data["close"],
        flip_events=flip_events,
    )
    logger.info("事件窗检验结果:")
    logger.info(f"\n{event_df.to_string()}")

    # 2. 分层检验（按 VIX 分位）
    if "vix" in merged_data.columns:
        strat_vix = stratification_by_vix(merged_data)
        logger.info(f"\nVIX 分层检验:\n{strat_vix.to_string()}")

    # 3. 置信度分层
    if group_a:
        conf_strat = confidence_stratification(
            merged_data, group_a["result"].daily_returns
        )
        logger.info(f"\n置信度分层检验:\n{conf_strat.to_string()}")

    # 4. 置换检验
    if group_a:
        perm = permutation_test(
            merged_data,
            real_sharpe=group_a["perf"]["sharpe_ratio"],
            n_permutations=100,  # 快速验证用 100 次
        )
        logger.info(f"\n置换检验: {perm}")


def stratification_by_vix(merged_data: pd.DataFrame) -> pd.DataFrame:
    """按 VIX 分位分层"""
    from gex_crowding.backtest.stat_tests import stratification_test

    daily_ret = merged_data["close"].pct_change().fillna(0)
    return stratification_test(
        daily_returns=daily_ret,
        stratify_by=merged_data["vix"],
        quantiles=3,
        labels=["Low VIX", "Mid VIX", "High VIX"],
    )


def run_sensitivity(merged_data: pd.DataFrame, args):
    """运行敏感度分析"""
    from gex_crowding.backtest.sensitivity import (
        compute_robustness_score,
        format_sensitivity_report,
        run_param_sweep,
    )

    logger.info("═══ 参数敏感度分析 ═══")

    # 使用较小的扫描范围快速验证
    quick_grid = {
        "crowding_high": [70, 80, 85],
        "crowding_low": [15, 20, 25],
        "max_hold_days": [10, 20, 30],
    }

    sweep_df = run_param_sweep(
        merged_data,
        param_grid=quick_grid,
        oos_split=args.oos_split,
    )

    robustness = compute_robustness_score(sweep_df)
    report = format_sensitivity_report(sweep_df, robustness)
    logger.info(f"\n{report}")

    return sweep_df, robustness


def main():
    args = parse_args()

    logger.info("=" * 60)
    logger.info("  GEX 翻负信号 × 情绪拥挤度 — 回测系统")
    logger.info(f"  Mode: {args.mode} | Proxy: {args.proxy_mode} | Flip-N: {args.flip_n}")
    logger.info("=" * 60)

    # 准备数据
    merged_data = prepare_data(args)

    # 运行回测
    results = run_backtest_groups(merged_data, args)

    # 统计检验
    if args.stat_tests or args.full:
        run_stat_tests(merged_data, results)

    # 敏感度分析
    if args.sensitivity or args.full:
        run_sensitivity(merged_data, args)

    logger.info("\n  回测完成!")


if __name__ == "__main__":
    main()
