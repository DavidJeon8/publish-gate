from abc import ABC, abstractmethod

from .models import Platform, StoredToken


class TokenRepository(ABC):
    @abstractmethod
    def save(self, token: StoredToken) -> None:
        raise NotImplementedError

    @abstractmethod
    def get(self, platform: Platform) -> StoredToken | None:
        raise NotImplementedError

    @abstractmethod
    def delete(self, platform: Platform) -> None:
        raise NotImplementedError

    def delete_for_account(self, platform: Platform, account_id: str) -> bool:
        """Delete one platform connection only when its account ID matches."""
        token = self.get(platform)
        if token is None or token.account_id != account_id:
            return False
        self.delete(platform)
        return True


class MemoryTokenRepository(TokenRepository):
    def __init__(self):
        self.tokens: dict[Platform, StoredToken] = {}

    def save(self, token: StoredToken) -> None:
        self.tokens[token.platform] = token

    def get(self, platform: Platform) -> StoredToken | None:
        return self.tokens.get(platform)

    def delete(self, platform: Platform) -> None:
        self.tokens.pop(platform, None)

    def delete_for_account(self, platform: Platform, account_id: str) -> bool:
        token = self.tokens.get(platform)
        if token is None or token.account_id != account_id:
            return False
        self.tokens.pop(platform, None)
        return True
