"""
影子运行器 — ShadowRunner

在 paper_sim 模式下，同时保留一个"纯信号但不成交"的影子轨道：
  - 记录每日信号和目标权重
  - 不产生任何模拟成交
  - 对比"信号正确性"和"调仓后绩效差异"

用途：拆分策略问题与执行仿真问题，避免把 paper-sim 偏差误当信号失效。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import pandas as pd
from loguru import logger

from gex_crowding.config import RUN_ARTIFACT_DIR


@dataclass
class ShadowSnapshot:
    """影子轨道每日快照"""
    date: pd.Timestamp
    regime_state: str
    crowding_score: float
    signal_direction: str
    target_weight: float
    price: float
    daily_return: float = 0.0

    def to_dict(self) -> dict:
        return {
            "date": self.date.isoformat(),
            "regime_state": self.regime_state,
            "crowding_score": self.crowding_score,
            "signal_direction": self.signal_direction,
            "target_weight": self.target_weight,
            "price": self.price,
            "daily_return": self.daily_return,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "ShadowSnapshot":
        return cls(
            date=pd.Timestamp(d["date"]),
            regime_state=d["regime_state"],
            crowding_score=d["crowding_score"],
            signal_direction=d["signal_direction"],
            target_weight=d["target_weight"],
            price=d["price"],
            daily_return=d.get("daily_return", 0.0),
        )


class ShadowRunner:
    """
    影子运行器

    纯信号轨道，不成交，只记录信号路径和理论仓位。
    用于与 paper_sim 实际轨道对比，分离策略问题和执行仿真问题。
    """

    def __init__(self, log_dir: Optional[Path] = None):
        self._log_dir = log_dir or RUN_ARTIFACT_DIR
        self._log_dir.mkdir(parents=True, exist_ok=True)
        self._shadow_file = self._log_dir / "shadow_track.jsonl"

    def record(
        self,
        date: pd.Timestamp,
        regime_state: str,
        crowding_score: float,
        signal_direction: str,
        target_weight: float,
        price: float,
        daily_return: float = 0.0,
    ) -> ShadowSnapshot:
        """
        记录一次影子快照

        Returns
        -------
        ShadowSnapshot
        """
        snapshot = ShadowSnapshot(
            date=date,
            regime_state=regime_state,
            crowding_score=crowding_score,
            signal_direction=signal_direction,
            target_weight=target_weight,
            price=price,
            daily_return=daily_return,
        )

        # append to file
        try:
            with open(self._shadow_file, "a", encoding="utf-8") as f:
                f.write(json.dumps(snapshot.to_dict(), default=str) + "\n")
        except IOError as e:
            logger.error(f"Failed to write shadow snapshot: {e}")

        return snapshot

    def load_track(self) -> pd.DataFrame:
        """加载影子轨道"""
        if not self._shadow_file.exists():
            return pd.DataFrame()

        records = []
        try:
            with open(self._shadow_file, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line:
                        records.append(json.loads(line))
        except IOError:
            return pd.DataFrame()

        if not records:
            return pd.DataFrame()

        df = pd.DataFrame(records)
        df["date"] = pd.to_datetime(df["date"])
        return df

    def compare_with_paper(self, paper_equity_df: pd.DataFrame) -> dict[str, Any]:
        """
        对比影子轨道与 paper_sim 轨道

        Parameters
        ----------
        paper_equity_df : paper_sim 权益曲线 DataFrame

        Returns
        -------
        dict : 对比结果
        """
        shadow_df = self.load_track()
        if shadow_df.empty or paper_equity_df.empty:
            return {"comparable": False, "reason": "insufficient data"}

        # 按日期合并
        merged = shadow_df.merge(
            paper_equity_df[["date", "equity", "target_weight"]],
            on="date",
            how="inner",
            suffixes=("_shadow", "_paper"),
        )

        if merged.empty:
            return {"comparable": False, "reason": "no overlapping dates"}

        # target_weight 一致性
        weight_diff = (merged["target_weight_shadow"] - merged["target_weight_paper"]).abs()
        weight_match_pct = (weight_diff < 0.01).mean() * 100

        return {
            "comparable": True,
            "overlapping_days": len(merged),
            "signal_weight_match_pct": round(weight_match_pct, 2),
            "avg_weight_diff": round(weight_diff.mean(), 4),
            "max_weight_diff": round(weight_diff.max(), 4),
        }
