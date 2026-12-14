import os
from pathlib import Path
from dotenv import load_dotenv
from app import database

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

MEETING_TYPES = {
    "meeting": {
        "km": "កិច្ចប្រជុំ",
        "title_km": "របាយការណ៍កិច្ចប្រជុំ",
        "en": "Meeting",
    },
    "workshop": {
        "km": "សិក្ខាសាលា",
        "title_km": "របាយការណ៍សិក្ខាសាលា",
        "en": "Workshop / Seminar",
    },
    "training": {
        "km": "វគ្គបណ្តុះបណ្តាល",
        "title_km": "របាយការណ៍វគ្គបណ្តុះបណ្តាល",
        "en": "Training Course",
    },
}

SPEAKER_ROLES = [
    "អ្នកដឹកនាំប្រជុំ / ប្រធានអង្គប្រជុំ",
    "វាគ្មិន",
    "គ្រូបង្គោល",
    "សិក្ខាកាម",
    "អ្នកចូលរួមប្រជុំ",
    "លេខាធិការ / អ្នកកត់ត្រា",
]


def get_cloud_public_url() -> str:
    """Detects permanent HTTPS URL on Render (RENDER_EXTERNAL_URL), HF Spaces (SPACE_HOST), or explicit PUBLIC_URL."""
    explicit = os.getenv("PUBLIC_URL", "").strip().rstrip("/")
    if explicit.startswith("https://"):
        return explicit
    render_url = os.getenv("RENDER_EXTERNAL_URL", "").strip().rstrip("/")
    if render_url.startswith("https://"):
        return render_url
    space_host = os.getenv("SPACE_HOST", "").strip().rstrip("/")
    if space_host:
        return space_host if space_host.startswith("https://") else f"https://{space_host}"
    return ""


def sync_env_to_db() -> None:
    """If .env or Cloud Secrets (e.g. Hugging Face Spaces) has keys, seed them cleanly into DB."""
    env_map = {
        "GEMINI_API_KEY": "gemini_api_key",
        "OPENAI_API_KEY": "openai_api_key",
        "SONIOX_API_KEY": "soniox_api_key",
        "ELEVENLABS_API_KEY": "elevenlabs_api_key",
        "CUSTOM_KEYTERMS": "custom_keyterms",
        "AUTO_SEND_TELEGRAM_REPORT": "auto_send_telegram_report",
        "TELEGRAM_BOT_TOKEN": "telegram_bot_token",
        "TELEGRAM_DEFAULT_CHAT_ID": "telegram_default_chat_id",
        "TELEGRAM_API_ID": "telegram_api_id",
        "TELEGRAM_API_HASH": "telegram_api_hash",
        "AI_PROVIDER": "ai_provider",
    }
    updates = {}
    for env_key, db_key in env_map.items():
        val = os.getenv(env_key, "").strip()
        if val and not database.get_setting(db_key):
            updates[db_key] = val
    cloud_url = get_cloud_public_url()
    if cloud_url:
        updates["public_url"] = cloud_url
    if updates:
        database.update_settings(updates)
    # Auto-authorize owner's Telegram chat ID when deployed fresh on Cloud (e.g. HF Spaces)
    default_chat = os.getenv("TELEGRAM_DEFAULT_CHAT_ID", "").strip()
    if default_chat and default_chat.lstrip("-").isdigit():
        try:
            database.authorize_telegram_chat(int(default_chat), "Owner (Cloud Env)")
        except Exception:
            pass


def get_effective_settings() -> dict:
    s = database.get_all_settings()
    if not s.get("gemini_api_key"):
        s["gemini_api_key"] = os.getenv("GEMINI_API_KEY", "").strip()
    if not s.get("openai_api_key"):
        s["openai_api_key"] = os.getenv("OPENAI_API_KEY", "").strip()
    if not s.get("soniox_api_key"):
        s["soniox_api_key"] = os.getenv("SONIOX_API_KEY", "").strip()
    if not s.get("elevenlabs_api_key"):
        s["elevenlabs_api_key"] = os.getenv("ELEVENLABS_API_KEY", "").strip()
    if not s.get("custom_keyterms"):
        s["custom_keyterms"] = os.getenv("CUSTOM_KEYTERMS", "").strip()
    if not s.get("auto_send_telegram_report"):
        s["auto_send_telegram_report"] = os.getenv("AUTO_SEND_TELEGRAM_REPORT", "1").strip() or "1"
    if not s.get("telegram_bot_token"):
        s["telegram_bot_token"] = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not s.get("telegram_default_chat_id"):
        s["telegram_default_chat_id"] = os.getenv("TELEGRAM_DEFAULT_CHAT_ID", "").strip()
    if not s.get("telegram_api_id"):
        s["telegram_api_id"] = os.getenv("TELEGRAM_API_ID", "").strip()
    if not s.get("telegram_api_hash"):
        s["telegram_api_hash"] = os.getenv("TELEGRAM_API_HASH", "").strip()
    return s
