from datetime import timedelta
from typing import Annotated
from urllib.parse import quote

from app.ids import ChannelId
from app.policy import CapturePolicy
from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    db_host: str = "swecc-db-instance"
    db_port: int = 5432
    db_name: str = "swecc"
    db_user: str = "swecc"
    db_password: SecretStr = SecretStr("swecc_dev_password")

    rabbit_host: str = "swecc-rabbitmq-instance"
    rabbit_port: int = 5672
    rabbit_vhost: str = "/"
    knowledge_rabbit_user: str = "guest"
    knowledge_rabbit_pass: SecretStr = SecretStr("guest")

    knowledge_channel_ids: Annotated[frozenset[ChannelId], NoDecode] = frozenset()
    knowledge_minimum_membership_days: int = 7
    knowledge_opt_in_wait_hours: int = 24

    @field_validator("knowledge_channel_ids", mode="before")
    @classmethod
    def _split_channel_ids(cls, value: object) -> object:
        if isinstance(value, str):
            return frozenset(int(part) for part in value.split(",") if part.strip())
        return value

    @property
    def database_url(self) -> str:
        password = quote(self.db_password.get_secret_value(), safe="")
        return (
            f"postgresql+asyncpg://{self.db_user}:{password}"
            f"@{self.db_host}:{self.db_port}/{self.db_name}"
        )

    @property
    def amqp_url(self) -> str:
        password = quote(self.knowledge_rabbit_pass.get_secret_value(), safe="")
        vhost = quote(self.rabbit_vhost, safe="")
        return (
            f"amqp://{self.knowledge_rabbit_user}:{password}"
            f"@{self.rabbit_host}:{self.rabbit_port}/{vhost}"
        )

    @property
    def capture_policy(self) -> CapturePolicy:
        return CapturePolicy(
            watched_channels=self.knowledge_channel_ids,
            minimum_membership=timedelta(days=self.knowledge_minimum_membership_days),
            opt_in_wait=timedelta(hours=self.knowledge_opt_in_wait_hours),
        )
