import logging
import re
from typing import Any

import httpx

from .models import PublishErrorCategory


logger = logging.getLogger(__name__)


class MetaProviderError(RuntimeError):
    def __init__(
        self,
        category: PublishErrorCategory,
        *,
        code: int | None = None,
        subcode: int | None = None,
        ambiguous: bool = False,
        diagnostic: dict[str, Any] | None = None,
    ):
        super().__init__(category.value)
        self.category = category
        self.code = code
        self.subcode = subcode
        self.ambiguous = ambiguous
        self.diagnostic = diagnostic or {
            "http_status": None,
            "error_type": None,
            "error_message": None,
            "error_code": code,
            "error_subcode": subcode,
            "is_transient": None,
            "error_user_title": None,
            "error_user_msg": None,
            "fbtrace_id": None,
            "ambiguous": ambiguous,
        }


class MetaTransport:
    def __init__(self, client: httpx.Client | None = None):
        self.client = client or httpx.Client(timeout=30, follow_redirects=False)

    def request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        json: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        try:
            response = self.client.request(
                method,
                url,
                params=params,
                data=data,
                headers=headers,
                json=json,
            )
        except httpx.TimeoutException as error:
            raise MetaProviderError(
                PublishErrorCategory.PROVIDER_UNAVAILABLE,
                ambiguous=method.upper() != "GET",
                diagnostic=self._network_diagnostic(
                    "timeout",
                    ambiguous=method.upper() != "GET",
                ),
            ) from error
        except httpx.HTTPError as error:
            raise MetaProviderError(
                PublishErrorCategory.PROVIDER_UNAVAILABLE,
                ambiguous=method.upper() != "GET",
                diagnostic=self._network_diagnostic(
                    "network_error",
                    ambiguous=method.upper() != "GET",
                ),
            ) from error
        if response.status_code >= 400:
            category = self._safe_error_category(response)
            code, subcode = self._safe_error_codes(response)
            diagnostic = self._safe_error_diagnostic(response)
            ambiguous = method.upper() != "GET" and response.status_code >= 500
            diagnostic["ambiguous"] = ambiguous
            logger.warning(
                "Meta request rejected method=%s path=%s status=%s category=%s code=%s subcode=%s detail=%s",
                method.upper(),
                response.request.url.path,
                response.status_code,
                category.value,
                code,
                subcode,
                diagnostic["error_message"] or "unavailable",
            )
            raise MetaProviderError(
                category,
                code=code,
                subcode=subcode,
                ambiguous=ambiguous,
                diagnostic=diagnostic,
            )
        try:
            body = response.json()
        except ValueError as error:
            raise MetaProviderError(
                PublishErrorCategory.PROVIDER_UNAVAILABLE,
                ambiguous=method.upper() != "GET",
            ) from error
        if not isinstance(body, dict):
            raise MetaProviderError(
                PublishErrorCategory.PROVIDER_UNAVAILABLE,
                ambiguous=method.upper() != "GET",
            )
        return body

    @staticmethod
    def _safe_error_category(response: httpx.Response) -> PublishErrorCategory:
        try:
            body = response.json()
        except ValueError:
            return PublishErrorCategory.PROVIDER_UNAVAILABLE
        error = body.get("error") if isinstance(body, dict) else None
        code = error.get("code") if isinstance(error, dict) else None
        subcode = error.get("error_subcode") if isinstance(error, dict) else None
        if response.status_code == 429:
            return PublishErrorCategory.RATE_LIMITED
        if response.status_code == 401:
            return PublishErrorCategory.TOKEN_EXPIRED
        if response.status_code == 403:
            return PublishErrorCategory.PERMISSION_DENIED
        if code in {190} or subcode in {458, 459, 460, 463, 464, 467}:
            return PublishErrorCategory.TOKEN_EXPIRED
        if code in {10, 200, 294}:
            return PublishErrorCategory.PERMISSION_DENIED
        if code in {4, 17, 32, 613}:
            return PublishErrorCategory.RATE_LIMITED
        return PublishErrorCategory.PUBLISH_FAILED

    @staticmethod
    def _safe_error_codes(response: httpx.Response) -> tuple[int | None, int | None]:
        try:
            body = response.json()
        except ValueError:
            return None, None
        error = body.get("error") if isinstance(body, dict) else None
        if not isinstance(error, dict):
            return None, None
        code = error.get("code")
        subcode = error.get("error_subcode")
        return (
            code if isinstance(code, int) and not isinstance(code, bool) else None,
            subcode if isinstance(subcode, int) and not isinstance(subcode, bool) else None,
        )

    @staticmethod
    def _safe_error_diagnostic(response: httpx.Response) -> dict[str, Any]:
        try:
            body = response.json()
        except ValueError:
            body = {}
        error = body.get("error") if isinstance(body, dict) else None
        if not isinstance(error, dict):
            error = {}
        code = error.get("code")
        subcode = error.get("error_subcode")
        is_transient = error.get("is_transient")
        return {
            "http_status": response.status_code,
            "error_type": MetaTransport._safe_text(error.get("type"), 120),
            "error_message": MetaTransport._safe_text(error.get("message"), 500),
            "error_code": code if isinstance(code, int) and not isinstance(code, bool) else None,
            "error_subcode": (
                subcode if isinstance(subcode, int) and not isinstance(subcode, bool) else None
            ),
            "is_transient": is_transient if isinstance(is_transient, bool) else None,
            "error_user_title": MetaTransport._safe_text(error.get("error_user_title"), 200),
            "error_user_msg": MetaTransport._safe_text(error.get("error_user_msg"), 500),
            "fbtrace_id": MetaTransport._safe_identifier(error.get("fbtrace_id")),
            "ambiguous": False,
        }

    @staticmethod
    def _safe_text(value: object, maximum: int) -> str | None:
        if not isinstance(value, str):
            return None
        redacted = re.sub(r"https?://\S+", "[URL]", value)
        redacted = re.sub(
            r"(?i)(access[_ -]?token|signature|secret)([=:\s]+)[^\s,;]+",
            r"\1\2[REDACTED]",
            redacted,
        )
        normalized = " ".join(redacted.split())[:maximum]
        return normalized or None

    @staticmethod
    def _safe_identifier(value: object) -> str | None:
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", value):
            return None
        return value

    @staticmethod
    def _network_diagnostic(kind: str, *, ambiguous: bool) -> dict[str, Any]:
        return {
            "http_status": None,
            "error_type": kind,
            "error_message": None,
            "error_code": None,
            "error_subcode": None,
            "is_transient": True,
            "error_user_title": None,
            "error_user_msg": None,
            "fbtrace_id": None,
            "ambiguous": ambiguous,
        }
