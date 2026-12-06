import pytest

from backend import automation


@pytest.fixture(autouse=True)
def automation_sandbox(tmp_path, monkeypatch):
    """Alerts run inline, and the inbox and reports live in a temp folder, so tests never touch real files."""
    monkeypatch.setattr(automation, "ASYNC", False)
    monkeypatch.setattr(automation, "INBOX", str(tmp_path / "inbox"))
    monkeypatch.setattr(automation, "REPORTS", str(tmp_path / "reports"))
    for k in ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD"):
        monkeypatch.delenv(k, raising=False)
    yield
