# -*- coding: utf-8 -*-
# Copyright 2026 Revenax Digital Services
# Author: Mohamed A. Abdallah
# Website: https://www.revenax.com
"""Optional Sentry initialization for the Jewellery Evaluator Odoo addon.

Guarded by ``SENTRY_DSN`` in the process environment so Odoo boots cleanly even
when Sentry is unconfigured or ``sentry-sdk`` is not installed in a minimal
environment.
"""

import logging
import os
import threading

_logger = logging.getLogger(__name__)

_DEFAULT_TRACES_SAMPLE_RATE = 0.1
_lock = threading.Lock()
_initialized = False
_warned_missing_sdk = False


def _parse_sample_rate(raw: str | None, default: float = _DEFAULT_TRACES_SAMPLE_RATE) -> float:
    """Parse a sample rate from env and clamp to [0.0, 1.0]."""
    if not raw:
        return default
    try:
        value = float(raw.strip())
    except (TypeError, ValueError):
        return default
    if value < 0.0:
        return 0.0
    if value > 1.0:
        return 1.0
    return value


def _load_sentry_sdk():
    """Return ``(sentry_sdk, LoggingIntegration_or_None)`` or ``(None, None)``."""
    global _warned_missing_sdk
    try:
        import sentry_sdk
    except ImportError:
        if not _warned_missing_sdk:
            _warned_missing_sdk = True
            _logger.warning("[sentry] SENTRY_DSN is set but sentry-sdk is not installed")
        return None, None

    try:
        from sentry_sdk.integrations.logging import LoggingIntegration
    except ImportError:
        LoggingIntegration = None  # noqa: N806
    return sentry_sdk, LoggingIntegration


def init_sentry(dsn: str | None = None, *, force: bool = False) -> bool:
    """Initialize Sentry if ``SENTRY_DSN`` is configured. Never raises.

    Returns ``True`` when Sentry is active, ``False`` otherwise.
    """
    global _initialized
    resolved_dsn = (dsn if dsn is not None else os.environ.get("SENTRY_DSN", "")).strip()
    if not resolved_dsn:
        return False

    with _lock:
        if _initialized and not force:
            return True

        sentry_sdk, logging_integration_cls = _load_sentry_sdk()
        if sentry_sdk is None:
            return False

        environment = (
            os.environ.get("SENTRY_ENVIRONMENT")
            or os.environ.get("ENV")
            or "production"
        ).strip()
        release = (os.environ.get("SENTRY_RELEASE") or "").strip() or None
        traces_sample_rate = _parse_sample_rate(os.environ.get("SENTRY_TRACES_SAMPLE_RATE"))

        kwargs: dict[str, object] = {
            "dsn": resolved_dsn,
            "environment": environment,
            "traces_sample_rate": traces_sample_rate,
            "send_default_pii": False,
        }
        if release:
            kwargs["release"] = release
        if logging_integration_cls is not None:
            kwargs["integrations"] = [
                logging_integration_cls(level=logging.INFO, event_level=logging.ERROR),
            ]

        try:
            sentry_sdk.init(**kwargs)
        except Exception as exc:
            _logger.warning("[sentry] failed to initialize Sentry: %s", exc)
            return False

        _initialized = True
        _logger.info("[sentry] initialized (environment=%s)", environment)
        return True


def capture_exception(exc: BaseException, **extras: object) -> str | None:
    """Capture an exception via Sentry if initialized. Never raises."""
    if not _initialized:
        return None
    try:
        import sentry_sdk

        if extras:
            scope_ctx = getattr(sentry_sdk, "new_scope", None) or getattr(
                sentry_sdk, "push_scope", None
            )
            if scope_ctx is not None:
                with scope_ctx() as scope:
                    for key, value in extras.items():
                        scope.set_extra(key, value)
                    event_id = sentry_sdk.capture_exception(exc)
                    return str(event_id) if event_id is not None else None
        event_id = sentry_sdk.capture_exception(exc)
        return str(event_id) if event_id is not None else None
    except Exception:
        return None
