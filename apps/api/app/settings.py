from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

EMBEDDING_MODEL = "text-embedding-3-small"
NAMESPACE = "events"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="EVENTSCOUT_",
        env_file=Path(__file__).resolve().parents[1] / ".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        hide_input_in_errors=True,
        extra="ignore",
    )

    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]
    database_url: SecretStr
    openai_api_key: SecretStr
    pinecone_api_key: SecretStr
    pinecone_index: str = "eventscout"
    openai_model: str = "gpt-6-luna"
    supabase_url: str | None = None

    @asynccontextmanager
    async def connect(self) -> AsyncIterator[AsyncConnection[dict[str, Any]]]:
        connection = await AsyncConnection[dict[str, Any]].connect(
            self.database_url.get_secret_value(),
            autocommit=True,
            row_factory=dict_row,
            connect_timeout=5,
        )
        async with connection:
            yield connection
