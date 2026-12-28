"""One function per place a project's figures come from, each ``{name: {day: figure}}`` (fork-owned).

Read-only. What comes back is counted here and dropped: the messages of a contact form and the
buyers of an order are read to know their day, and never leave the function. Every function raises
on failure; ``collect.py`` notes it and carries on with the rest. A day it asked for and nothing
happened on is a 0.
"""

from __future__ import annotations

import imaplib
import re
from collections import Counter
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime, timedelta
from email import message_from_bytes, policy
from email.utils import parseaddr
from typing import Any

import requests

from cron.fork_ext.run_days import DAY_ZONE

BACK_DAYS = 120
Series = dict[str, dict[str, float]]


class SourceError(RuntimeError):
    """What went wrong, in words the owner can read."""


def _span(first: date, last: date) -> list[str]:
    return [(first + timedelta(days=n)).isoformat() for n in range((last - first).days + 1)]


def _filled(found: Mapping[str, float], first: date, last: date) -> dict[str, float]:
    return {day: found.get(day, 0) for day in _span(first, last)}


# ── Google ──────────────────────────────────────────────────────────────────

def google(request: Callable[..., dict], prop: str, today: date, rows: Callable[..., list[dict]]) -> Series:
    """Clicks and impressions a day, up to the last day Google has counted. ``rows`` is the watch's reader."""
    first = today - timedelta(days=BACK_DAYS)
    found = {str(r["keys"][0]): r for r in rows(request, prop, first, today, ["date"], BACK_DAYS + 1)}
    if not found:
        return {}
    last = date.fromisoformat(max(found))
    start = max(first, date.fromisoformat(min(found)))  # before that Google had no data of this site
    return {name: _filled({day: int(r.get(key) or 0) for day, r in found.items()}, start, last)
            for name, key in (("google_clicks", "clicks"), ("google_impressions", "impressions"))}


# ── a customer's own site (bl-site-package) ─────────────────────────────────

def _day_of(stamp: Any) -> str:
    """The Madrid day of SQLite's ``YYYY-MM-DD HH:MM:SS``, which is UTC; "" when it is something else."""
    try:
        at = datetime.fromisoformat(str(stamp))
    except ValueError:
        return ""
    return (at if at.tzinfo else at.replace(tzinfo=UTC)).astimezone(DAY_ZONE).date().isoformat()


def _rows(answer: Any, key: str) -> list[dict]:
    found = answer.get(key) if isinstance(answer, dict) else None
    if not isinstance(found, list):
        raise SourceError(f"su web no dio la lista de {key}")
    return [row for row in found if isinstance(row, dict)]


def site(get: Callable[[str], Any], today: date) -> Series:
    """Contact forms and orders of a site, from the lists its own panel shows."""
    first = today - timedelta(days=BACK_DAYS)
    forms = Counter(_day_of(m.get("created_at")) for m in _rows(get("/api/contact"), "messages"))
    orders: Counter[str] = Counter()
    sales: Counter[str] = Counter()
    for order in _rows(get("/api/reservations"), "reservations"):
        day, cents = _day_of(order.get("created_at")), order.get("total_cents")
        orders[day] += 1
        sales[day] += cents if isinstance(cents, int) else 0
    return {"forms": _filled(forms, first, today), "orders": _filled(orders, first, today),
            "sales_eur": _filled({day: cents / 100 for day, cents in sales.items()}, first, today)}


# ── BigLobster's own notices, by e-mail ─────────────────────────────────────

# Subjects biglobster's src/web.js and src/stripe.js give the notices. The TEST one goes out every
# day (biglobster_daily_check.sh), so it proves this mailbox gets them: without it, a 0 would lie.
_FORM = "Nuevo mensaje de contacto"
_PAID = "Alta pagada"
_TEST = "TEST: el formulario funciona"
_AMOUNT = re.compile(r"(\d+(?:\.\d{1,2})?) (EUR|USD)\b")
NOTICE_SENDER = "hola@biglobster.top"
MAX_QUIET_DAYS = 3


def _all_mail(box: Any) -> str:
    """The folder with everything, archived too; its name depends on the account's language."""
    _status, folders = box.list()
    for line in folders or []:
        text = line.decode("utf-8", "replace") if isinstance(line, bytes) else ""
        if "\\All" in text and (found := re.search(r'("(?:[^"\\]|\\.)*"|\S+)$', text)):
            return found[1]
    return "INBOX"


