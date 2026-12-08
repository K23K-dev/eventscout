from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="EVENTSCOUT_",
        env_file=Path(__file__).resolve().parents[1] / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]
    database_url: SecretStr | None = None
    openai_api_key: SecretStr | None = None
    pinecone_api_key: SecretStr | None = None
    pinecone_index: str = "eventscout"
    openai_model: str = "gpt-6-luna"
    supabase_url: str | None = None

    def missing(self, *names: str) -> list[str]:
        return [
            f"EVENTSCOUT_{name.upper()}"
            for name in names
            if (value := getattr(self, name)) is None or not value.get_secret_value().strip()
        ]

    @asynccontextmanager
    async def connect(self) -> AsyncGenerator[AsyncConnection[dict[str, Any]]]:
        if self.database_url is None or not self.database_url.get_secret_value().strip():
            raise RuntimeError("Set EVENTSCOUT_DATABASE_URL before using event storage.")
        async with await AsyncConnection[dict[str, Any]].connect(
            self.database_url.get_secret_value(),
            autocommit=True,
            row_factory=dict_row,
            connect_timeout=5,
        ) as connection:
            yield connection
