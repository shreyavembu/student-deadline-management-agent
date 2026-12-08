"""Central configuration, loaded from environment variables (.env file).

Every other module reads settings from here so there is exactly one place
that knows about environment variables.
"""
import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Load .env from the project root (does nothing if the file does not exist).
load_dotenv(PROJECT_ROOT / ".env")

# --- LLM ---------------------------------------------------------------------
GOOGLE_API_KEY = os.getenv("GOOGLE_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.6-flash").strip()
# Models tried in order when the main model call fails (e.g. 503 "high demand").
GEMINI_FALLBACK_MODELS = [m.strip() for m in os.getenv("GEMINI_FALLBACK_MODELS", "").split(",") if m.strip()]
LLM_TEMPERATURE = float(os.getenv("LLM_TEMPERATURE", "0.2"))

# --- Storage -----------------------------------------------------------------
# Application data (tasks, preferences, schedules) lives in one SQLite file;
# LangGraph checkpoints (conversation memory) live in a second SQLite file so
# the two kinds of memory are clearly separated.
DATA_DIR = Path(os.getenv("DATA_DIR", PROJECT_ROOT / "data"))
DB_PATH = Path(os.getenv("DB_PATH", DATA_DIR / "student_agent.db"))
CHECKPOINT_DB_PATH = Path(os.getenv("CHECKPOINT_DB_PATH", DATA_DIR / "checkpoints.db"))

# --- LLM reliability -------------------------------------------------------------
# Seconds one Gemini call may take, and attempts per model per call (google-genai
# counts the first try as an attempt, so 1 = no automatic retry; our own fallback
# to the next model replaces retries).
LLM_TIMEOUT_SECONDS = float(os.getenv("LLM_TIMEOUT_SECONDS", "40"))
LLM_ATTEMPTS_PER_MODEL = int(os.getenv("LLM_ATTEMPTS_PER_MODEL", "1"))
# After this many seconds no NEW model call is started for a request, so the
# API always answers (with a clear error if needed) before the frontend gives up.
AGENT_TURN_BUDGET_SECONDS = float(os.getenv("AGENT_TURN_BUDGET_SECONDS", "150"))
# How long to skip a model after "503 overloaded" / "429 quota exhausted".
MODEL_COOLDOWN_OVERLOAD_SECONDS = float(os.getenv("MODEL_COOLDOWN_OVERLOAD_SECONDS", "60"))
MODEL_COOLDOWN_QUOTA_SECONDS = float(os.getenv("MODEL_COOLDOWN_QUOTA_SECONDS", "600"))

# --- Agent limits --------------------------------------------------------------
# Maximum number of LLM planning steps in one user turn (prevents infinite loops).
MAX_AGENT_ITERATIONS = int(os.getenv("MAX_AGENT_ITERATIONS", "8"))
# Maximum number of times the review node may send a schedule back for replanning.
MAX_REPLANS = int(os.getenv("MAX_REPLANS", "2"))
# How many recent messages are sent to the LLM (conversation memory window).
CONVERSATION_WINDOW = int(os.getenv("CONVERSATION_WINDOW", "20"))

# --- External API ----------------------------------------------------------------
HOLIDAY_COUNTRY = os.getenv("HOLIDAY_COUNTRY", "IN")
HTTP_TIMEOUT_SECONDS = float(os.getenv("HTTP_TIMEOUT_SECONDS", "8"))

# --- Frontend ----------------------------------------------------------------------
BACKEND_URL = os.getenv("BACKEND_URL", "http://127.0.0.1:8000")


def llm_configured() -> bool:
    """True when a Gemini API key is available."""
    return bool(GOOGLE_API_KEY)