def _notices(box: Any, first: date) -> list[tuple[str, str]]:
    """``(day, subject)`` of our own notices since ``first``. Headers only, never a body."""
    found = []
    for words in (_FORM, _PAID, _TEST):
        _status, ids = box.search(None, "SINCE", first.strftime("%d-%b-%Y"), "FROM", f'"{NOTICE_SENDER}"', "SUBJECT", f'"{words}"')
        wanted = (ids[0] or b"").split() if ids else []
        if not wanted:
            continue
        _status, answer = box.fetch(b",".join(wanted).decode(), "(INTERNALDATE BODY.PEEK[HEADER.FIELDS (SUBJECT FROM)])")
        for item in answer or []:
            if not isinstance(item, tuple):
                continue
            headers = message_from_bytes(item[1], policy=policy.default)
            at = re.search(rb'INTERNALDATE "([^"]+)"', item[0])
            subject = str(headers.get("Subject") or "")
            if at and subject.startswith(words) and parseaddr(str(headers.get("From") or ""))[1].lower() == NOTICE_SENDER:
                when = datetime.strptime(at[1].decode().strip(), "%d-%b-%Y %H:%M:%S %z")
                found.append((when.astimezone(DAY_ZONE).date().isoformat(), subject))
    return found


def own_notices(user: str, password: str, today: date, connect: Callable[..., Any] = imaplib.IMAP4_SSL) -> Series:
    """BigLobster's contact forms and paid orders. Its web keeps nothing: each one is only an e-mail."""
    first = today - timedelta(days=BACK_DAYS)
    with connect("imap.gmail.com", 993, timeout=60) as box:
        box.login(user, password)
        if box.select(_all_mail(box), readonly=True)[0] != "OK":
            raise SourceError("no se abre el buzón")
        found = _notices(box, first)
    tests = sorted(day for day, subject in found if subject.startswith(_TEST))
    if not tests or date.fromisoformat(tests[-1]) < today - timedelta(days=MAX_QUIET_DAYS):
        raise SourceError("los avisos de la web no llegan a este buzón")
    start = date.fromisoformat(min(day for day, _subject in found))
    forms = Counter(day for day, subject in found if subject.startswith(_FORM))
    orders = Counter(day for day, subject in found if subject.startswith(_PAID))
    sales: dict[str, dict[str, float]] = {"EUR": {}, "USD": {}}
    for day, subject in found:
        if subject.startswith(_PAID) and (amount := _AMOUNT.search(subject)):
            of_day = sales[amount[2]]
            of_day[day] = of_day.get(day, 0) + float(amount[1])
    return {"forms": _filled(forms, start, today), "orders": _filled(orders, start, today),
            "sales_eur": _filled(sales["EUR"], start, today), "sales_usd": _filled(sales["USD"], start, today)}


# ── visits, from Umami ──────────────────────────────────────────────────────

UMAMI = "https://api.umami.is/v1"


def umami(key: str, website: str, today: date, get: Callable[..., Any] = requests.get) -> Series:
    """Visits and pages seen a day. ``sessions`` is what Umami calls a visit."""
    start = datetime.combine(today - timedelta(days=BACK_DAYS), datetime.min.time(), DAY_ZONE)
    end = datetime.combine(today + timedelta(days=1), datetime.min.time(), DAY_ZONE)
    answer = get(f"{UMAMI}/websites/{website}/pageviews", timeout=60, headers={"Authorization": f"Bearer {key}"}, params={
        "startAt": int(start.timestamp() * 1000), "endAt": int(end.timestamp() * 1000) - 1, "unit": "day", "timezone": str(DAY_ZONE)})
    if answer.status_code in (401, 403):
        raise SourceError("Umami rechaza la clave")
    if answer.status_code != 200:
        raise SourceError(f"Umami contestó con un error {answer.status_code}")
    body = answer.json()
    found: Series = {}
    for name, key_in in (("visits", "sessions"), ("pageviews", "pageviews")):
        rows = body.get(key_in)
        if not isinstance(rows, list):
            raise SourceError("Umami contestó algo que no entiendo")
        found[name] = {str(row["x"])[:10]: int(row["y"]) for row in rows}
    counted = [day for by_day in found.values() for day, value in by_day.items() if value]
    if not counted:
        return {}
    return {name: _filled(by_day, date.fromisoformat(min(counted)), today) for name, by_day in found.items()}


# ── BigLobster's networks ───────────────────────────────────────────────────

def meta(today: date) -> tuple[Series, Series]:
    """Instagram's reach and Facebook's views a day, and the followers of today."""
    from plugins.shorts.social import meta as api

    series, followers = api.account_metrics()
    return ({name: dict(by_day) for name, by_day in series.items()},
            {name: {today.isoformat(): count} for name, count in followers.items()})


def youtube(today: date) -> tuple[Series, Series]:
    from plugins.shorts.social import youtube_analytics

    first = today - timedelta(days=BACK_DAYS)
    views, subscribers = youtube_analytics.channel_days(first.isoformat(), today.isoformat())
    series = {"youtube_views": _filled(views, first, date.fromisoformat(max(views)))} if views else {}
    return series, {} if subscribers is None else {"youtube": {today.isoformat(): subscribers}}
