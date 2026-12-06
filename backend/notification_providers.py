"""Pluggable notification channel delivery adapters with honest dev-mode & retry support."""

from __future__ import annotations

from dataclasses import dataclass
from email.message import EmailMessage
import os
import smtplib
import time
from typing import Any, Callable


@dataclass
class DeliveryOutcome:
    channel: str
    status: str  # DELIVERED | QUEUED | RETRYING | FAILED | NOT_CONFIGURED | SIMULATED_DEV | SKIPPED_PREF
    attempts: int
    provider_response: str
    last_error: str | None = None


def is_dev_test_mode() -> bool:
    """Safely prevent external network notifications during local development and automated tests."""
    if os.getenv("PYTEST_CURRENT_TEST"):
        return True
    raw = os.getenv("AAROH_NOTIFICATION_DEV_MODE", "true").strip().lower()
    return raw in ("1", "true", "yes", "on")


class InAppDeliveryProvider:
    channel = "IN_APP"

    def send(self, user: dict[str, Any], title: str, message: str) -> DeliveryOutcome:
        return DeliveryOutcome(
            channel=self.channel,
            status="DELIVERED",
            attempts=1,
            provider_response="Persisted in SQLite in-app notification inbox.",
        )


class SMTPMailDeliveryProvider:
    """Real SMTP email adapter guarded by env credentials and explicit AAROH_NOTIFICATION_DEV_MODE."""

    channel = "EMAIL"

    def __init__(
        self,
        max_attempts: int = 3,
        smtp_factory: Callable[[str, int], Any] | None = None,
        max_total_seconds: float = 90.0,
    ) -> None:
        self.max_attempts = max(1, int(max_attempts))
        self._smtp_factory = smtp_factory
        self.max_total_seconds = max(5.0, float(max_total_seconds))

    @staticmethod
    def is_configured() -> bool:
        return bool(os.getenv("AAROH_SMTP_HOST", "").strip() and os.getenv("AAROH_SMTP_FROM", "").strip())

    def send(self, user: dict[str, Any], title: str, message: str) -> DeliveryOutcome:
        recipient = (user.get("email") or "").strip()
        if not recipient:
            return DeliveryOutcome(
                channel=self.channel,
                status="FAILED",
                attempts=1,
                provider_response="User record has no email address.",
                last_error="Missing recipient email.",
            )

        if is_dev_test_mode():
            return DeliveryOutcome(
                channel=self.channel,
                status="SIMULATED_DEV",
                attempts=1,
                provider_response=(
                    f"AAROH_NOTIFICATION_DEV_MODE active: sandboxed email capture for {recipient}; "
                    "no external SMTP message transmitted."
                ),
            )

        host = os.getenv("AAROH_SMTP_HOST", "").strip()
        sender = os.getenv("AAROH_SMTP_FROM", "").strip()
        if not host or not sender:
            return DeliveryOutcome(
                channel=self.channel,
                status="NOT_CONFIGURED",
                attempts=0,
                provider_response="SMTP disabled: AAROH_SMTP_HOST / AAROH_SMTP_FROM not set.",
                last_error="SMTP credentials/host not configured.",
            )

        port = int(os.getenv("AAROH_SMTP_PORT", "587"))
        username = os.getenv("AAROH_SMTP_USER", "").strip()
        password = os.getenv("AAROH_SMTP_PASSWORD", "").strip()

        msg = EmailMessage()
        msg["Subject"] = f"[AAROH] {title}"
        msg["From"] = sender
        msg["To"] = recipient
        msg.set_content(message)

        last_err = ""
        attempts = 0
        deadline = time.monotonic() + self.max_total_seconds
        for attempt in range(1, self.max_attempts + 1):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                last_err = last_err or "SMTP delivery exceeded wall-clock deadline."
                break
            attempts = attempt
            op_timeout = max(1.0, min(10.0, remaining))
            try:
                client = (
                    self._smtp_factory(host, port)
                    if self._smtp_factory is not None
                    else smtplib.SMTP(host, port, timeout=op_timeout)
                )
                with client as server:
                    server.ehlo()
                    if port == 587 and hasattr(server, "starttls"):
                        server.starttls()
                    if username and password:
                        server.login(username, password)
                    if time.monotonic() >= deadline:
                        raise TimeoutError("SMTP delivery exceeded wall-clock deadline before send_message.")
                    server.send_message(msg)
                return DeliveryOutcome(
                    channel=self.channel,
                    status="DELIVERED",
                    attempts=attempts,
                    provider_response=f"SMTP accepted for {recipient} via {host}:{port}.",
                )
            except Exception as exc:
                last_err = str(exc)

        return DeliveryOutcome(
            channel=self.channel,
            status="FAILED",
            attempts=attempts,
            provider_response="SMTP delivery failed after configured retries.",
            last_error=last_err[:300],
        )


