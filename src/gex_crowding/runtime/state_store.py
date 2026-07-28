"""
运行时状态持久化存储 — RuntimeStateStore

存储内容：
  - latest_signal        : 最新信号快照
  - latest_target_weight  : 最新目标仓位
  - paper_positions       : 模拟持仓列表
  - equity_curve          : 权益曲线（追加式）
  - freeze_state          : 冻结状态
  - mode_state            : 模式状态
  - last_successful_run_at: 最近一次成功运行时间

存储格式：JSON 文件（data/runtime/state.json）
  - append-only 权益曲线单独文件 equity_curve.jsonl
  - 研究主库 SQLite 分离，状态文件独立管理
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
class PaperPosition:
    """模拟持仓"""
    symbol: str
    direction: str  # "long" / "short" / "flat"
    shares: int
    entry_price: float
    entry_date: str
    current_price: float = 0.0
    unrealized_pnl: float = 0.0

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol,
            "direction": self.direction,
            "shares": self.shares,
            "entry_price": self.entry_price,
            "entry_date": self.entry_date,
            "current_price": self.current_price,
            "unrealized_pnl": self.unrealized_pnl,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "PaperPosition":
        return cls(**d)


@dataclass
class RuntimeState:
    """运行时完整状态"""
    latest_signal: dict[str, Any] = field(default_factory=dict)
    latest_target_weight: float = 0.0
    paper_positions: list[dict] = field(default_factory=list)
    equity: float = 100_000.0
    freeze_state: dict = field(default_factory=dict)
    mode_state: dict = field(default_factory=dict)
    last_successful_run_at: Optional[str] = None
    run_count: int = 0

    def to_dict(self) -> dict:
        return {
            "latest_signal": self.latest_signal,
            "latest_target_weight": self.latest_target_weight,
            "paper_positions": self.paper_positions,
            "equity": self.equity,
            "freeze_state": self.freeze_state,
            "mode_state": self.mode_state,
            "last_successful_run_at": self.last_successful_run_at,
            "run_count": self.run_count,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "RuntimeState":
        return cls(
            latest_signal=d.get("latest_signal", {}),
            latest_target_weight=d.get("latest_target_weight", 0.0),
            paper_positions=d.get("paper_positions", []),
            equity=d.get("equity", 100_000.0),
            freeze_state=d.get("freeze_state", {}),
            mode_state=d.get("mode_state", {}),
            last_successful_run_at=d.get("last_successful_run_at"),
            run_count=d.get("run_count", 0),
        )


class RuntimeStateStore:
    """
    运行时状态持久化存储

    状态文件：data/runtime/state.json（原子写入）
    权益曲线：data/runtime/equity_curve.jsonl（append-only）
    """

    def __init__(self, state_dir: Optional[Path] = None):
        self._state_dir = state_dir or RUN_ARTIFACT_DIR
        self._state_dir.mkdir(parents=True, exist_ok=True)
        self._state_file = self._state_dir / "state.json"
        self._equity_file = self._state_dir / "equity_curve.jsonl"

    def load(self) -> RuntimeState:
        """加载运行时状态，不存在则返回初始状态"""
        if self._state_file.exists():
            try:
                data = json.loads(self._state_file.read_text(encoding="utf-8"))
                state = RuntimeState.from_dict(data)
                logger.debug(f"Loaded runtime state (equity={state.equity:,.0f}, runs={state.run_count})")
                return state
            except (json.JSONDecodeError, KeyError) as e:
                logger.error(f"State file corrupted, starting fresh: {e}")
                return RuntimeState()
        else:
            logger.info("No existing state file, starting fresh")
            return RuntimeState()

    def save(self, state: RuntimeState) -> None:
        """
        原子写入运行时状态

        先写临时文件再重命名，防止写入中途崩溃导致状态损坏。
        """
        tmp_file = self._state_file.with_suffix(".tmp")
        tmp_file.write_text(
            json.dumps(state.to_dict(), indent=2, default=str, ensure_ascii=False),
            encoding="utf-8",
        )
        tmp_file.replace(self._state_file)
        logger.debug(f"Saved runtime state (equity={state.equity:,.0f})")

    def append_equity(
        self,
        date: pd.Timestamp,
        equity: float,
        daily_return: float = 0.0,
        target_weight: float = 0.0,
    ) -> None:
        """追加权益快照到权益曲线（append-only）"""
        record = {
            "date": date.isoformat(),
            "equity": equity,
            "daily_return": daily_return,
            "target_weight": target_weight,
        }
        with open(self._equity_file, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, default=str) + "\n")

    def load_equity_curve(self) -> pd.DataFrame:
        """加载权益曲线"""
        if not self._equity_file.exists():
            return pd.DataFrame(columns=["date", "equity", "daily_return", "target_weight"])

        records = []
        with open(self._equity_file, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    records.append(json.loads(line))

        if not records:
            return pd.DataFrame(columns=["date", "equity", "daily_return", "target_weight"])

        df = pd.DataFrame(records)
        df["date"] = pd.to_datetime(df["date"])
        return df

    @property
    def state_file(self) -> Path:
        return self._state_file

    @property
    def equity_file(self) -> Path:
        return self._equity_file

    def exists(self) -> bool:
        """状态文件是否存在"""
        return self._state_file.exists()

    def is_equity_file_valid(self) -> bool:
        """权益曲线文件是否可正常读取"""
        if not self._equity_file.exists():
            return True  # 不存在视为有效（空曲线）
        try:
            with open(self._equity_file, "r", encoding="utf-8") as f:
                for line in f:
                    if line.strip():
                        json.loads(line)
            return True
        except (json.JSONDecodeError, IOError):
            return False
