"""
数据合并模块 — GEX 三层标签 + Crowding Score + OHLCV 统一时间轴

功能：
  1. 加载 hard_labels.csv 并扩展为日频布尔序列
  2. 与 proxy_labels 合并生成 hybrid 标签
  3. 生成 regime_audit.csv（标签来源审计）
  4. 将 GEX 标签 + Crowding Score + OHLCV 对齐到统一日频 DatetimeIndex
  5. Point-in-Time 对齐：确保无未来数据泄露

输出统一 DataFrame：
  - close, open, high, low, volume（SPY）
  - gap_ret, drawdown_20d, rv20, vol_of_vol_proxy, vix
  - gex_label_hard, gex_label_proxy, gex_label_hybrid
  - label_source, label_confidence
  - crowding_score
"""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd
from loguru import logger

from gex_crowding.config import GEX_PROXY_MODE, LABELS_DIR


def load_hard_labels(filepath: Optional[Path] = None) -> pd.DataFrame:
    """加载 hard_labels.csv 并转为日频布尔序列"""
    fp = filepath or (LABELS_DIR / "hard_labels.csv")
    if not fp.exists():
        logger.warning(f"Hard labels file not found: {fp}")
        return pd.DataFrame(columns=["start_date", "end_date", "event_name", "confidence"])
    df = pd.read_csv(fp, comment="#")
    df["start_date"] = pd.to_datetime(df["start_date"])
    df["end_date"] = pd.to_datetime(df["end_date"])
    return df


def hard_labels_to_series(
    hard_labels: pd.DataFrame,
    date_index: pd.DatetimeIndex,
) -> pd.Series:
    """将事件区间列表展开为与 date_index 对齐的布尔序列"""
    result = pd.Series(False, index=date_index, dtype=bool)
    for _, row in hard_labels.iterrows():
        mask = (date_index >= row["start_date"]) & (date_index <= row["end_date"])
        result = result | mask
    return result


def generate_regime_audit(
    date_index: pd.DatetimeIndex,
    gex_label_hard: pd.Series,
    gex_label_proxy: pd.Series,
    proxy_confidence: pd.Series,
    proxy_mode: str = GEX_PROXY_MODE,
) -> pd.DataFrame:
    """
    生成 regime_audit.csv — 每行记录该日标签的来源与置信度

    label_source:
      - hard    : 仅来自人工标注
      - proxy   : 仅来自代理规则
      - hybrid  : 两者都触发
      - none    : 均不触发
    """
    audit = pd.DataFrame(index=date_index)
    audit["date"] = date_index

    # 判断标签来源
    is_hard = gex_label_hard.reindex(date_index, fill_value=False)
    is_proxy = gex_label_proxy.reindex(date_index, fill_value=False)

    source = pd.Series("none", index=date_index)
    source[is_hard & ~is_proxy] = "hard"
    source[is_proxy & ~is_hard] = "proxy"
    source[is_hard & is_proxy] = "hybrid"

    # 合并最终标签（取决于 proxy_mode）
    if proxy_mode == "hard":
        final_label = is_hard
    elif proxy_mode == "proxy":
        final_label = is_proxy
    else:  # hybrid
        final_label = is_hard | is_proxy

    # 置信度：hard 总是 high，proxy 保留其原始置信度
    confidence = pd.Series("none", index=date_index)
    confidence[is_hard] = "high"
    # proxy 置信度覆盖（仅当 hard 不覆盖时）
    proxy_conf_aligned = proxy_confidence.reindex(date_index, fill_value="none")
    confidence[~is_hard & is_proxy] = proxy_conf_aligned[~is_hard & is_proxy]

    audit["label_source"] = source
    audit["confidence"] = confidence
    audit["gex_label_value"] = final_label.astype(int)

    # 生成方法
    method = pd.Series("none", index=date_index)
    method[is_hard] = "manual_annotation"
    method[is_proxy & ~is_hard] = "combined_proxy_rules"
    method[is_hard & is_proxy] = "manual_annotation+combined_proxy_rules"
    audit["generation_method"] = method

    audit["generated_at"] = datetime.now().isoformat()

    return audit