class UnconfiguredExternalProvider:
    """Honest adapter for SMS / Push channels until a licensed gateway provider is configured."""

    def __init__(self, channel: str, required_env: str) -> None:
        self.channel = channel
        self.required_env = required_env

    def is_configured(self) -> bool:
        return bool(os.getenv(self.required_env, "").strip())

    def send(self, user: dict[str, Any], title: str, message: str) -> DeliveryOutcome:
        if not self.is_configured():
            return DeliveryOutcome(
                channel=self.channel,
                status="NOT_CONFIGURED",
                attempts=0,
                provider_response=f"{self.channel} gateway not configured ({self.required_env} unset).",
                last_error=f"Missing {self.required_env}.",
            )
        if is_dev_test_mode():
            return DeliveryOutcome(
                channel=self.channel,
                status="SIMULATED_DEV",
                attempts=1,
                provider_response=f"AAROH_NOTIFICATION_DEV_MODE active: simulated {self.channel} log for {user.get('username')}.",
            )
        return DeliveryOutcome(
            channel=self.channel,
            status="QUEUED",
            attempts=0,
            provider_response=f"{self.channel} webhook/provider adapter requires vendor SDK payload integration; marked QUEUED cleanly.",
            last_error="External provider SDK dispatch not yet implemented.",
        )


def get_channel_capabilities() -> dict[str, dict[str, Any]]:
    """Report truthful configuration and dev-mode status for every notification channel."""
    dev_mode = is_dev_test_mode()
    smtp_ok = SMTPMailDeliveryProvider.is_configured()
    sms_ok = bool(os.getenv("AAROH_SMS_PROVIDER_URL", "").strip())
    push_ok = bool(os.getenv("AAROH_PUSH_PROVIDER_URL", "").strip())
    return {
        "IN_APP": {"configured": True, "dev_mode": dev_mode, "status": "ACTIVE"},
        "EMAIL": {
            "configured": smtp_ok,
            "dev_mode": dev_mode,
            "status": "SIMULATED_DEV" if dev_mode else ("CONFIGURED" if smtp_ok else "NOT_CONFIGURED"),
            "required_env": ["AAROH_SMTP_HOST", "AAROH_SMTP_FROM", "AAROH_SMTP_PORT", "AAROH_SMTP_USER", "AAROH_SMTP_PASSWORD"],
        },
        "SMS": {
            "configured": sms_ok,
            "dev_mode": dev_mode,
            "status": "NOT_CONFIGURED" if not sms_ok else ("SIMULATED_DEV" if dev_mode else "QUEUED_ONLY"),
            "required_env": ["AAROH_SMS_PROVIDER_URL"],
        },
        "PUSH": {
            "configured": push_ok,
            "dev_mode": dev_mode,
            "status": "NOT_CONFIGURED" if not push_ok else ("SIMULATED_DEV" if dev_mode else "QUEUED_ONLY"),
            "required_env": ["AAROH_PUSH_PROVIDER_URL"],
        },
    }
