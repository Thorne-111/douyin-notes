"""Shared error constants and helpers for the note pipeline."""

from __future__ import annotations

from typing import Any


INVALID_INPUT = "invalid_input"
INVALID_URL = "invalid_url"
INVALID_AWEME_ID = "invalid_aweme_id"
INVALID_METADATA = "invalid_metadata"
INVALID_DATE = "invalid_date"
INVALID_CATEGORY = "invalid_category"
RESOLVE_ERROR = "resolve_error"
NETWORK_ERROR = "network_error"
NETWORK_TIMEOUT = "network_timeout"
HTTP_ERROR = "http_error"
METADATA_NOT_FOUND = "metadata_not_found"
PAGE_TEXT_NOT_FOUND = "page_text_not_found"
PARSE_ERROR = "parse_error"
FILE_ERROR = "file_error"
BROWSER_ERROR = "browser_error"
ASR_ERROR = "asr_error"
SUMMARY_ERROR = "summary_error"


def error_result(error_type: str, message: str, **details: Any) -> dict[str, Any]:
    """Build the stable error shape returned by public operations."""

    result: dict[str, Any] = {
        "ok": False,
        "error_type": str(error_type),
        "message": str(message),
    }
    result.update(details)
    return result
