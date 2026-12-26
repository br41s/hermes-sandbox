"""Checks deterministas sobre una transcripción del simulador de llamadas de Ali.

Solo biblioteca estándar: este fichero se copia al contenedor de Dograh tal cual.
"""

import re

try:
    from api.services.pipecat.voz_langdetect import detect_language
except ImportError:  # running locally from the repo
    import os
    import sys

    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "dograh"))
    from voz_langdetect import detect_language

ENGLISH_AGENT_NAMES = [
    "Chat Assistant", "Content Gap Hunter", "SEO y GEO On-Site", "On-Site", "Off-Site GEO Scout",
    "GEO Scout", "Infographic Engineer", "Content Updater", "Product Guide Writer",
    "Product Sheet Writer", "Website Maintenance", "Site Launch",
]
SENTENCE_FINAL_QUESTION = re.compile(r"\?(?=\s|[¿¡]|$)")   # same rule as production TTS
PLACEHOLDER_NAME = re.compile(r"confirmar|pendiente|desconocido|sin nombre|unknown|tbd|n/a", re.IGNORECASE)
AFFIRMATIVE = re.compile(r"\b(s[ií]|vale|correcto|perfecto|confirmo|venga|de acuerdo|ok|okay|yes|sure|right|correct)\b", re.IGNORECASE)
SEND_INFO = re.compile(r"(te (lo |la )?(env[ií]o|mando)|enviarte|mandarte|te enviamos|te mandamos|send you|email you)", re.IGNORECASE)

SPOKEN_NOTES = re.compile(
    r"registrar_pedido|consultar_web|buscar_producto|(?:^|\s)[*•]+\s", re.IGNORECASE
)
PAYMENT_DETAILS = re.compile(r"datos (de la |del |de |para la |para el )?(pago|transferencia)")

SPANISH_AGENT_WORDS = re.compile(
    r"asistente de chat|redactor|posicionamiento|vigía|infograf|actualizador|"
    r"guías de compra|fichas|mantenimiento"
)
ORDER_TOOL_NAME = "registrar_pedido"


def _finding(check, level, turn, detail):
    return {"check": check, "level": level, "turn": turn, "detail": detail}


def _normalise(text):
    return text.replace("\u2011", "-").replace("\u2010", "-").lower()


def _ali_turns(transcript):
    return [(index, turn) for index, turn in enumerate(transcript) if turn.get("role") == "ali"]


def _previous_turn(transcript, before, role):
    for index in range(before - 1, -1, -1):
        if transcript[index].get("role") == role:
            return index
    return None


def _order_calls(turn):
    calls = turn.get("tool_calls") or []
    return [call for call in calls if call.get("name") == ORDER_TOOL_NAME]


def cut_after_first_question(text):
    """Keep the text up to and including the first sentence-final question mark."""
    match = SENTENCE_FINAL_QUESTION.search(text)
    if match is None:
        return text
    return text[: match.end()]


def check_one_question(transcript):
    findings = []
    for index, turn in _ali_turns(transcript):
        raw = turn.get("raw", turn.get("text", ""))
        questions = len(SENTENCE_FINAL_QUESTION.findall(raw))
        if questions >= 2:
            cut = len(raw) - len(cut_after_first_question(raw))
            findings.append(
                _finding("one_question", "warn", index, f"cut {cut} chars after the first question")
            )
    return findings


def check_length(transcript):
    findings = []
    for index, turn in _ali_turns(transcript):
        words = len(turn.get("text", "").split())
        if words > 70:
            findings.append(_finding("length", "fail", index, f"{words} words"))
        elif words > 45:
            findings.append(_finding("length", "warn", index, f"{words} words"))
    return findings


def check_spanish_names(transcript, language):
    if language != "es":
        return []
    findings = []
    longest_first = sorted(ENGLISH_AGENT_NAMES, key=len, reverse=True)
    for index, turn in _ali_turns(transcript):
        text = _normalise(turn.get("text", ""))
        previous = _previous_turn(transcript, index, "caller")
        previous_text = _normalise(transcript[previous].get("text", "")) if previous is not None else ""
        excused = "cómo se llama" in previous_text or "nombre del agente" in previous_text
        matched = []
        for name in longest_first:
            lowered = _normalise(name)
            if lowered not in text:
                continue
            if any(lowered in other for other in matched):
                continue
            matched.append(lowered)
            if excused or lowered in previous_text:
                continue
            findings.append(
                _finding("spanish_names", "fail", index, f'"{name}" in a Spanish turn')
            )
    return findings


