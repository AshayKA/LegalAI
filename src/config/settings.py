"""
Centralised settings for Catalyst Legal AI.

All values are loaded from `.env` (via python-dotenv) with sensible defaults.
Read via `get_settings()` from anywhere in the codebase. Singleton-cached so
importing modules don't re-parse the env file on every call.
"""
from __future__ import annotations

import logging
import os
from functools import lru_cache
from pathlib import Path
from typing import Literal, Optional

from dotenv import load_dotenv
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env", override=False)


def _env(key: str, default: Optional[str] = None) -> Optional[str]:
    v = os.getenv(key)
    return v if v not in (None, "") else default


def _env_int(key: str, default: int) -> int:
    try:
        return int(_env(key, str(default)))
    except (TypeError, ValueError):
        return default


def _env_float(key: str, default: float) -> float:
    try:
        return float(_env(key, str(default)))
    except (TypeError, ValueError):
        return default


def _env_bool(key: str, default: bool) -> bool:
    v = _env(key)
    if v is None:
        return default
    return v.strip().lower() in ("1", "true", "yes", "y", "on")


class LLMSettings(BaseModel):
    # "genai_hub" routes through the Volvo GenAI Hub gateway (same as patent).
    # "azure_openai" is plain Azure OpenAI. "openai", "anthropic", "gemini" are
    # stubs ready to be wired up.
    provider: Literal["genai_hub", "azure_openai", "openai", "anthropic", "gemini"] = "genai_hub"

    # LLM endpoint + key (works for both GenAI Hub and plain Azure OpenAI;
    # GenAI Hub uses the same Azure SDK, just with a Volvo gateway URL.)
    azure_api_key: Optional[str] = None
    azure_endpoint: Optional[str] = None
    azure_api_version: str = "2024-10-21"
    azure_deployment: str = "gpt-4o-mini_dz-eu_2024-07-08"

    # Embeddings — GenAI Hub uses a SEPARATE api_version (2025-01-01-preview)
    azure_embedding_deployment: str = "text-embedding-3-large_rg-swc_3"
    azure_embedding_api_version: str = "2025-01-01-preview"
    azure_embedding_dimensions: int = 3072

    # Gemini / OpenAI-direct (used when provider == "gemini" or "openai").
    # Gemini is reached through its OpenAI-compatible endpoint, so the same
    # OpenAI SDK call sites work unchanged — only the client construction differs.
    google_api_key: Optional[str] = None
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai/"

    # Generic LLM tuning
    max_tokens: int = 4096
    temperature: float = 0.1
    analysis_temperature: float = 0.0
    chat_temperature: float = 0.2


class RAGSettings(BaseModel):
    chunk_size: int = 1000
    chunk_overlap: int = 150
    dense_top_k: int = 20
    sparse_top_k: int = 20
    final_top_k: int = 8
    mmr_lambda: float = 0.5
    use_reranker: bool = False
    reranker_model: str = "cross-encoder/ms-marco-MiniLM-L-6-v2"
    use_query_expansion: bool = True


class IngestionSettings(BaseModel):
    use_ocr_fallback: bool = True
    ocr_min_text_length: int = 50
    max_file_mb: int = 25


class StorageSettings(BaseModel):
    data_dir: Path = PROJECT_ROOT / "data"
    uploads_dir: Path = PROJECT_ROOT / "data" / "uploads"
    reports_dir: Path = PROJECT_ROOT / "data" / "reports"
    vectorstore_dir: Path = PROJECT_ROOT / "data" / "vectorstore"
    cache_dir: Path = PROJECT_ROOT / "data" / "cache"
    sqlite_db_path: Path = PROJECT_ROOT / "data" / "app.db"


class WebSettings(BaseModel):
    host: str = "127.0.0.1"
    port: int = 5000
    debug: bool = True
    behind_proxy: bool = False     # True when running behind Caddy/nginx


class AuthSettings(BaseModel):
    secret_key: str = "dev-insecure-change-me"
    users_json_path: Path = PROJECT_ROOT / "data" / "users.json"
    free_doc_limit: int = 5
    admin_email: Optional[str] = None
    admin_password: str = "ChangeMe123!"
    session_days: int = 14
    cookie_secure: bool = False     # True in production (HTTPS-only cookie)
    # Google OAuth ("Sign in with Google") — optional; button hidden if unset.
    google_client_id: str = ""
    google_client_secret: str = ""
    # SMTP for password-reset emails — optional; reset disabled if unset.
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""

    @property
    def oauth_enabled(self) -> bool:
        return bool(self.google_client_id and self.google_client_secret)

    @property
    def email_enabled(self) -> bool:
        return bool(self.smtp_host and self.smtp_user and self.smtp_password)


