"""What a customer types in the Site Launch questionnaire, put in the form the site needs.

People paste what they have at hand: a wa.me link, ``www.`` without ``https://``, ``@shop``, a tax ID
with dashes. Copied verbatim, a pasted wa.me link broke every WhatsApp link of a new site
(2027-01-02). ``tidy`` fixes what has one right form and names what it cannot fix, so the connect
page can ask again on that screen. It never guesses a fact and never rewrites a name.

The WhatsApp and social rules are bl-site-package's too (``src/content/contact-fields.js``): keep
both in step.
"""

import re

WHATSAPP, PHONE, LEGAL_ID = "questionnaire_whatsapp", "questionnaire_phone", "questionnaire_legal_id"
_SPAIN = {"", "es", "españa", "espana", "espanya", "spain", "spanien", "espagne"}
_SOCIAL = {"biz_facebook": "facebook.com", "biz_instagram": "instagram.com"}
_PLACES = ("biz_city", "biz_region", "biz_country")
_SMALL_WORDS = {"de", "del", "la", "las", "los", "el", "y", "i", "o", "a", "da", "do", "of", "the"}
_ID_LETTERS = "TRWAGMYFPDXBNJZSQVHLCKE"


def _digits(raw: str, spain: bool) -> str | None:
    """The number's digits with its country code; the nine alone for a Spanish number of a business
    not known to be in Spain; None when there is no single number in ``raw``."""
    link = re.search(r"(?:wa\.me/|[?&]phone=)(?:\+|%2B)?([\d\s().-]*)", raw, re.IGNORECASE)
    text = "+" + link[1] if link else re.sub(r"^\s*(?:tel|tlf|tfno|phone|tel[eé]fono|whatsapp)\b[.:\s]*", "", raw, flags=re.IGNORECASE)
    if re.search(r"[^\d\s+().\-/]", text, re.ASCII):
        return None
    international = re.match(r"\(?\s*(\+|00)", text)
    if international:
        text = text.replace("(0)", "", 1)
    digits = re.sub(r"^00", "", re.sub(r"\D", "", text))
    if re.fullmatch(r"[6-9]\d{8}", digits) and (link or not international):
        return "34" + digits if spain else digits
    return digits if re.fullmatch(r"\d{9,15}", digits) else None


def whatsapp(raw: str, country: str = "") -> str | None:
    """What wa.me wants: digits only, country code first. None when that cannot be known."""
    digits = _digits(raw, country.strip().lower() in _SPAIN)
    if digits is None or digits.startswith("0"):
        return None
    # Still nine digits and no «+»: a national number of a country we cannot tell.
    national = re.fullmatch(r"[6-9]\d{8}", digits) and not re.match(r"\s*\(?\s*(\+|00)", raw)
    return None if national else digits


def phone(raw: str, country: str | None = "") -> str | None:
    """A phone as the site shows it. A Spanish one becomes «+34 971 00 00 00»; any other keeps its
    own spacing. ``country`` None: not asked yet, so a number without prefix stays without it."""
    digits = _digits(raw, country is not None and country.strip().lower() in _SPAIN)
    if digits is None:
        return None
    if re.fullmatch(r"34[6-9]\d{8}", digits):
        n = digits[2:]
        return f"+34 {n[:3]} {n[3:5]} {n[5:7]} {n[7:]}"
    if re.search(r"wa\.me/|phone=", raw, re.IGNORECASE):
        return f"+{digits}"
    return re.sub(r"^\(?\s*00", "+", re.sub(r"^[^\d+(]*", "", raw)).strip()


def web_address(raw: str) -> str:
    """``www.shop.es`` and ``http://shop.es`` as https, the only kind this server opens."""
    text = re.sub(r"^(?:https?:/*)+", "", raw.strip(), flags=re.IGNORECASE)
    return f"https://{text}" if "." in text and "://" not in text else raw


def social(key: str, raw: str) -> str:
    """``@shop``, ``shop`` or ``instagram.com/shop`` as a full address; anything else as typed."""
    if re.fullmatch(r"@?[\w.-]+", raw, re.ASCII) and not re.fullmatch(r"(www\.)?(facebook|instagram|fb)\.com", raw, re.IGNORECASE):
        return f"https://www.{_SOCIAL[key]}/{raw.removeprefix('@')}"
    return f"https://{raw}" if re.fullmatch(r"([a-z-]+\.)?(facebook|instagram|fb)\.com/\S+", raw, re.IGNORECASE) else raw


def legal_id(raw: str) -> str | None:
    """A Spanish NIF, NIE or CIF without spaces, dots or dashes, in capitals; None when its control
    character is wrong (a typo). A tax ID of another country stays as typed."""
    compact = re.sub(r"[\s.\-/]", "", re.sub(r"^\s*(?:NIF|NIE|CIF|DNI|VAT)\b[\s.:\-]*", "", raw, flags=re.IGNORECASE)).upper()
    compact = re.sub(r"^ES(?=[A-Z0-9]{9}$)", "", compact)
    if re.fullmatch(r"[XYZ]?\d{7,8}[A-Z]", compact) and len(compact) == 9:
        number = int(compact[:-1].translate(str.maketrans("XYZ", "012")))
        return compact if _ID_LETTERS[number % 23] == compact[-1] else None
    if re.fullmatch(r"[ABCDEFGHJNPQRSUVW]\d{7}[0-9A-J]", compact):
        total = sum(sum(divmod(int(d) * 2, 10)) if i % 2 == 0 else int(d) for i, d in enumerate(compact[1:8]))
        control = -total % 10
        return compact if compact[-1] in (str(control), "JABCDEFGHI"[control]) else None
    return raw


def _place(raw: str) -> str:
    """A town typed all in small letters or all in capitals, as it is written. «ES» is left alone."""
    if len(raw) < 3 or not (raw.islower() or raw.isupper()):
        return raw
    words = raw.lower().split(" ")
    return " ".join(w if i and w in _SMALL_WORDS else w[:1].upper() + w[1:] for i, w in enumerate(words))


def tidy(answers: dict[str, str], complete: bool = True) -> tuple[dict[str, str], dict[str, str]]:
    """``(answers, problems)``: each value in its right form, and ``{key: code}`` for the ones that
    have none, which stay as typed. ``complete`` False: one screen alone, where the country is not
    known yet. Applying it twice changes nothing."""
    out, problems = dict(answers), {}
    country = answers.get("biz_country", "") if complete else None

    def put(key: str, value: str | None, code: str) -> None:
        if value is None:
            problems[key] = code
        else:
            out[key] = value

    for key, value in answers.items():
        if key in ("notify_email", "legal_email"):
            out[key] = re.sub(r"^mailto:", "", value.strip("<> "), flags=re.IGNORECASE).lower()
        elif key == "old_site_url" or (key == "logo_url" and "://" not in value):  # an http:// logo may be just that
            out[key] = web_address(value)
        elif key in _SOCIAL:
            out[key] = social(key, value)
        elif key in _PLACES:
            out[key] = _place(value)
        elif key == "legal_id":
            put(key, legal_id(value), LEGAL_ID)
        elif key == "biz_phone":
            put(key, phone(value, country), PHONE)
        elif key == "whatsapp_number":
            put(key, whatsapp(value, answers.get("biz_country", "")), WHATSAPP)
    return out, problems
