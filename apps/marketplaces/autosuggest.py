"""Cliente resiliente para o endpoint público de Autosuggest do Mercado Livre Brasil (Item 30)."""
import hashlib
import logging
import re

import httpx
from django.core.cache import cache

logger = logging.getLogger(__name__)

ML_AUTOSUGGEST_URL = "https://http2.mlstatic.com/resources/sites/MLB/autosuggest"
ML_AUTOSUGGEST_CACHE_TTL_SECONDS = 3600

_STOPWORDS_PT: set[str] = {
    "a",
    "as",
    "o",
    "os",
    "e",
    "ou",
    "de",
    "da",
    "do",
    "das",
    "dos",
    "em",
    "no",
    "na",
    "nos",
    "nas",
    "para",
    "p",
    "por",
    "com",
    "sem",
    "um",
    "uma",
    "uns",
    "umas",
    "kit",
    "super",
    "top",
    "melhor",
    "original",
    "novo",
    "nova",
    "promocao",
    "promoção",
}

_INTERNAL_CODE_RE = re.compile(
    r"^(?:MLB[_-]?\d+|[A-Z]{2,4}-[A-Z0-9-]{2,}|SKU[_-]?\w+)$",
    re.IGNORECASE,
)


def extract_seed_query(raw_title: str, max_words: int = 4) -> str:
    """
    Extrai de 2 a 4 palavras-chave principais de um título bruto removendo códigos/SKU,
    pontuação excessiva e stopwords curtas.
    """
    if not raw_title:
        return ""

    # Remove códigos internos com hífen (ex: WD-PROC-250, MLB_LOCAL_0001) antes de limpar pontuação
    without_codes = re.sub(
        r"\b(?:MLB[_-]?\w+|[A-Z]{2,4}-[A-Z0-9-]{2,})\b",
        " ",
        str(raw_title),
    )

    # Mantém apenas letras (incluindo acentos PT-BR) e números
    tokens = re.findall(r"[A-Za-zÀ-ÖØ-öø-ÿ0-9]+", without_codes)

    selected: list[str] = []
    seen_lower: set[str] = set()

    for tok in tokens:
        clean_tok = tok.strip()
        if len(clean_tok) < 2:
            continue
        if _INTERNAL_CODE_RE.match(clean_tok):
            continue
        lower_tok = clean_tok.lower()
        if lower_tok in _STOPWORDS_PT:
            continue
        # Ignora medidas isoladas como "250ml", "500g", "110v" na semente de busca se já houver substantivos
        if len(selected) >= 2 and re.match(r"^\d+[a-zA-Z]{1,4}$", clean_tok):
            continue
        if lower_tok not in seen_lower:
            seen_lower.add(lower_tok)
            selected.append(clean_tok)
        if len(selected) >= max_words:
            break

    return " ".join(selected)


def fetch_ml_autosuggest(query: str, limit: int = 8) -> list[str]:
    """
    Consulta o endpoint público de autocompletar do Mercado Livre (MLB) sem exigir OAuth.

    - Usa cache de 1 hora (3600s) por query normalizada.
    - Em caso de timeout, falha de rede ou status != 200, registra warning e retorna [].
    """
    clean_query = " ".join(str(query or "").strip().split())
    if len(clean_query) < 2:
        return []

    safe_limit = max(1, min(20, int(limit or 8)))
    query_hash = hashlib.md5(clean_query.lower().encode("utf-8")).hexdigest()
    cache_key = f"ml_autosuggest:v2:{safe_limit}:{query_hash}"

    cached = cache.get(cache_key)
    if isinstance(cached, list):
        return list(cached)

    try:
        response = httpx.get(
            ML_AUTOSUGGEST_URL,
            params={
                "showFilters": "true",
                "limit": str(safe_limit),
                "api_version": "2",
                "q": clean_query,
            },
            headers={
                "User-Agent": "Mozilla/5.0 (compatible; CatalogEngine/1.0; +https://mercadolivre.com.br)",
                "Accept": "application/json",
            },
            timeout=4.0,
        )
        if response.status_code != 200:
            logger.warning(
                "Autosuggest ML retornou status %s para query '%s'.",
                response.status_code,
                clean_query,
            )
            return []

        payload = response.json()
        raw_items = (
            payload.get("suggested_queries", [])
            if isinstance(payload, dict)
            else []
        )
        suggestions: list[str] = []
        seen_lower: set[str] = set()

        for item in raw_items:
            if not isinstance(item, dict):
                continue
            q_val = str(item.get("q") or "").strip()
            if not q_val:
                continue
            key_lower = q_val.lower()
            if key_lower not in seen_lower:
                seen_lower.add(key_lower)
                suggestions.append(q_val)
            if len(suggestions) >= safe_limit:
                break

        cache.set(cache_key, suggestions, timeout=ML_AUTOSUGGEST_CACHE_TTL_SECONDS)
        return suggestions
    except Exception as exc:
        logger.warning(
            "Falha resiliente ao consultar Autosuggest ML para query '%s': %s",
            clean_query,
            exc,
        )
        return []
