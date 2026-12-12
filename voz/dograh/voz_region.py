"""Pick the greeting language from the caller's country.

Standard library only: the Dograh image copies this module next to its code.

Only the greeting follows the caller's country. Azure still listens in Spanish
first for every call, even a call from an English-speaking country: the Spanish
recognizer writes English speech as readable English and then switches, while
the English recognizer turns Spanish into noise ("Killing for my Fiona"), so an
English-first recognizer would trap a Spanish speaker calling from abroad. The
Google voice follows the greeting's words, and the LLM sees the greeting in the
conversation.
"""

# Keep equal to the English greeting in voz/agents/biglobster/prompt.md.
ENGLISH_GREETING = (
    "Hi, I'm Ali, BigLobster's AI assistant. Your call and your number may be recorded "
    "to give you better service. How can I help you?"
)

# Calling codes of Spanish-speaking countries (and Andorra). North American numbers share +1,
# so Spanish-speaking ones are listed by area code.
SPANISH_PREFIXES = (
    "1787", "1939",                    # Puerto Rico
    "1809", "1829", "1849",            # Dominican Republic
    "34", "51", "52", "53", "54", "56", "57", "58",
    "240", "376",
    "502", "503", "504", "505", "506", "507",
    "591", "593", "595", "598",
)


def caller_speaks_spanish(caller_number) -> bool:
    """Whether `caller_number` looks like a number from a Spanish-speaking country."""
    text = str(caller_number or "").strip()
    if text.startswith("00"):
        text = text[2:]
    digits = "".join(char for char in text if char.isdigit())
    if len(digits) < 8:
        return True
    return digits.startswith(SPANISH_PREFIXES)


def region_greeting_vars(call_vars: dict) -> dict:
    """Call variables that greet a caller from a non-Spanish-speaking country in English."""
    if call_vars.get("greeting_override"):
        return {}
    if call_vars.get("direction") != "inbound":
        return {}
    if caller_speaks_spanish(call_vars.get("caller_number")):
        return {}
    return {"greeting_override": {"type": "text", "text": ENGLISH_GREETING}}
