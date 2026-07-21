from pydantic import Field, SecretStr, computed_field
from pydantic_settings import BaseSettings, SettingsConfigDict


class DatabaseSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    host: str = Field(default="localhost", alias="POSTGRES_HOST")
    port: int = Field(default=5432, alias="POSTGRES_PORT")
    user: str = Field(default="monolith", alias="POSTGRES_USER")
    password: SecretStr = Field(default=SecretStr("monolith"), alias="POSTGRES_PASSWORD")
    db: str = Field(default="monolith", alias="POSTGRES_DB")

    @computed_field  # type: ignore[prop-decorator]
    @property
    def url(self) -> str:
        return (
            f"postgresql+psycopg://{self.user}:{self.password.get_secret_value()}"
            f"@{self.host}:{self.port}/{self.db}"
        )


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    backend_port: int = Field(default=8000, alias="BACKEND_PORT")
    database: DatabaseSettings = Field(default_factory=DatabaseSettings)


settings = Settings()
