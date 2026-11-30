# -*- coding: utf-8 -*-
# Copyright 2026 Revenax Digital Services
# Author: Mohamed A. Abdallah
# Website: https://www.revenax.com
"""Tests for the guarded Sentry setup module."""

import importlib.util
import os
import sys
import types

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
_spec = importlib.util.spec_from_file_location(
    "sentry_setup", os.path.join(_ROOT, "jewellery_evaluator", "sentry_setup.py")
)
assert _spec is not None and _spec.loader is not None
sentry_setup = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sentry_setup)


def _reset_state(monkeypatch):
    monkeypatch.setattr(sentry_setup, "_initialized", False)
    monkeypatch.setattr(sentry_setup, "_warned_missing_sdk", False)


def _make_fake_sdk():
    calls = []
    captured = []

    sdk = types.ModuleType("sentry_sdk")

    def _init(**kwargs):
        calls.append(kwargs)

    def _capture_exception(exc):
        captured.append((exc, {}))
        return "event-123"

    sdk.init = _init
    sdk.capture_exception = _capture_exception

    integrations_pkg = types.ModuleType("sentry_sdk.integrations")
    logging_mod = types.ModuleType("sentry_sdk.integrations.logging")

    class LoggingIntegration:
        def __init__(self, level=None, event_level=None):
            self.level = level
            self.event_level = event_level

    logging_mod.LoggingIntegration = LoggingIntegration
    integrations_pkg.logging = logging_mod
    sdk.integrations = integrations_pkg
    return sdk, integrations_pkg, logging_mod, calls, captured


def test_unset_dsn_does_not_initialize(monkeypatch):
    _reset_state(monkeypatch)
    monkeypatch.delenv("SENTRY_DSN", raising=False)
    assert sentry_setup.init_sentry() is False

    monkeypatch.setenv("SENTRY_DSN", "   ")
    assert sentry_setup.init_sentry() is False


def test_initializes_with_env_dsn(monkeypatch):
    _reset_state(monkeypatch)
    sdk, integrations_pkg, logging_mod, calls, _ = _make_fake_sdk()
    monkeypatch.setitem(sys.modules, "sentry_sdk", sdk)
    monkeypatch.setitem(sys.modules, "sentry_sdk.integrations", integrations_pkg)
    monkeypatch.setitem(sys.modules, "sentry_sdk.integrations.logging", logging_mod)
    monkeypatch.setenv("SENTRY_DSN", "https://examplePublicKey@o0.ingest.sentry.io/0")
    monkeypatch.setenv("SENTRY_ENVIRONMENT", "staging")
    monkeypatch.setenv("SENTRY_TRACES_SAMPLE_RATE", "0.25")
    monkeypatch.setenv("SENTRY_RELEASE", "19.0.4.4.0")

    assert sentry_setup.init_sentry() is True
    assert len(calls) == 1
    assert calls[0]["dsn"] == "https://examplePublicKey@o0.ingest.sentry.io/0"
    assert calls[0]["environment"] == "staging"
    assert calls[0]["traces_sample_rate"] == 0.25
    assert calls[0]["release"] == "19.0.4.4.0"
    assert calls[0]["send_default_pii"] is False
    assert len(calls[0]["integrations"]) == 1

    # Idempotent when already initialized
    assert sentry_setup.init_sentry() is True
    assert len(calls) == 1


def test_invalid_sample_rate_falls_back_to_default(monkeypatch):
    _reset_state(monkeypatch)
    sdk, integrations_pkg, logging_mod, calls, _ = _make_fake_sdk()
    monkeypatch.setitem(sys.modules, "sentry_sdk", sdk)
    monkeypatch.setitem(sys.modules, "sentry_sdk.integrations", integrations_pkg)
    monkeypatch.setitem(sys.modules, "sentry_sdk.integrations.logging", logging_mod)
    monkeypatch.setenv("SENTRY_DSN", "https://examplePublicKey@o0.ingest.sentry.io/0")
    monkeypatch.setenv("SENTRY_TRACES_SAMPLE_RATE", "not-a-number")

    assert sentry_setup.init_sentry() is True
    assert calls[0]["traces_sample_rate"] == 0.1


def test_missing_sdk_returns_false_cleanly(monkeypatch):
    _reset_state(monkeypatch)
    monkeypatch.setitem(sys.modules, "sentry_sdk", None)
    monkeypatch.setenv("SENTRY_DSN", "https://examplePublicKey@o0.ingest.sentry.io/0")

    assert sentry_setup.init_sentry() is False


def test_capture_exception_guards_uninitialized_and_errors(monkeypatch):
    _reset_state(monkeypatch)
    err = RuntimeError("boom")
    assert sentry_setup.capture_exception(err) is None

    sdk, integrations_pkg, logging_mod, _, captured = _make_fake_sdk()
    monkeypatch.setitem(sys.modules, "sentry_sdk", sdk)
    monkeypatch.setitem(sys.modules, "sentry_sdk.integrations", integrations_pkg)
    monkeypatch.setitem(sys.modules, "sentry_sdk.integrations.logging", logging_mod)
    monkeypatch.setenv("SENTRY_DSN", "https://examplePublicKey@o0.ingest.sentry.io/0")
    assert sentry_setup.init_sentry() is True
    assert sentry_setup.capture_exception(err) == "event-123"
    assert captured[0][0] is err