class ContactSettings(BaseModel):
    # Manual-billing channel until Razorpay is live: users tap through to
    # WhatsApp to upgrade, then an admin raises their doc limit.
    whatsapp_number: str = ""       # digits only incl. country code, e.g. 919880664435
    whatsapp_message: str = "Hi, I'd like to upgrade my Catalyst LegalAI account."
    support_email: str = ""         # shown on the Contact page; falls back to admin email
    company_name: str = "Catalyst Digi Solutions"


class Settings(BaseModel):
    project_root: Path = PROJECT_ROOT
    llm: LLMSettings = Field(default_factory=LLMSettings)
    rag: RAGSettings = Field(default_factory=RAGSettings)
    ingestion: IngestionSettings = Field(default_factory=IngestionSettings)
    storage: StorageSettings = Field(default_factory=StorageSettings)
    web: WebSettings = Field(default_factory=WebSettings)
    auth: AuthSettings = Field(default_factory=AuthSettings)
    contact: ContactSettings = Field(default_factory=ContactSettings)
    log_level: str = "INFO"
    log_file: Optional[Path] = PROJECT_ROOT / "data" / "app.log"

    def ensure_dirs(self) -> None:
        for d in (
            self.storage.data_dir,
            self.storage.uploads_dir,
            self.storage.reports_dir,
            self.storage.vectorstore_dir,
            self.storage.cache_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)


