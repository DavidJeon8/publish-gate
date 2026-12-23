import os
from datetime import datetime, timedelta, timezone

from .models import Platform, PublishErrorCategory, StoredToken
from .tokens import TokenRepository
from .transport import MetaProviderError, MetaTransport


class MetaAuthService:
    def __init__(self, token_repository: TokenRepository, transport: MetaTransport | None = None):
        self.tokens = token_repository
        self.transport = transport or MetaTransport()

    def require_token(self, platform: Platform) -> StoredToken:
        token = self.tokens.get(platform)
        if token is None:
            raise MetaProviderError(PublishErrorCategory.AUTH_REQUIRED)
        now = datetime.now(timezone.utc)
        if token.expires_at and token.expires_at <= now:
            raise MetaProviderError(PublishErrorCategory.TOKEN_EXPIRED)
        if token.expires_at and token.expires_at <= now + timedelta(days=7):
            token = self._refresh(token)
        return token

    def _refresh(self, token: StoredToken) -> StoredToken:
        if token.platform is Platform.INSTAGRAM:
            url = "https://graph.instagram.com/refresh_access_token"
            grant_type = "ig_refresh_token"
        else:
            url = "https://graph.threads.net/refresh_access_token"
            grant_type = "th_refresh_token"
        refreshed = self.transport.request(
            "GET",
            url,
            params={"grant_type": grant_type, "access_token": token.access_token},
        )
        access_token = str(refreshed.get("access_token", token.access_token))
        expires_in = int(refreshed.get("expires_in", 0) or 0)
        if not expires_in:
            raise MetaProviderError(PublishErrorCategory.TOKEN_EXPIRED)
        updated = token.model_copy(update={
            "access_token": access_token,
            "expires_at": datetime.now(timezone.utc) + timedelta(seconds=expires_in),
            "updated_at": datetime.now(timezone.utc),
        })
        self.tokens.save(updated)
        return updated


def _instagram_version() -> str:
    return os.getenv("META_INSTAGRAM_API_VERSION", "v26.0")


def _threads_version() -> str:
    return os.getenv("META_THREADS_API_VERSION", "v1.0")
