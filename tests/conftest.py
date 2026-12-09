"""Shared test setup: a fixed audit key, so no test reads or creates a key file on this machine."""
import pytest

TEST_AUDIT_KEY = "11" * 32


@pytest.fixture(autouse=True)
def _audit_key(monkeypatch):
    monkeypatch.setenv("BCC_AUDIT_KEY", TEST_AUDIT_KEY)
    monkeypatch.delenv("BCC_AUDIT_KEY_FILE", raising=False)
    monkeypatch.delenv("BCC_LOCAL_ONLY", raising=False)
    monkeypatch.delenv("BCC_HANDOFF_NUMBER", raising=False)
