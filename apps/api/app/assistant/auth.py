import asyncio
from uuid import UUID

import jwt


class InvalidToken(Exception):
    pass


class KeysUnavailable(Exception):
    pass


class TokenVerifier:
    def __init__(self, supabase_url: str) -> None:
        self._issuer = f"{supabase_url.rstrip('/')}/auth/v1"
        self._keys = jwt.PyJWKClient(
            f"{self._issuer}/.well-known/jwks.json", lifespan=600, timeout=5, cooldown_duration=60
        )

    async def user_id(self, token: str) -> UUID:
        try:
            key = await asyncio.to_thread(self._keys.get_signing_key_from_jwt, token)
        except (jwt.PyJWKClientConnectionError, ValueError) as exc:
            raise KeysUnavailable from exc
        except jwt.PyJWTError as exc:
            raise InvalidToken from exc
        try:
            claims = jwt.decode(
                token,
                key,
                algorithms=["ES256"],
                audience="authenticated",
                issuer=self._issuer,
                leeway=30,
                options={"require": ["exp", "iat", "sub"]},
            )
            if claims.get("is_anonymous"):
                raise InvalidToken("Anonymous sessions can't use AI search.")
            return UUID(claims["sub"])
        except (jwt.PyJWTError, ValueError) as exc:
            raise InvalidToken from exc