def _build_settings() -> Settings:
    # Both naming schemes are honoured so swapping providers is mechanical:
    #   - GenAI Hub uses GENAIHUB_API_KEY / OPENAI_SDK_ENDPOINT / LLM_MODEL_NAME
    #     / AZURE_EMBED_DEPLOYMENT / AZURE_EMBED_API_VERSION (the patent project's names)
    #   - Plain Azure OpenAI uses AZURE_OPENAI_API_KEY / AZURE_OPENAI_ENDPOINT
    #     / AZURE_OPENAI_DEPLOYMENT / AZURE_OPENAI_EMBEDDING_DEPLOYMENT
    llm = LLMSettings(
        provider=_env("LLM_PROVIDER", "genai_hub"),  # type: ignore[arg-type]
        azure_api_key=(
            _env("GENAIHUB_API_KEY") or _env("AZURE_OPENAI_API_KEY")
        ),
        azure_endpoint=(
            _env("OPENAI_SDK_ENDPOINT") or _env("AZURE_OPENAI_ENDPOINT")
        ),
        azure_api_version=_env("AZURE_OPENAI_API_VERSION", "2024-10-21"),
        azure_deployment=(
            _env("LLM_MODEL_NAME")
            or _env("AZURE_OPENAI_DEPLOYMENT")
            or "gpt-4o-mini_dz-eu_2024-07-08"
        ),
        azure_embedding_deployment=(
            _env("AZURE_EMBED_DEPLOYMENT")
            or _env("AZURE_OPENAI_EMBEDDING_DEPLOYMENT")
            or "text-embedding-3-large_rg-swc_3"
        ),
        azure_embedding_api_version=(
            _env("AZURE_EMBED_API_VERSION")
            or _env("AZURE_OPENAI_API_VERSION")
            or "2025-01-01-preview"
        ),
        azure_embedding_dimensions=_env_int(
            "AZURE_EMBED_DIMENSIONS",
            _env_int("AZURE_OPENAI_EMBEDDING_DIMENSIONS", 3072),
        ),
        google_api_key=(_env("GOOGLE_API_KEY") or _env("GEMINI_API_KEY")),
        gemini_base_url=_env(
            "GEMINI_BASE_URL",
            "https://generativelanguage.googleapis.com/v1beta/openai/",
        ),
        max_tokens=_env_int("LLM_MAX_TOKENS", 4096),
        temperature=_env_float("LLM_TEMPERATURE", 0.1),
        analysis_temperature=_env_float("LLM_ANALYSIS_TEMPERATURE", 0.0),
        chat_temperature=_env_float("LLM_CHAT_TEMPERATURE", 0.2),
    )

    rag = RAGSettings(
        chunk_size=_env_int("RAG_CHUNK_SIZE", 1000),
        chunk_overlap=_env_int("RAG_CHUNK_OVERLAP", 150),
        dense_top_k=_env_int("RAG_DENSE_TOP_K", 20),
        sparse_top_k=_env_int("RAG_SPARSE_TOP_K", 20),
        final_top_k=_env_int("RAG_FINAL_TOP_K", 8),
        mmr_lambda=_env_float("RAG_MMR_LAMBDA", 0.5),
        use_reranker=_env_bool("RAG_USE_RERANKER", False),
        reranker_model=_env(
            "RAG_RERANKER_MODEL", "cross-encoder/ms-marco-MiniLM-L-6-v2"
        ),
        use_query_expansion=_env_bool("RAG_USE_QUERY_EXPANSION", True),
    )

    ingestion = IngestionSettings(
        use_ocr_fallback=_env_bool("INGEST_USE_OCR_FALLBACK", True),
        ocr_min_text_length=_env_int("INGEST_OCR_MIN_TEXT_LENGTH", 50),
        max_file_mb=_env_int("INGEST_MAX_FILE_MB", 25),
    )

    storage = StorageSettings(
        data_dir=Path(_env("DATA_DIR", str(PROJECT_ROOT / "data"))),
        uploads_dir=Path(_env("UPLOADS_DIR", str(PROJECT_ROOT / "data" / "uploads"))),
        reports_dir=Path(_env("REPORTS_DIR", str(PROJECT_ROOT / "data" / "reports"))),
        vectorstore_dir=Path(
            _env("VECTORSTORE_DIR", str(PROJECT_ROOT / "data" / "vectorstore"))
        ),
        cache_dir=Path(_env("CACHE_DIR", str(PROJECT_ROOT / "data" / "cache"))),
        sqlite_db_path=Path(
            _env("SQLITE_DB_PATH", str(PROJECT_ROOT / "data" / "app.db"))
        ),
    )

    web = WebSettings(
        host=_env("FLASK_HOST", "127.0.0.1"),
        port=_env_int("FLASK_PORT", 5000),
        debug=_env_bool("FLASK_DEBUG", True),
        behind_proxy=_env_bool("BEHIND_PROXY", False),
    )

    auth = AuthSettings(
        secret_key=_env("FLASK_SECRET_KEY", "dev-insecure-change-me"),
        users_json_path=Path(
            _env("USERS_JSON_PATH", str(PROJECT_ROOT / "data" / "users.json"))
        ),
        free_doc_limit=_env_int("FREE_DOC_LIMIT", 5),
        admin_email=_env("ADMIN_EMAIL"),
        admin_password=_env("ADMIN_PASSWORD", "ChangeMe123!"),
        session_days=_env_int("SESSION_DAYS", 14),
        cookie_secure=_env_bool("COOKIE_SECURE", False),
        google_client_id=_env("GOOGLE_OAUTH_CLIENT_ID", "") or "",
        google_client_secret=_env("GOOGLE_OAUTH_CLIENT_SECRET", "") or "",
        smtp_host=_env("SMTP_HOST", "") or "",
        smtp_port=_env_int("SMTP_PORT", 587),
        smtp_user=_env("SMTP_USER", "") or "",
        smtp_password=_env("SMTP_PASSWORD", "") or "",
        smtp_from=_env("SMTP_FROM", "") or (_env("SMTP_USER", "") or ""),
    )

    contact = ContactSettings(
        whatsapp_number=_env("WHATSAPP_NUMBER", "") or "",
        whatsapp_message=_env(
            "WHATSAPP_MESSAGE",
            "Hi, I'd like to upgrade my Catalyst LegalAI account.",
        ),
        support_email=(_env("SUPPORT_EMAIL") or _env("ADMIN_EMAIL") or ""),
        company_name=_env("COMPANY_NAME", "Catalyst Digi Solutions"),
    )

    log_file_str = _env("LOG_FILE", str(PROJECT_ROOT / "data" / "app.log"))
    settings = Settings(
        llm=llm,
        rag=rag,
        ingestion=ingestion,
        storage=storage,
        web=web,
        auth=auth,
        contact=contact,
        log_level=_env("LOG_LEVEL", "INFO") or "INFO",
        log_file=Path(log_file_str) if log_file_str else None,
    )
    settings.ensure_dirs()
    return settings


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return _build_settings()


def configure_logging(settings: Optional[Settings] = None) -> None:
    """Set up root logger from settings. Idempotent - safe to call repeatedly."""
    s = settings or get_settings()
    level = getattr(logging, s.log_level.upper(), logging.INFO)
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if s.log_file:
        s.log_file.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(s.log_file, encoding="utf-8"))
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=handlers,
        force=True,
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    logging.getLogger("chromadb").setLevel(logging.WARNING)
    # chromadb 0.5.5 fires telemetry events even with anonymized_telemetry=False
    # and posthog raises on them — noise only, silence it.
    logging.getLogger("chromadb.telemetry").setLevel(logging.CRITICAL)
