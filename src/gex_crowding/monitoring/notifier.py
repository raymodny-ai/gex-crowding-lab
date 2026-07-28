"""
多渠道通知管理器 — NotificationManager

支持渠道：
  - Telegram Bot API
  - Email (SMTP)
  - 本地日志 (loguru)

统一接口：send_alert(level, title, message, tags=None)
限流：同类告警 ALERT_COOLDOWN_MIN 分钟内不重复发送
"""

from __future__ import annotations

import smtplib
import time
from email.mime.text import MIMEText
from typing import Optional
from urllib.request import Request, urlopen
from urllib.error import URLError

from loguru import logger

from gex_crowding.config import (
    ALERT_COOLDOWN_MIN,
    ALERT_ON_FREEZE,
    ALERT_ON_PIT_FAILURE,
    ALERT_ON_RECOVERY,
    ALERT_ON_SIGNAL,
    SMTP_HOST,
    SMTP_PASS,
    SMTP_USER,
    TELEGRAM_BOT_TOKEN,
    TELEGRAM_CHAT_ID,
)


class AlertLevel:
    """告警级别"""
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"
    CRITICAL = "critical"

    _EMOJI = {
        "info": "ℹ️",
        "warning": "⚠️",
        "error": "❌",
        "critical": "🚨",
    }

    @classmethod
    def emoji(cls, level: str) -> str:
        return cls._EMOJI.get(level, "📌")


class NotificationManager:
    """
    多渠道通知管理器

    支持 Telegram、Email 和本地日志。
    内置限流机制防止告警风暴。
    """

    def __init__(
        self,
        telegram_token: str = "",
        telegram_chat_id: str = "",
        smtp_host: str = "",
        smtp_user: str = "",
        smtp_pass: str = "",
        cooldown_min: int = ALERT_COOLDOWN_MIN,
    ):
        self._tg_token = telegram_token or TELEGRAM_BOT_TOKEN
        self._tg_chat = telegram_chat_id or TELEGRAM_CHAT_ID
        self._smtp_host = smtp_host or SMTP_HOST
        self._smtp_user = smtp_user or SMTP_USER
        self._smtp_pass = smtp_pass or SMTP_PASS
        self._cooldown_sec = cooldown_min * 60
        self._last_sent: dict[str, float] = {}  # key → timestamp

    def send_alert(
        self,
        level: str = AlertLevel.INFO,
        title: str = "",
        message: str = "",
        tags: list[str] | None = None,
    ) -> bool:
        """
        发送告警

        Parameters
        ----------
        level : 告警级别
        title : 标题
        message : 消息体
        tags : 标签（用于限流 key）

        Returns
        -------
        bool : 是否成功发送
        """
        # 限流检查
        rate_key = f"{level}:{title}"
        if tags:
            rate_key += ":" + ",".join(tags)

        now = time.time()
        if rate_key in self._last_sent:
            elapsed = now - self._last_sent[rate_key]
            if elapsed < self._cooldown_sec:
                logger.debug(f"Alert throttled: {rate_key} (elapsed={elapsed:.0f}s < cooldown={self._cooldown_sec}s)")
                return False

        # 构建消息
        emoji = AlertLevel.emoji(level)
        full_message = f"{emoji} [{level.upper()}] {title}\n\n{message}"

        if tags:
            full_message += f"\n\nTags: {', '.join(tags)}"

        sent = False

        # Telegram
        if self._tg_token and self._tg_chat:
            if self._send_telegram(full_message):
                sent = True

        # Email
        if self._smtp_host and self._smtp_user:
            if self._send_email(f"[{level.upper()}] {title}", full_message):
                sent = True

        # 本地日志（始终发送）
        logger.info(f"[ALERT] {level}: {title} — {message[:200]}")
        sent = True

        self._last_sent[rate_key] = now
        return sent

    def _send_telegram(self, message: str) -> bool:
        """发送 Telegram 消息"""
        try:
            url = f"https://api.telegram.org/bot{self._tg_token}/sendMessage"
            data = f"chat_id={self._tg_chat}&text={message}&parse_mode=HTML".encode()
            req = Request(url, data=data, method="POST")
            req.add_header("Content-Type", "application/x-www-form-urlencoded")
            with urlopen(req, timeout=10) as resp:
                if resp.status == 200:
                    logger.debug("Telegram alert sent")
                    return True
        except (URLError, Exception) as e:
            logger.warning(f"Telegram send failed: {e}")
        return False

    def _send_email(self, subject: str, body: str) -> bool:
        """发送 Email"""
        try:
            msg = MIMEText(body, "plain", "utf-8")
            msg["Subject"] = subject
            msg["From"] = self._smtp_user
            msg["To"] = self._smtp_user

            with smtplib.SMTP(self._smtp_host, timeout=10) as server:
                if self._smtp_pass:
                    server.starttls()
                    server.login(self._smtp_user, self._smtp_pass)
                server.sendmail(self._smtp_user, [self._smtp_user], msg.as_string())
                logger.debug("Email alert sent")
                return True
        except Exception as e:
            logger.warning(f"Email send failed: {e}")
        return False
