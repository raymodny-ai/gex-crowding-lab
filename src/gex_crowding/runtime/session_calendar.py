"""
交易日历与会话管理 — SessionCalendar

功能：
  - 识别交易日、半日市、节假日、提前收市
  - 提供盘后执行窗口判断
  - 避免在节假日或非交易日触发信号管道

设计：
  - 使用 exchange_calendars 库获取 NYSE 官方日历
  - 提供 is_trading_day / next_trading_day / is_half_day 等接口
  - 支持自定义节假日覆盖
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Optional

import pandas as pd
from loguru import logger

try:
    import exchange_calendars as xcals
    _HAS_XCALS = True
except ImportError:
    _HAS_XCALS = False


@dataclass
class SessionInfo:
    """交易日会话信息"""
    trade_date: date
    is_trading_day: bool
    is_half_day: bool = False
    market_open: Optional[datetime] = None
    market_close: Optional[datetime] = None
    signal_window_start: Optional[datetime] = None  # 盘后信号窗口开始


# 美股主要节假日（固定日期，exchange_calendars 已有覆盖时此为降级方案）
_US_HOLIDAYS_FIXED = {
    (1, 1),   # New Year
    (7, 4),   # Independence Day
    (12, 25), # Christmas
}


class SessionCalendar:
    """
    交易日历管理器

    使用 exchange_calendars 获取 NYSE 日历，
    若库不可用则退化为简单周末判断 + 固定假日列表。
    """

    def __init__(self, exchange: str = "XNYS"):
        """
        Parameters
        ----------
        exchange : 交易所代码（默认 NYSE）
        """
        self._exchange = exchange
        self._calendar = None

        if _HAS_XCALS:
            try:
                self._calendar = xcals.get_calendar(exchange)
                logger.info(f"SessionCalendar: loaded {exchange} calendar via exchange_calendars")
            except Exception as e:
                logger.warning(f"Failed to load {exchange} calendar: {e}, using fallback")
        else:
            logger.warning("exchange_calendars not installed, using fallback weekday-only calendar")

    def is_trading_day(self, d: date | datetime | pd.Timestamp) -> bool:
        """判断是否为交易日"""
        if isinstance(d, (datetime, pd.Timestamp)):
            d = d.date() if isinstance(d, datetime) else d.date()

        if self._calendar is not None:
            ts = pd.Timestamp(d)
            return self._calendar.is_session(ts)

        # 降级方案：排除周末和固定假日
        if d.weekday() >= 5:
            return False
        if (d.month, d.day) in _US_HOLIDAYS_FIXED:
            return False
        return True

    def next_trading_day(self, d: date | datetime | pd.Timestamp) -> date:
        """获取下一个交易日"""
        if isinstance(d, (datetime, pd.Timestamp)):
            d = d.date() if isinstance(d, datetime) else d.date()

        if self._calendar is not None:
            ts = pd.Timestamp(d)
            sessions = self._calendar.sessions
            future = sessions[sessions > ts]
            if len(future) > 0:
                return future[0].date()
            return d + timedelta(days=1)

        # 降级
        next_d = d + timedelta(days=1)
        while not self.is_trading_day(next_d):
            next_d += timedelta(days=1)
        return next_d

    def previous_trading_day(self, d: date | datetime | pd.Timestamp) -> date:
        """获取上一个交易日"""
        if isinstance(d, (datetime, pd.Timestamp)):
            d = d.date() if isinstance(d, datetime) else d.date()

        if self._calendar is not None:
            ts = pd.Timestamp(d)
            sessions = self._calendar.sessions
            past = sessions[sessions < ts]
            if len(past) > 0:
                return past[-1].date()
            return d - timedelta(days=1)

        prev_d = d - timedelta(days=1)
        while not self.is_trading_day(prev_d):
            prev_d -= timedelta(days=1)
        return prev_d

    def get_session_info(self, d: date | datetime | pd.Timestamp) -> SessionInfo:
        """
        获取指定日期的会话信息

        Returns
        -------
        SessionInfo : 包含交易时间、是否半日市等信息
        """
        if isinstance(d, (datetime, pd.Timestamp)):
            d_date = d.date() if isinstance(d, datetime) else d.date()
        else:
            d_date = d

        is_td = self.is_trading_day(d_date)

        if not is_td:
            return SessionInfo(trade_date=d_date, is_trading_day=False)

        market_open = None
        market_close = None
        is_half_day = False

        if self._calendar is not None:
            ts = pd.Timestamp(d_date)
            try:
                mo = self._calendar.session_open(ts)
                mc = self._calendar.session_close(ts)
                market_open = mo.to_pydatetime() if mo is not None else None
                market_close = mc.to_pydatetime() if mc is not None else None
                # 半日市判断：收盘早于 15:30 ET
                if market_close and market_close.hour < 16:
                    is_half_day = True
            except Exception:
                pass

        # 默认信号窗口：盘后 16:30 ET
        signal_window_start = None
        if market_close:
            signal_window_start = market_close.replace(
                hour=16, minute=30, second=0, microsecond=0
            )

        return SessionInfo(
            trade_date=d_date,
            is_trading_day=True,
            is_half_day=is_half_day,
            market_open=market_open,
            market_close=market_close,
            signal_window_start=signal_window_start,
        )

    def get_trading_days_range(
        self,
        start: date,
        end: date,
    ) -> list[date]:
        """获取日期范围内的所有交易日"""
        if self._calendar is not None:
            start_ts = pd.Timestamp(start)
            end_ts = pd.Timestamp(end)
            sessions = self._calendar.sessions
            mask = (sessions >= start_ts) & (sessions <= end_ts)
            return [s.date() for s in sessions[mask]]

        # 降级
        result = []
        current = start
        while current <= end:
            if self.is_trading_day(current):
                result.append(current)
            current += timedelta(days=1)
        return result
