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
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, date, datetime, timedelta
from email import message_from_bytes, policy
from email.utils import parseaddr, parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit

from defusedxml.ElementTree import fromstring

from cron.fork_ext.run_days import DAY_ZONE
from hermes_cli.bl_metrics import counter, store
from hermes_cli.bl_purge import host_of

BACK_DAYS = 120
GOOGLE_DAYS = 480  # Google keeps some 16 months
Series = dict[str, dict[str, float]]


class SourceError(RuntimeError):
    """What went wrong, in words the owner can read."""


class NotCounted(Exception):
    """The place answers, but does not count this: no figure, and nothing broken either."""


def _span(first: date, last: date) -> list[str]:
    return [(first + timedelta(days=n)).isoformat() for n in range((last - first).days + 1)]


def _filled(found: Mapping[str, float], first: date, last: date) -> dict[str, float]:
    return {day: found.get(day, 0) for day in _span(first, last)}


# ── Google ──────────────────────────────────────────────────────────────────

def google(request: Callable[..., dict], prop: str, today: date, rows: Callable[..., list[dict]]) -> Series:
    """What Google counts a day, up to its last one. ``rows`` is the watch's reader.

    ``google_rank`` is position by impressions: divided by the impressions of any days it is their average position."""
    first = today - timedelta(days=GOOGLE_DAYS)
    found = {str(r["keys"][0]): r for r in rows(request, prop, first, today, ["date"], GOOGLE_DAYS + 1)}
    if not found:
        return {}
    start, last = date.fromisoformat(min(found)), date.fromisoformat(max(found))  # before that Google had no data of this site
    rank = {day: round(float(r.get("position") or 0) * int(r.get("impressions") or 0), 1) for day, r in found.items()}
    return {name: _filled({day: int(r.get(key) or 0) for day, r in found.items()}, start, last)
            for name, key in (("google_clicks", "clicks"), ("google_impressions", "impressions"))} | {
                "google_rank": _filled(rank, start, last)}


# table: (Google's dimension, rows kept of the last 30 days, of a month, only the pages like this)
_TABLES = {"google_queries": ("query", 100, 50, ""), "google_pages": ("page", 100, 50, ""), "google_countries": ("country", 30, 30, ""),
           "google_devices": ("device", 3, 3, ""), "google_articles": ("page", 1000, 1000, "/blog/")}


def article_key(address: str) -> str:
    """A page's path, the same however the address is written."""
    return urlsplit(address).path.removesuffix(".html").rstrip("/") or "/"


def _table(name: str, host: str, found: list[dict]) -> list[list]:
    """``[[label, clicks, impressions, average position], …]``, a page with and without www. as one."""
    added: dict[str, list[float]] = {}
    for row in found:
        label = str(row["keys"][0])
        if name == "google_articles":
            if host_of(label) != host:
                continue
            label = article_key(label)
        elif name == "google_pages":
            label = (urlsplit(label).path or "/") if host_of(label) == host else label.partition("://")[2]
        clicks, seen = int(row.get("clicks") or 0), int(row.get("impressions") or 0)
        before = added.get(label, [0, 0, 0.0])
        added[label] = [before[0] + clicks, before[1] + seen, before[2] + float(row.get("position") or 0) * seen]
    return sorted(([label, int(clicks), int(seen), round(rank / seen, 1) if seen else 0] for label, (clicks, seen, rank) in added.items()),
                  key=lambda row: (-row[1], -row[2], row[0]))


