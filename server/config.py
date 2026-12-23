import os

from dotenv import load_dotenv

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL", "")
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "gemini")

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.1-flash-lite")
# Used when the main model is busy or over its limit
GEMINI_BACKUP_MODEL = os.getenv("GEMINI_BACKUP_MODEL", "gemini-3.5-flash-lite")
GEMINI_EMBED_MODEL = os.getenv("GEMINI_EMBED_MODEL", "gemini-embedding-2")

OLLAMA_HOST = os.getenv("OLLAMA_HOST", "http://localhost:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "llama3.1:8b")
OLLAMA_EMBED_MODEL = os.getenv("OLLAMA_EMBED_MODEL", "nomic-embed-text")

# Both embedding models give 768 numbers, so they fit the same database column.
EMBED_DIM = 768

SEARCH_MODE = os.getenv("SEARCH_MODE", "hybrid")  # hybrid or vector
TOP_K = int(os.getenv("TOP_K", "6"))

MAX_QUESTION_CHARS = 500
DAILY_LIMIT_PER_VISITOR = int(os.getenv("DAILY_LIMIT_PER_VISITOR", "30"))
DAILY_LIMIT_TOTAL = int(os.getenv("DAILY_LIMIT_TOTAL", "400"))
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")  # at least 12 characters, or /admin stays off
ALERT_WEBHOOK_URL = os.getenv("ALERT_WEBHOOK_URL", "")
ALERTS_PER_DAY = int(os.getenv("ALERTS_PER_DAY", "10"))  # the rest still show on /admin
HASH_SECRET = os.getenv("HASH_SECRET", "change-me")


def embed_model():
    return GEMINI_EMBED_MODEL if LLM_PROVIDER == "gemini" else OLLAMA_EMBED_MODEL


def chat_model():
    return GEMINI_MODEL if LLM_PROVIDER == "gemini" else OLLAMA_MODEL
