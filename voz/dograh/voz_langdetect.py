"""Detect the language of a sentence the voice agent is about to say.

Standard library only: the Dograh image copies this module next to its code.
"""

import re

ES_WORDS = frozenset(
    {
        "el", "la", "los", "las", "de", "del", "que", "y", "en", "un", "una",
        "unos", "para", "por", "con", "te", "tu", "tus", "es", "son", "al",
        "lo", "le", "se", "su", "sus", "pero", "como", "más", "mas", "muy",
        "qué", "cómo", "cuánto", "también", "hola", "gracias", "vale",
        "perfecto", "genial", "claro", "sí", "euros", "año", "mes", "quieres",
        "puedes", "tienes", "tienda", "web", "gratis", "nombre", "número",
        "pedido", "ahora", "aquí", "bien", "dime", "puedo", "eso", "esto",
    }
)

EN_WORDS = frozenset(
    {
        "the", "and", "you", "your", "is", "are", "to", "of", "with", "it",
        "that", "this", "for", "in", "have", "has", "can", "would", "like",
        "what", "how", "much", "year", "month", "thanks", "thank", "hello",
        "hi", "yes", "sure", "great", "okay", "please", "we", "our", "will",
        "do", "does", "an", "be", "there", "free", "name", "number", "order",
        "now", "here", "good", "tell", "could", "should", "get", "i", "my",
    }
)


def language_scores(text: str) -> dict[str, int]:
    """Count the Spanish and English words in `text` ({"es": n, "en": m})."""
    lowered = text.lower()
    tokens = re.findall(r"[a-záéíóúüñ]+", lowered)
    es_score = sum(1 for token in tokens if token in ES_WORDS)
    en_score = sum(1 for token in tokens if token in EN_WORDS)
    if any(mark in lowered for mark in "¿¡ñáéíóú"):
        es_score += 2
    return {"es": es_score, "en": en_score}


def detect_language(text: str) -> str | None:
    """Return "es", "en" or None (not sure) for one sentence the agent is about to say."""
    scores = language_scores(text)
    es_score, en_score = scores["es"], scores["en"]
    if es_score >= 2 and es_score > en_score:
        return "es"
    if en_score >= 2 and en_score > es_score:
        return "en"
    return None
