"""Google sign-in through Supabase: check the access token the browser sends."""

import asyncio
from uuid import UUID

import jwt


class InvalidToken(Exception):
    """Garbled, forged, expired, or issued to someone else."""


class KeysUnavailable(Exception):
    """The project's public signing keys couldn't be fetched."""


class TokenVerifier:
    """Verifies Supabase access tokens against the project's published signing keys."""

    def __init__(self, supabase_url: str) -> None:
        self._issuer = f"{supabase_url.rstrip('/')}/auth/v1"
        # Refetches the keys every 10 minutes; an unknown key ID refetches at most once a minute.
        self._keys = jwt.PyJWKClient(
            f"{self._issuer}/.well-known/jwks.json", lifespan=600, timeout=5, cooldown_duration=60
        )

    async def user_id(self, token: str) -> UUID:
        try:
            key = await asyncio.to_thread(self._keys.get_signing_key_from_jwt, token)
        except (jwt.PyJWKClientConnectionError, ValueError) as exc:  # Unreachable, or not JSON.
            raise KeysUnavailable from exc
        except jwt.PyJWTError as exc:
            raise InvalidToken from exc
        try:
            claims = jwt.decode(
                token,
                key,
                algorithms=["ES256"],  # Supabase's signing algorithm; no other is accepted.
                audience="authenticated",
                issuer=self._issuer,
                leeway=30,  # Clock drift between Supabase and this server.
                options={"require": ["exp", "iat", "sub"]},
            )
            if claims.get("is_anonymous"):
                raise InvalidToken("Anonymous sessions can't use AI search.")
            return UUID(claims["sub"])
        except (jwt.PyJWTError, ValueError) as exc:
            raise InvalidToken from exc
