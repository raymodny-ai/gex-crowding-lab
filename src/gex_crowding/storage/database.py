"""
SQLite + Parquet 双存储引擎

- SQLite 用于日常增量写入与快速查询
- Parquet 用于大批量分析读取与备份
"""

from __future__ import annotations

import pandas as pd
from datetime import date, datetime
from pathlib import Path
from typing import Optional

from loguru import logger
from sqlalchemy import (
    Column,
    Date,
    DateTime,
    Float,
    Integer,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from gex_crowding.config import DB_PATH, PROCESSED_DIR


# ── ORM 模型 ──────────────────────────────────────────
class Base(DeclarativeBase):
    pass


class GexDaily(Base):
    """每日 GEX 汇总（Net GEX、Zero Gamma Flip 等）"""

    __tablename__ = "gex_daily"
    __table_args__ = (UniqueConstraint("symbol", "trade_date", name="uq_gex_daily"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    symbol = Column(String(10), nullable=False, index=True)
    trade_date = Column(Date, nullable=False, index=True)
    spot_price = Column(Float)
    net_gex = Column(Float, doc="Net Gamma Exposure (标准化后)")
    call_gex = Column(Float)
    put_gex = Column(Float)
    zero_gamma_flip = Column(Float, doc="Zero Gamma Flip 点位")
    gamma_regime = Column(String(20), doc="positive / negative / flip")
    created_at = Column(DateTime, default=datetime.utcnow)


class GexByStrike(Base):
    """逐行权价 GEX 明细"""

    __tablename__ = "gex_by_strike"
    __table_args__ = (
        UniqueConstraint("symbol", "trade_date", "strike", name="uq_gex_strike"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    symbol = Column(String(10), nullable=False, index=True)
    trade_date = Column(Date, nullable=False, index=True)
    strike = Column(Float, nullable=False)
    call_gex = Column(Float)
    put_gex = Column(Float)
    net_gex = Column(Float)
    call_oi = Column(Integer)
    put_oi = Column(Integer)
    call_gamma = Column(Float)
    put_gamma = Column(Float)


class SentimentDaily(Base):
    """情绪指标日频存储（NAAIM/AAII/PCR + 合成分数）"""

    __tablename__ = "sentiment_daily"
    __table_args__ = (
        UniqueConstraint("trade_date", name="uq_sentiment_daily"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    trade_date = Column(Date, nullable=False, index=True)
    naaim_raw = Column(Float, doc="NAAIM 原始值（周频，前值填充到日频）")
    aaii_bull = Column(Float, doc="AAII 看多比例 %")
    aaii_bear = Column(Float, doc="AAII 看空比例 %")
    aaii_bull_bear_spread = Column(Float, doc="AAII Bull-Bear Spread")
    pcr_volume = Column(Float, doc="Put/Call Ratio (成交量)")
    pcr_oi = Column(Float, doc="Put/Call Ratio (未平仓量)")
    crowding_score = Column(Float, doc="合成拥挤度分数 0-100")
    crowding_source_date = Column(Date, doc="情绪数据原始发布日期")
    created_at = Column(DateTime, default=datetime.utcnow)


# ── DataStore 封装 ────────────────────────────────────
class DataStore:
    """统一数据读写接口"""

    def __init__(self, db_path: Path | str | None = None):
        self._db_path = Path(db_path) if db_path else DB_PATH
        self._engine = create_engine(f"sqlite:///{self._db_path}", echo=False)
        self._Session = sessionmaker(bind=self._engine)
        Base.metadata.create_all(self._engine)
        logger.debug(f"DataStore initialized: {self._db_path}")

    # ── 写入 ──────────────────────────────────────
    def upsert_gex_daily(self, df: pd.DataFrame) -> int:
        """批量 upsert GEX 日频数据，返回写入行数"""
        count = 0
        with self._Session() as session:
            for _, row in df.iterrows():
                existing = (
                    session.query(GexDaily)
                    .filter_by(symbol=row["symbol"], trade_date=row["trade_date"])
                    .first()
                )
                if existing:
                    for col in df.columns:
                        if col not in ("symbol", "trade_date") and col in [
                            c.name for c in GexDaily.__table__.columns
                        ]:
                            setattr(existing, col, row[col])
                else:
                    record = GexDaily(**{
                        k: v for k, v in row.items()
                        if k in [c.name for c in GexDaily.__table__.columns]
                    })
                    session.add(record)
                count += 1
            session.commit()
        logger.info(f"Upserted {count} rows into gex_daily")
        return count

    def upsert_gex_by_strike(self, df: pd.DataFrame) -> int:
        """批量 upsert 逐行权价 GEX 明细"""
        count = 0
        with self._Session() as session:
            for _, row in df.iterrows():
                existing = (
                    session.query(GexByStrike)
                    .filter_by(
                        symbol=row["symbol"],
                        trade_date=row["trade_date"],
                        strike=row["strike"],
                    )
                    .first()
                )
                if existing:
                    for col in df.columns:
                        if col not in ("symbol", "trade_date", "strike") and col in [
                            c.name for c in GexByStrike.__table__.columns
                        ]:
                            setattr(existing, col, row[col])
                else:
                    record = GexByStrike(**{
                        k: v for k, v in row.items()
                        if k in [c.name for c in GexByStrike.__table__.columns]
                    })
                    session.add(record)
                count += 1
            session.commit()
        logger.info(f"Upserted {count} rows into gex_by_strike")
        return count

    def upsert_sentiment(self, df: pd.DataFrame) -> int:
        """批量 upsert 情绪数据"""
        count = 0
        with self._Session() as session:
            for _, row in df.iterrows():
                existing = (
                    session.query(SentimentDaily)
                    .filter_by(trade_date=row["trade_date"])
                    .first()
                )
                if existing:
                    for col in df.columns:
                        if col != "trade_date" and col in [
                            c.name for c in SentimentDaily.__table__.columns
                        ]:
                            setattr(existing, col, row[col])
                else:
                    record = SentimentDaily(**{
                        k: v for k, v in row.items()
                        if k in [c.name for c in SentimentDaily.__table__.columns]
                    })
                    session.add(record)
                count += 1
            session.commit()
        logger.info(f"Upserted {count} rows into sentiment_daily")
        return count

    # ── 读取 ──────────────────────────────────────
    def read_gex_daily(
        self,
        symbol: str = "SPY",
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
    ) -> pd.DataFrame:
        """读取 GEX 日频数据"""
        query = "SELECT * FROM gex_daily WHERE symbol = :symbol"
        params: dict = {"symbol": symbol}
        if start_date:
            query += " AND trade_date >= :start_date"
            params["start_date"] = start_date
        if end_date:
            query += " AND trade_date <= :end_date"
            params["end_date"] = end_date
        query += " ORDER BY trade_date"
        with self._engine.connect() as conn:
            return pd.read_sql(text(query), conn, params=params)

    def read_sentiment(
        self,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
    ) -> pd.DataFrame:
        """读取情绪日频数据"""
        query = "SELECT * FROM sentiment_daily WHERE 1=1"
        params: dict = {}
        if start_date:
            query += " AND trade_date >= :start_date"
            params["start_date"] = start_date
        if end_date:
            query += " AND trade_date <= :end_date"
            params["end_date"] = end_date
        query += " ORDER BY trade_date"
        with self._engine.connect() as conn:
            return pd.read_sql(text(query), conn, params=params)

    # ── Parquet 导出 ──────────────────────────────
    def export_to_parquet(self, table: str, filename: str | None = None) -> Path:
        """将指定表导出为 Parquet 文件"""
        filename = filename or f"{table}.parquet"
        out_path = PROCESSED_DIR / filename
        with self._engine.connect() as conn:
            df = pd.read_sql(text(f"SELECT * FROM {table}"), conn)
        df.to_parquet(out_path, index=False, engine="pyarrow")
        logger.info(f"Exported {table} → {out_path} ({len(df)} rows)")
        return out_path

    @property
    def engine(self):
        return self._engine
