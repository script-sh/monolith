from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field

class Settings(BaseSettings):
    backend_port: int = Field(alias="BACKEND_PORT", default=8080) 

    model_config = SettingsConfigDict(env_file=".env", xtra="forbid")

settings = Settings()