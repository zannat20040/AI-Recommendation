from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    database_url: str = "postgresql+asyncpg://ai_recom:ai_recom@localhost:5432/ai_recom"
    redis_url: str = "redis://localhost:6379/0"
    mongo_url: str = "mongodb://localhost:27017"
    mongo_db: str = "ai_recom_logs"
    pinecone_api_key: str = ""
    pinecone_university_index: str = "university"
    pinecone_alumni_index: str = "alumni"
    firecrawl_api_key: str = ""
    firecrawl_base_url: str = "https://api.firecrawl.dev"
    llm_provider: str = "gemini"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.1-flash-lite"
    anthropic_api_key: str = ""
    anthropic_model: str = "claude-opus-4-8"
    pinecone_embed_model: str = "multilingual-e5-large"
    ocr_enabled: bool = True  # local Tesseract fallback for scanned/image-only PDFs
    tesseract_cmd: str = ""  # override path to tesseract.exe if it isn't on PATH
    pdf_storage_dir: str = "storage/pdfs"
    admin_cors_origins: str = "http://localhost:3000"  # comma-separated browser origins
    crm_shared_secret: str = (
        ""  # static server-to-server secret gating /crm, /submissions/*/verify,
    )
    # and /admin/submissions* -- must NEVER be sent to a browser; see app/core/auth.py


@lru_cache
def get_settings() -> Settings:
    return Settings()
