"""Small pure-Python config helpers used by the CLI and API factories."""

from __future__ import annotations

import logging

from local_ai_hub.config import SensitiveQueryFilter, configure_logging, installer_data_dir


def test_sensitive_query_filter_masks_tuple_args_and_messages() -> None:
    flt = SensitiveQueryFilter()
    record = logging.LogRecord("test", logging.INFO, __file__, 1, "GET %s", ("/api?token=abc123&x=1",), None)
    assert flt.filter(record) is True
    assert record.args == ("/api?token=***&x=1",)

    message_record = logging.LogRecord("test", logging.INFO, __file__, 2, "open /v1?api_key=sk-secret", (), None)
    assert flt.filter(message_record) is True
    assert "sk-secret" not in message_record.msg
    assert "api_key=***" in message_record.msg

    plain = logging.LogRecord("test", logging.INFO, __file__, 3, "no secrets here", (), None)
    assert flt.filter(plain) is True
    assert plain.msg == "no secrets here"


def test_configure_logging_accepts_names_and_falls_back_to_info(monkeypatch) -> None:
    monkeypatch.delenv("LAH_LOG_LEVEL", raising=False)
    assert configure_logging("debug") == logging.DEBUG
    assert configure_logging("not-a-level") == logging.INFO
    assert configure_logging(logging.WARNING) == logging.WARNING
    # Calling twice must not duplicate the sensitive-query filter.
    configure_logging("INFO")
    configure_logging("INFO")
    filters = [f for f in logging.getLogger("uvicorn.access").filters if isinstance(f, SensitiveQueryFilter)]
    assert len(filters) == 1


def test_installer_data_dir_is_ignored_in_source_mode() -> None:
    assert installer_data_dir(frozen=False) is None
