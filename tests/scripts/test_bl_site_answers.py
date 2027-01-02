"""What a customer types in the questionnaire, in the form the site needs (scripts/bl_site_answers.py)."""

import pytest

from scripts.bl_site_answers import LEGAL_ID, PHONE, WHATSAPP, legal_id, phone, social, tidy, web_address, whatsapp
from scripts.bl_site_setup import validate_answers


@pytest.mark.parametrize("typed", [
    "34600000000", "+34 600 00 00 00", "0034 600-000-000", "600 000 000", "(+34) 600.000.000", "WhatsApp: 600 000 000",
    "https://wa.me/34600000000", "wa.me/+34600000000?text=Hola", "https://wa.me/600000000",
    "https://api.whatsapp.com/send?phone=34600000000&text=Hola", "whatsapp://send?phone=%2B34600000000"])
def test_a_whatsapp_number_however_it_was_typed(typed):
    assert whatsapp(typed) == "34600000000"


@pytest.mark.parametrize("typed", ["hola", "12", "https://wa.me/message/ABC123", "https://wa.me/", "0170 1234567",
                                   "600 000 000 / 611 111 111", "600000000 ext 2"])
def test_a_whatsapp_without_one_clear_number_is_refused(typed):
    assert whatsapp(typed) is None


def test_the_spanish_prefix_is_added_only_in_spain():
    assert whatsapp("912 345 678", "Portugal") is None and whatsapp("+351 912 345 678", "Portugal") == "351912345678"
    assert whatsapp("+49 (0)170 1234567") == "491701234567"


def test_a_phone_reads_well_and_a_foreign_one_keeps_its_spacing():
    for typed in ("971000000", "Tel. 971 000 000", "+34971000000", "tel:+34 971-00-00-00", "https://wa.me/34971000000"):
        assert phone(typed) == "+34 971 00 00 00"
    assert phone("0049 170 1234567") == "+49 170 1234567" and phone("912 345 678", "Portugal") == "912 345 678"
    assert phone("971 000 000", None) == "971 000 000"  # its own screen: the country is not known yet
    assert phone("971 000 000 / 600 000 000") is None and phone("llámame") is None


def test_web_addresses_and_social_profiles():
    assert web_address("www.tienda.example") == web_address("http://www.tienda.example") == "https://www.tienda.example"
    assert web_address("https://https://tienda.example/a") == "https://tienda.example/a"
    assert web_address("ftp://tienda.example") == "ftp://tienda.example" and web_address("no tengo") == "no tengo"
    assert social("biz_instagram", "@tienda") == "https://www.instagram.com/tienda"
    assert social("biz_facebook", "facebook.com/tienda") == "https://facebook.com/tienda"
    assert social("biz_facebook", "https://fb.com/tienda") == "https://fb.com/tienda"


def test_a_spanish_tax_id_is_checked_and_a_foreign_one_is_left_alone():
    for typed, right in (("b-12345674", "B12345674"), ("NIF: 12.345.678-z", "12345678Z"), ("x1234567l", "X1234567L"),
                         ("ES B12345674", "B12345674"), ("DE 123 456 789", "DE 123 456 789")):
        assert legal_id(typed) == right
    assert legal_id("B12345678") is None and legal_id("12345678A") is None


def test_tidy_names_what_it_cannot_fix_and_keeps_it_as_typed():
    answers, problems = tidy({"whatsapp_number": "hola", "biz_phone": "1", "legal_id": "12345678A", "company_name": "tienda SL",
                              "biz_city": "palma de mallorca", "biz_country": "ES", "legal_email": "mailto:A@Tienda.example"})
    assert problems == {"whatsapp_number": WHATSAPP, "biz_phone": PHONE, "legal_id": LEGAL_ID}
    assert answers["whatsapp_number"] == "hola" and answers["company_name"] == "tienda SL"  # a name is never rewritten
    assert answers["biz_city"] == "Palma de Mallorca" and answers["biz_country"] == "ES"
    assert answers["legal_email"] == "a@tienda.example"


def test_tidying_twice_changes_nothing():
    once, _ = tidy({"whatsapp_number": "wa.me/600000000", "biz_phone": "971000000", "old_site_url": "tienda.example",
                    "biz_instagram": "@t", "legal_id": "b12345674", "biz_city": "LUGO"})
    assert tidy(once) == (once, {})


def test_a_stored_order_is_tidied_and_a_useless_whatsapp_never_fails_it():
    order = {"company_name": "Tienda", "sector": "Comercio", "notify_email": "hola@tienda.example"}
    assert validate_answers({**order, "whatsapp_number": "https://wa.me/34600000000"})["whatsapp_number"] == "34600000000"
    assert "whatsapp_number" not in validate_answers({**order, "whatsapp_number": "pregúntame"})
    assert validate_answers({**order, "legal_id": "12345678A"})["legal_id"] == "12345678A"
