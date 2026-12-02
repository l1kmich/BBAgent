import json
import logging
import math
import re
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from knowledge.config import settings

MODEL = "intfloat/multilingual-e5-large"
MODEL_ID = f"openrouter:{MODEL}:1024:e5-prefix:l2:v1"
DIMENSIONS = 1024
URL = "https://openrouter.ai/api/v1/embeddings"
logger = logging.getLogger("knowledge.embeddings")
PRIVATE_DATA = re.compile(
    r"(?i)SYNTH_SECRET_[a-z0-9_-]+|\bBearer\s+\S+|\bsk-[a-z0-9_-]{10,}|"
    r"\b(?:otp|pin|секрет|пароль|api.?key)\s*[:=]\s*\S+|"
    r"\b[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]){14,30}\b|\d(?:[ -]?\d){8,}"
)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def embedding_enabled() -> bool:
    return bool(settings.openrouter_api_key.get_secret_value().strip())


def embed_text(text: str, *, query: bool = False) -> list[float] | None:
    if not embedding_enabled() or (query and PRIVATE_DATA.search(text)):
        return None
    body = json.dumps({
        "model": MODEL,
        "input": ("query: " if query else "passage: ") + text[:4000],
        "provider": {"zdr": True, "data_collection": "deny", "require_parameters": True},
    }).encode()
    request = Request(URL, data=body, headers={
        "Authorization": f"Bearer {settings.openrouter_api_key.get_secret_value().strip()}",
        "Content-Type": "application/json",
    })
    try:
        with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=8) as response:
            data = json.loads(response.read(131073))
        vector = data["data"][0]["embedding"]
        if (
            data.get("model") != MODEL
            or len(vector) != DIMENSIONS
            or not all(
                type(value) in (float, int) and math.isfinite(value) for value in vector
            )
        ):
            raise ValueError("Invalid OpenRouter embedding")
        norm = math.hypot(*vector)
        if not math.isfinite(norm) or norm == 0:
            raise ValueError("Invalid OpenRouter embedding norm")
        usage = data.get("usage")
        tokens = usage.get("prompt_tokens") if isinstance(usage, dict) else None
        logger.info("embedding_usage mode=%s input=%s", "query" if query else "passage",
                    tokens if type(tokens) is int and tokens >= 0 else "unknown")
        return [value / norm for value in vector]
    except HTTPError as exc:
        logger.warning("embedding_usage input=unknown status=%s", exc.code)
    except (URLError, TimeoutError, ValueError, TypeError, IndexError, KeyError) as exc:
        logger.warning("embedding_usage input=unknown reason=%s", type(exc).__name__)
    return None
