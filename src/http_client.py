"""Prefer the requests library and keep a URLError-safe stdlib fallback."""

from __future__ import annotations

import socket
from typing import Any
from urllib import error as urlerror
from urllib import request as urlrequest


try:  # requests is the production HTTP client required by the project.
    import requests as requests
except ImportError:  # Offline/minimal Python installations can still use urllib.

    class RequestException(Exception):
        pass

    class Timeout(RequestException):
        pass

    class HTTPError(RequestException):
        pass

    class _FallbackResponse:
        def __init__(self, url: str, status: int, content: bytes, headers: Any) -> None:
            self.url = url
            self.status_code = status
            self.content = content
            self.headers = headers
            encoding = headers.get_content_charset() or "utf-8"
            self.text = content.decode(encoding, errors="replace")

        def raise_for_status(self) -> None:
            if self.status_code >= 400:
                raise HTTPError(f"HTTP status {self.status_code}")

    class _RequestsFacade:
        RequestException = RequestException
        Timeout = Timeout
        HTTPError = HTTPError

        @staticmethod
        def get(
            url: str,
            *,
            headers: dict[str, str] | None = None,
            timeout: float = 10.0,
            allow_redirects: bool = True,
        ) -> _FallbackResponse:
            del allow_redirects
            req = urlrequest.Request(url, headers=headers or {}, method="GET")
            try:
                with urlrequest.urlopen(req, timeout=timeout) as response:
                    return _FallbackResponse(
                        response.geturl(),
                        int(response.status),
                        response.read(),
                        response.headers,
                    )
            except socket.timeout as exc:
                raise Timeout("request timed out") from exc
            except urlerror.HTTPError as exc:
                raise HTTPError(f"HTTP status {exc.code}") from exc
            except urlerror.URLError as exc:
                if isinstance(exc.reason, (TimeoutError, socket.timeout)):
                    raise Timeout("request timed out") from exc
                raise RequestException("network request failed") from exc
            except (TimeoutError, OSError) as exc:
                raise RequestException("network request failed") from exc

    requests = _RequestsFacade()


__all__ = ["requests"]
