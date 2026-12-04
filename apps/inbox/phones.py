"""Phone numbers as WhatsApp gives them: digits only, in international form (256772123456)."""
import re

COUNTRY = "256"  # Uganda: 0772 123456 -> 256772123456


def normalize(number):
    digits = re.sub(r"\D", "", number or "")
    if digits.startswith("00"):
        digits = digits[2:]
    if digits.startswith("0") and len(digits) == 10:
        digits = COUNTRY + digits[1:]
    elif len(digits) == 9 and digits[0] == "7":
        digits = COUNTRY + digits
    return digits


def numbers_in(field):
    """Every number in a client's phone field: "0772 123456 / 0701-234567" holds two."""
    return {n for part in re.split(r"[/,;]|\bor\b|&", field or "") if len(n := normalize(part)) >= 9}


def find_client(wa_id):
    """The one active client whose phone field holds this number; None when none or several do."""
    from apps.clients.models import Client

    found = [c for c in Client.objects.filter(is_active=True).exclude(phone="").only("pk", "phone")
             if wa_id in numbers_in(c.phone)]
    return found[0] if len(found) == 1 else None


def pretty(wa_id):
    """256772123456 -> +256 772 123456"""
    if wa_id.startswith(COUNTRY) and len(wa_id) == 12:
        return f"+{COUNTRY} {wa_id[3:6]} {wa_id[6:]}"
    return f"+{wa_id}"