def google_tables(request: Callable[..., dict], prop: str, rows: Callable[..., list[dict]], host: str, first: date, last: date,
                  settled: str) -> Iterator[tuple[str, str, list[list]]]:
    """``(table, period, rows)`` of the 30 days up to ``last``, and of each month since ``first``.

    One by one, so what Google gave before failing is kept. ``settled``: the months before this one
    (``2026-11``) were already whole when they were read, and are not asked again."""
    periods = [(store.RECENT, last - timedelta(days=29), last)]
    month = first.replace(day=1)
    while month <= last:
        after = (month + timedelta(days=32)).replace(day=1)
        if f"{month:%Y-%m}" >= settled:
            periods.append((f"{month:%Y-%m}", month, min(last, after - timedelta(days=1))))
        month = after
    for period, start, end in periods:
        for name, (dimension, recent, monthly, page) in _TABLES.items():
            limit = recent if period == store.RECENT else monthly
            yield name, period, _table(name, host, rows(request, prop, start, end, [dimension], limit, page))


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
    forms = Counter(_day_of(m.get("created_at")) for m in _rows(get("/api/contact"), "messages"))
    orders: Counter[str] = Counter()
    cancelled: Counter[str] = Counter()
    sales: Counter[str] = Counter()
    for order in _rows(get("/api/reservations"), "reservations"):
        day, cents = _day_of(order.get("created_at")), order.get("total_cents")
        orders[day] += 1
        cancelled[day] += order.get("status") == "cancelled"
        sales[day] += cents if isinstance(cents, int) else 0
    # Further back than BACK_DAYS only from its first message or order: before that, the site may not have existed.
    longest = (today - timedelta(days=store.KEEP_DAYS)).isoformat()
    first = date.fromisoformat(min([day for day in (*forms, *orders) if day > longest] + [(today - timedelta(days=BACK_DAYS)).isoformat()]))
    return {"forms": _filled(forms, first, today), "orders": _filled(orders, first, today),
            "orders_cancelled": _filled(cancelled, first, today),
            "sales_eur": _filled({day: cents / 100 for day, cents in sales.items()}, first, today)}


ORDERS_A_RUN = 60  # each one is a request to the customer's site


def products(get: Callable[[str], Any], today: date, counted: set[int]) -> tuple[dict[str, dict[str, list]], set[int]]:
    """``({day: {product: [units, cents]}}, the orders just read)`` of the newest orders not in ``counted``.

    The list has no products, so each order is opened once in its life."""
    longest = (today - timedelta(days=store.KEEP_DAYS)).isoformat()
    pending = [order for order in _rows(get("/api/reservations"), "reservations")
               if type(order.get("id")) is int and order["id"] not in counted and _day_of(order.get("created_at")) > longest]
    found: dict[str, dict[str, list]] = {}
    read = set()
    for order in pending[:ORDERS_A_RUN]:
        by_name = found.setdefault(_day_of(order["created_at"]), {})
        for item in _rows(get(f"/api/reservations/{order['id']}"), "items"):
            name, units = str(item.get("product_name") or "")[:120], int(item.get("quantity") or 0)
            before = by_name.get(name, [0, 0])
            by_name[name] = [before[0] + units, before[1] + units * int(item.get("unit_price_cents") or 0)]
        read.add(order["id"])
    return found, read


def visits(get: Callable[[str], Any]) -> dict[str, counter.Day]:
    """What the site's own cookie-free counter has. A day it was off has no row, so it stays unknown."""
    try:
        answer = get("/api/visits")
    except RuntimeError as error:
        if str(error).startswith("HTTP 404 "):  # a site older than 1.56.0
            raise NotCounted from None
        raise
    days = _rows(answer, "days")
    if not answer.get("enabled") and not days:
        raise NotCounted
    return {date.fromisoformat(row["day"]).isoformat(): counter.read_day(row) for row in days}


def _per_day(articles: Mapping[str, Mapping[str, str]], today: date) -> Series:
    days = Counter(article["fecha"] for article in articles.values())
    return {"articles": _filled(days, date.fromisoformat(min(days)), today) if days else {}}


def site_articles(get: Callable[[str], Any], today: date) -> tuple[dict[str, dict[str, str]], Series]:
    """``{path: {titulo, fecha}}`` of what is published on a customer's blog, a translation apart from its original."""
    found = {}
    for post in _rows(get("/api/blog/posts"), "posts"):
        day = _day_of(post.get("created_at"))
        if day and post.get("status") == "published" and not post.get("translation_of"):
            found[article_key(str(post.get("url") or f"/blog/{post.get('slug')}"))] = {"titulo": str(post.get("title") or "")[:200], "fecha": day}
    return found, _per_day(found, today)


