from pydantic_settings import BaseSettings

class Settings(BaseSettings):
    # Supabase
    supabase_url: str
    supabase_service_key: str
    database_url: str

    # Resend
    resend_api_key: str = ""
    resend_from_domain: str = "medplatform.io"
    resend_from_name: str = "MEDPLATFORM"
    resend_webhook_secret: str = ""

    # Gemini
    gemini_api_key: str

    # Redis + Celery
    redis_url: str = "redis://localhost:6379/0"

    # Service
    environment: str = "development"
    log_level: str = "INFO"
    email_marketing_url: str = "http://localhost:8004"

    # b2b_prospector (to fetch clinic data)
    b2b_prospector_url: str = "http://localhost:8000"

    class Config:
        env_file = ".env"

settings = Settings()