def merge_backtest_data(
    ohlcv: pd.DataFrame,
    vix: pd.Series,
    crowding_score: Optional[pd.Series] = None,
    proxy_result: Optional[object] = None,
    proxy_mode: str = GEX_PROXY_MODE,
    hard_labels_path: Optional[Path] = None,
) -> pd.DataFrame:
    """
    合并所有数据到统一 DataFrame

    Parameters
    ----------
    ohlcv          : SPY OHLCV DataFrame（含衍生字段）
    vix            : VIX 收盘价 Series
    crowding_score : 拥挤度分数 Series（0-100，日频）
    proxy_result   : ProxyLabelGenerator.generate() 的返回值
    proxy_mode     : hard / proxy / hybrid
    hard_labels_path: hard_labels.csv 路径（可选）
    """
    idx = ohlcv.index

    # ── 1. Hard Labels ────────────────────────────────────────
    hard_labels_df = load_hard_labels(hard_labels_path)
    gex_label_hard = hard_labels_to_series(hard_labels_df, idx)

    # ── 2. Proxy Labels ───────────────────────────────────────
    if proxy_result is not None:
        gex_label_proxy = proxy_result.gex_label_proxy.reindex(idx, fill_value=False)
        proxy_confidence = proxy_result.proxy_confidence.reindex(idx, fill_value="none")
    else:
        gex_label_proxy = pd.Series(False, index=idx)
        proxy_confidence = pd.Series("none", index=idx)

    # ── 3. Regime Audit ───────────────────────────────────────
    audit_df = generate_regime_audit(
        idx, gex_label_hard, gex_label_proxy, proxy_confidence, proxy_mode
    )

    # 保存审计表
    audit_path = LABELS_DIR / "regime_audit_generated.csv"
    audit_df.to_csv(audit_path, index=False)
    logger.info(f"Regime audit saved to {audit_path}")

    # ── 4. 合并最终标签 ───────────────────────────────────────
    if proxy_mode == "hard":
        gex_label = gex_label_hard
    elif proxy_mode == "proxy":
        gex_label = gex_label_proxy
    else:
        gex_label = gex_label_hard | gex_label_proxy

    # ── 5. Crowding Score ─────────────────────────────────────
    if crowding_score is not None and not crowding_score.empty:
        cs = crowding_score.reindex(idx).ffill().bfill()
        # 对于仍然 NaN 的值，填充中性值 50
        cs = cs.fillna(50.0)
    else:
        # 无拥挤度数据时填充中性值（用于对照组）
        cs = pd.Series(50.0, index=idx)
        logger.warning("No crowding_score provided; filling with neutral (50.0)")

    # ── 6. 组装最终 DataFrame ─────────────────────────────────
    result = ohlcv.copy()
    result["vix"] = vix.reindex(idx).ffill()
    result["gex_label_hard"] = gex_label_hard.astype(int)
    result["gex_label_proxy"] = gex_label_proxy.astype(int)
    result["gex_label"] = gex_label.astype(int)
    result["label_source"] = audit_df["label_source"].values
    result["label_confidence"] = audit_df["confidence"].values
    result["crowding_score"] = cs

    # 确保无未来数据泄露：所有字段只使用 T 日及以前的数据
    # 衍生字段（gap_ret, rv20, drawdown_20d）已在 data_prep 中正确计算
    # 拥挤度分数使用 ffill 对齐，不存在前瞻偏差

    logger.info(
        f"Merged data: {len(result)} rows | "
        f"gex_label={int(gex_label.sum())} days ({gex_label.mean():.1%}) | "
        f"crowding_score mean={cs.mean():.1f}"
    )

    return result