def own_articles(fetch: Callable[[str], bytes], today: date) -> tuple[dict[str, dict[str, str]], Series]:
    """The same of biglobster.top, from its two feeds, which list every post."""
    found = {}
    for feed in ("/feed.xml", "/es/feed.xml"):
        for item in fromstring(fetch(f"https://{store.OWN_HOST}{feed}")).iter("item"):
            title, link, at = (item.findtext(tag) or "" for tag in ("title", "link", "pubDate"))
            found[article_key(link)] = {"titulo": title[:200], "fecha": parsedate_to_datetime(at).date().isoformat()}
    if not found:
        raise SourceError("la web no dio la lista de artículos")
    return found, _per_day(found, today)


# ── the hourly watcher ──────────────────────────────────────────────────────

def watched(days: Mapping[date, dict], host: str, spends: Callable[[str], bool]) -> Series:
    """The hourly look at the site, and what OpenRouter charged the keys ``spends`` says are this project's."""
    found: Series = {}
    for day, facts in days.items():
        looks = [site for site in (facts.get("sites") or {}).values() if isinstance(site, dict) and site.get("host") == host]
        if looks:
            for name, key in (("web_checked", "checked"), ("web_down", "down")):
                found.setdefault(name, {})[day.isoformat()] = sum(int(site.get(key) or 0) for site in looks)
        spent = [float(dollars) for holder, dollars in (facts.get("spend") or {}).items() if spends(holder)]
        if spent:
            found.setdefault("ai_spend", {})[day.isoformat()] = round(sum(spent), 4)
    if not found:
        raise NotCounted
    return found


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


# ── BigLobster's networks ───────────────────────────────────────────────────

def meta(today: date) -> tuple[Series, Series]:
    """Instagram's reach and Facebook's views a day, and the followers of today."""
    from plugins.shorts.social import meta as api

    series, followers = api.account_metrics()
    return ({name: dict(by_day) for name, by_day in series.items()},
            {name: {today.isoformat(): count} for name, count in followers.items()})


def _without_none(row: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in row.items() if value is not None and key != "enlace"}


POST_DAYS = 30


def meta_posts() -> dict[str, dict[str, Any]]:
    """``{link: figures}`` of what we posted on Facebook and Instagram this month. What Meta does not give is left out."""
    from plugins.shorts.social import meta as api

    return {row["enlace"]: _without_none(row) for row in api.post_metrics(POST_DAYS, with_text=True) if row.get("enlace")}


def youtube(today: date) -> tuple[Series, Series]:
    """``youtube_seconds`` and ``youtube_percent`` are multiplied by the day's views, to average any days with them."""
    from plugins.shorts.social import youtube_analytics

    days, subscribers = youtube_analytics.channel_days((today - timedelta(days=GOOGLE_DAYS)).isoformat(), today.isoformat())
    series: Series = {}
    if days:
        first, last = date.fromisoformat(min(days)), date.fromisoformat(max(days))
        for name, figure in (("views", lambda d: d["views"]), ("minutes", lambda d: d["estimatedMinutesWatched"]),
                             ("likes", lambda d: d["likes"]), ("shares", lambda d: d["shares"]),
                             ("seconds", lambda d: round(d["averageViewDuration"] * d["views"])),
                             ("percent", lambda d: round(d["averageViewPercentage"] * d["views"], 1))):
            series[f"youtube_{name}"] = _filled({day: figure(d) for day, d in days.items()}, first, last)
    return series, {} if subscribers is None else {"youtube": {today.isoformat(): subscribers}}


def youtube_videos(today: date) -> dict[str, dict[str, Any]]:
    from plugins.shorts.social import youtube_analytics

    return {f"https://www.youtube.com/watch?v={v['video']}": {
        "fecha": v["published"], "red": "youtube", "tipo": "vídeo", "texto": v["title"][:80], "vistas": int(v["views"]), "likes": int(v["likes"]),
        "compartidos": int(v["shares"]), "segundos": round(v["averageViewDuration"]), "porcentaje": round(v["averageViewPercentage"], 1)}
        for v in youtube_analytics.channel_videos(today.isoformat())}
