import os


OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_OPENROUTER_MODEL = "openai/gpt-oss-120b"


def get_openrouter_api_key() -> str | None:
    return os.getenv("OPENROUTER_API_KEY") or os.getenv("GROQ_API_KEY")


def get_openrouter_model() -> str:
    return (
        os.getenv("OPENROUTER_MODEL")
        or os.getenv("GROQ_MODEL")
        or DEFAULT_OPENROUTER_MODEL
    )