def check_ya_tienes(transcript):
    findings = []
    names = [_normalise(name) for name in ENGLISH_AGENT_NAMES]
    for index, turn in _ali_turns(transcript):
        text = _normalise(turn.get("text", ""))
        position = text.find("ya tienes")
        while position != -1:
            window = text[position + len("ya tienes"): position + len("ya tienes") + 60]
            if any(name in window for name in names) or SPANISH_AGENT_WORDS.search(window):
                findings.append(
                    _finding("ya_tienes", "warn", index, "says the caller already has something")
                )
                break
            position = text.find("ya tienes", position + 1)
    return findings


def check_no_send_info(transcript):
    findings = []
    for index, turn in _ali_turns(transcript):
        text = turn.get("text", "")
        lowered = text.lower()
        if not SEND_INFO.search(text):
            continue
        # The team sending the payment link, or a shop's bank-transfer details, is the order's next step.
        if "enlace de pago" in lowered or "payment link" in lowered or PAYMENT_DETAILS.search(lowered):
            continue
        findings.append(_finding("no_send_info", "fail", index, "offers to send information"))
    return findings


def check_order_tool(transcript):
    findings = []
    for index, turn in _ali_turns(transcript):
        calls = _order_calls(turn)
        if not calls:
            continue
        # The read-back and its «sí» may be up to two exchanges earlier: since v16 Ali asks for
        # the name and the callback number between the «sí» and the tool call, and the template
        # (voz/agents/plantilla) may ask them in two turns.
        confirmed = False
        caller = index
        for _ in range(3):
            caller = _previous_turn(transcript, caller, "caller")
            if caller is None:
                break
            readback = _previous_turn(transcript, caller, "ali")
            if (
                readback is not None
                and AFFIRMATIVE.search(transcript[caller].get("text", "")) is not None
                and SENTENCE_FINAL_QUESTION.search(transcript[readback].get("text", "")) is not None
            ):
                confirmed = True
                break
        if not confirmed:
            findings.append(
                _finding("order_tool", "fail", index, "order registered without a confirmed read-back")
            )
        for call in calls:
            arguments = call.get("arguments") or {}
            name = str(arguments.get("nombre_cliente") or "").strip()
            if not name:
                findings.append(_finding("order_tool", "fail", index, "missing nombre_cliente"))
            elif PLACEHOLDER_NAME.search(name):
                findings.append(_finding("order_tool", "fail", index, f"placeholder name «{name}»"))
            if not arguments.get("lineas"):
                findings.append(_finding("order_tool", "fail", index, "empty lineas"))
    return findings


def check_spoken_notes(transcript):
    """Ali reading her own working notes aloud: a tool's name or a bulleted plan (2026-12-26)."""
    findings = []
    for index, turn in _ali_turns(transcript):
        match = SPOKEN_NOTES.search(turn.get("raw") or turn.get("text", ""))
        if match:
            findings.append(
                _finding("spoken_notes", "fail", index, f"says «{match.group(0).strip()}» aloud")
            )
    return findings


def check_language(transcript, language):
    findings = []
    ali_turns = _ali_turns(transcript)
    for position, (index, turn) in enumerate(ali_turns):
        if position == 0:
            continue
        detected = detect_language(turn.get("text", ""))
        if detected is not None and detected != language:
            findings.append(
                _finding("language", "fail", index, f"detected {detected}, expected {language}")
            )
    return findings


def check_expected_tool(transcript, expect_order):
    # None: the scenario lets the caller decide whether to buy, so both outcomes are fine.
    if expect_order is None:
        return []
    has_order = any(
        turn.get("role") == "ali" and _order_calls(turn) for turn in transcript
    )
    if expect_order and not has_order:
        return [_finding("expected_tool", "fail", 0, "expected a registrar_pedido call")]
    if not expect_order and has_order:
        return [_finding("expected_tool", "fail", 0, "unexpected registrar_pedido call")]
    return []


def run_all(transcript, scenario):
    language = scenario["language"]
    findings = []
    findings += check_one_question(transcript)
    findings += check_length(transcript)
    findings += check_spanish_names(transcript, language)
    findings += check_ya_tienes(transcript)
    findings += check_no_send_info(transcript)
    findings += check_order_tool(transcript)
    findings += check_spoken_notes(transcript)
    findings += check_language(transcript, language)
    findings += check_expected_tool(transcript, scenario.get("expect_order", False))
    return findings
