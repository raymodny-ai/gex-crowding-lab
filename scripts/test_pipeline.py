"""
阶段一集成测试脚本

验证各模块的独立功能与端到端管道。
用法：python scripts/test_pipeline.py
"""

from __future__ import annotations

import sys
from pathlib import Path

# 将 src 加入路径
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from loguru import logger

logger.remove()
logger.add(sys.stderr, format="<green>{time:HH:mm:ss}</green> | <level>{level:<8}</level> | {message}", level="DEBUG")


def test_storage():
    """测试 SQLite 存储层"""
    logger.info("=" * 40)
    logger.info("TEST: Storage Layer")
    logger.info("=" * 40)

    from gex_crowding.storage import DataStore
    import pandas as pd
    from datetime import date

    store = DataStore()

    # 写入测试数据
    test_df = pd.DataFrame([{
        "symbol": "TEST",
        "trade_date": date.today(),
        "spot_price": 500.0,
        "net_gex": 12345.0,
        "call_gex": 50000.0,
        "put_gex": 37655.0,
        "zero_gamma_flip": 495.0,
        "gamma_regime": "positive",
    }])
    count = store.upsert_gex_daily(test_df)
    assert count == 1, f"Expected 1, got {count}"

    # 读取测试数据
    result = store.read_gex_daily(symbol="TEST")
    assert len(result) >= 1, "No data read back"
    logger.info(f"Storage test PASSED: wrote & read {len(result)} rows")


def test_gex_calculator():
    """测试 GEX 自建计算（需要网络）"""
    logger.info("=" * 40)
    logger.info("TEST: GEX Calculator")
    logger.info("=" * 40)

    from gex_crowding.data.gex_calculator import GexCalculator

    try:
        calc = GexCalculator(symbol="SPY", n_expirations=2)
        result = calc.compute()

        assert "net_gex" in result
        assert "zero_gamma_flip" in result
        assert result["gamma_regime"] in ("positive", "negative")
        assert result["spot_price"] > 0

        logger.info(f"GEX Calculator test PASSED:")
        logger.info(f"  Spot: {result['spot_price']:.2f}")
        logger.info(f"  Net GEX: {result['net_gex']:,.0f}")
        logger.info(f"  Regime: {result['gamma_regime']}")
        logger.info(f"  Zero Gamma Flip: {result['zero_gamma_flip']:.2f}")
    except Exception as e:
        logger.error(f"GEX Calculator test FAILED: {e}")


def test_sentiment_fetchers():
    """测试情绪数据拉取（需要网络）"""
    logger.info("=" * 40)
    logger.info("TEST: Sentiment Fetchers")
    logger.info("=" * 40)

    # NAAIM
    try:
        from gex_crowding.data.naaim import NaaimFetcher
        fetcher = NaaimFetcher()
        raw = fetcher.fetch_raw()
        logger.info(f"NAAIM: {len(raw)} weekly records")
    except Exception as e:
        logger.error(f"NAAIM test FAILED: {e}")

    # AAII
    try:
        from gex_crowding.data.aaii import AaiiFetcher
        fetcher = AaiiFetcher()
        raw = fetcher.fetch_raw()
        logger.info(f"AAII: {len(raw)} weekly records")
    except Exception as e:
        logger.error(f"AAII test FAILED: {e}")

    # PCR
    try:
        from gex_crowding.data.pcr import PcrFetcher
        fetcher = PcrFetcher()
        raw = fetcher.fetch_raw()
        logger.info(f"PCR: {len(raw)} records")
    except Exception as e:
        logger.error(f"PCR test FAILED: {e}")


def test_crowding_score():
    """测试拥挤度分数合成"""
    logger.info("=" * 40)
    logger.info("TEST: Crowding Score")
    logger.info("=" * 40)

    from gex_crowding.data.crowding_score import CrowdingScoreCalculator
    import pandas as pd
    import numpy as np

    # 构造模拟数据
    dates = pd.bdate_range("2024-01-01", "2024-06-01")

    naaim = pd.DataFrame({
        "trade_date": dates,
        "naaim_raw": np.random.uniform(-50, 100, len(dates)),
    })
    aaii = pd.DataFrame({
        "trade_date": dates,
        "aaii_bull": np.random.uniform(20, 50, len(dates)),
        "aaii_bear": np.random.uniform(20, 40, len(dates)),
        "aaii_bull_bear_spread": np.random.uniform(-10, 30, len(dates)),
    })
    pcr = pd.DataFrame({
        "trade_date": dates,
        "pcr_volume": np.random.uniform(0.6, 1.2, len(dates)),
    })

    calc = CrowdingScoreCalculator()
    result = calc.compute(naaim, aaii, pcr)

    assert not result.empty, "Empty crowding score result"
    assert "crowding_score" in result.columns
    assert result["crowding_score"].between(0, 100).all()

    summary = calc.get_signal_summary(result)
    logger.info(f"Crowding Score test PASSED:")
    logger.info(f"  Latest: {summary}")


def test_validators():
    """测试数据质量校验"""
    logger.info("=" * 40)
    logger.info("TEST: Data Validators")
    logger.info("=" * 40)

    from gex_crowding.quality.validators import DataValidator
    import pandas as pd
    from datetime import date

    validator = DataValidator()

    # 正常数据
    good_df = pd.DataFrame([{
        "symbol": "SPY",
        "trade_date": date.today(),
        "net_gex": 1000.0,
        "spot_price": 500.0,
    }])
    assert validator.validate_gex_daily(good_df), "Good data should pass"

    # 空数据
    assert not validator.validate_gex_daily(pd.DataFrame()), "Empty should fail"

    logger.info("Validator test PASSED")


if __name__ == "__main__":
    logger.info("Starting Phase 1 Integration Tests\n")

    # 不需要网络的测试
    test_storage()
    test_validators()

    # 需要网络的测试
    test_gex_calculator()
    test_sentiment_fetchers()
    test_crowding_score()

    logger.info("\n" + "=" * 40)
    logger.info("ALL TESTS COMPLETED")
    logger.info("=" * 40)
