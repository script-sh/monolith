from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    backend_port: int = Field(default=8000, alias="BACKEND_PORT")

    model_config = SettingsConfigDict(env_file=".env", extra="forbid")


settings = Settings()
