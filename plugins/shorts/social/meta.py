"""Facebook Page Reels and Instagram Reels/Stories through the Graph API (free).

Replaces Zernio (free for two accounts only) with direct calls. Every upload
is a *resumable* upload from the local file, so no public video URL is
needed, unlike Instagram's ``video_url`` flow.

Credentials — one long-lived **Page** access token covers both networks when
the Instagram professional account is linked to the Facebook Page:

    META_PAGE_ID            numeric Facebook Page id
    META_PAGE_ACCESS_TOKEN  long-lived Page token (never expires when minted
                            from a long-lived user token); needs
                            pages_manage_posts, pages_read_engagement,
                            instagram_basic, instagram_content_publish, and
                            pages_manage_engagement, pages_read_user_content,
                            instagram_manage_comments,
                            instagram_manage_insights, read_insights for the
                            comments and metrics jobs that follow
    META_IG_USER_ID         the Instagram professional account id
    META_DM_PAGE_TOKEN      optional Page token used only by private_reply
                            (falls back to META_PAGE_ACCESS_TOKEN)
    META_GRAPH_VERSION      default v23.0
    META_PUBLISH_MODE       ``live`` posts to Meta; anything else is shadow
                            mode (decide and report, post nothing)

A regular Page video (the series episodes, not a Reel) goes through
``facebook_video``: one multipart POST to ``graph-video.facebook.com``.

Instagram processes a video asynchronously. Publishing waits for it, bounded:
if processing outlasts the budget, the container id is returned as
``pending`` and the next call resumes it instead of uploading again.
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Optional

from plugins.shorts._env import env

logger = logging.getLogger(__name__)

TIMEOUT = 300.0
PROCESS_BUDGET = 240.0
POLL_EVERY = 10.0
IG_UPLOAD_ATTEMPTS = 3    # Meta cuts ingest at ~33 s: a 400 ProcessingFailedError; retries send a 720p copy (2026-11-16)
IG_RETRY_WAIT = 20.0

REQUIRED_ENV = ("META_PAGE_ID", "META_PAGE_ACCESS_TOKEN")

# A Graph API id: digits, optionally one underscore between two (``123_456``).
# Anything else could walk into another endpoint through the URL path.
COMMENT_ID = re.compile(r"^\d+(_\d+)?$")


class MetaError(RuntimeError):
    pass


def _v() -> str:
    return env("META_GRAPH_VERSION", "v23.0")


def graph() -> str:
    return f"https://graph.facebook.com/{_v()}"


def configured(instagram: bool = False) -> bool:
    keys = REQUIRED_ENV + (("META_IG_USER_ID",) if instagram else ())
    return all(env(k) for k in keys)


def publish_mode() -> str:
    """``live`` posts to Meta; anything else is shadow mode (post nothing)."""
    return "live" if env("META_PUBLISH_MODE").strip().lower() == "live" else "shadow"


def targets() -> list[str]:
    """Where a studio short goes on Meta. None in shadow mode: it is the owner's switch for both networks."""
    if publish_mode() != "live":
        return []
    return (["facebook"] if configured() else []) + (
        ["instagram_reel", "instagram_story"] if configured(instagram=True) else [])


def _token() -> str:
    return env("META_PAGE_ACCESS_TOKEN")


def _client():
    import httpx

    return httpx.Client(timeout=TIMEOUT, follow_redirects=True)


def _json(resp, what: str) -> dict[str, Any]:
    try:
        body = resp.json()
    except Exception:
        body = {}
    if resp.status_code >= 400 or (isinstance(body, dict) and body.get("error")):
        err = body.get("error", {}) if isinstance(body, dict) else {}
        raise MetaError(f"{what}: HTTP {resp.status_code} {err.get('message') or resp.text[:300]}")
    return body


def _rupload(client, url: str, video: Path) -> dict[str, Any]:
    data = video.read_bytes()
    resp = client.post(url, content=data, headers={
        "Authorization": f"OAuth {_token()}",
        "offset": "0",
        "file_size": str(len(data)),
        "Content-Type": "application/octet-stream",
    })
    return _json(resp, "upload video bytes")


# ---------------------------------------------------------------------------
# Facebook Page Reel
# ---------------------------------------------------------------------------

def facebook_reel(video: Path, description: str, ai_generated: bool = False) -> dict[str, Any]:
    if not configured():
        raise MetaError("Meta is not configured (META_PAGE_ID / META_PAGE_ACCESS_TOKEN)")
    page = env("META_PAGE_ID")
    with _client() as client:
        start = _json(client.post(f"{graph()}/{page}/video_reels",
                                  data={"upload_phase": "start", "access_token": _token()}),
                      "start Facebook reel")
        video_id = start["video_id"]
        upload_url = start.get("upload_url") or f"https://rupload.facebook.com/video-upload/{_v()}/{video_id}"
        _rupload(client, upload_url, video)
        finish = {"upload_phase": "finish", "video_id": video_id, "video_state": "PUBLISHED",
                  "description": description[:2200], "access_token": _token()}
        if ai_generated:
            finish["is_ai_generated"] = "true"
        _json(client.post(f"{graph()}/{page}/video_reels", data=finish), "publish Facebook reel")
    return {"id": video_id, "url": f"https://www.facebook.com/reel/{video_id}"}


def facebook_video(video: Path, title: str, description: str) -> dict[str, Any]:
    """A regular (non-Reel) Page video, one multipart upload from the local file."""
    if not configured():
        raise MetaError("Meta is not configured (META_PAGE_ID / META_PAGE_ACCESS_TOKEN)")
    page = env("META_PAGE_ID")
    with _client() as client, open(video, "rb") as handle:
        resp = client.post(f"https://graph-video.facebook.com/{_v()}/{page}/videos",
                           data={"title": title[:255], "description": description[:5000],
                                 "access_token": _token()},
                           files={"source": (video.name, handle, "video/mp4")})
        body = _json(resp, "upload Facebook video")
    return {"id": body["id"], "url": f"https://www.facebook.com/{page}/videos/{body['id']}"}


# ---------------------------------------------------------------------------
# Instagram
# ---------------------------------------------------------------------------

def _cover_url(client, cover: Path) -> Optional[str]:
    """Host the titled cover as an unpublished Page photo; return its CDN URL.

    Instagram's ``cover_url`` must be public. An unpublished Page photo gives
    one without any hosting of our own and never appears on the Page.
    """
    page = env("META_PAGE_ID")
    with open(cover, "rb") as handle:
        resp = client.post(f"{graph()}/{page}/photos",
                           data={"published": "false", "access_token": _token()},
                           files={"source": (cover.name, handle, "image/jpeg")})
    photo = _json(resp, "stage cover")
    info = _json(client.get(f"{graph()}/{photo['id']}",
                            params={"fields": "images", "access_token": _token()}), "read cover")
    images = sorted(info.get("images") or [], key=lambda i: i.get("width", 0), reverse=True)
    return images[0]["source"] if images else None


def _container_status(client, container_id: str) -> str:
    """One status read, no polling: did Meta finish the container despite the 400?

    An unreadable status counts as "not finished", so the retry goes on: this read
    must never turn a retryable upload failure into a fatal one.
    """
    import httpx

    try:
        info = _json(client.get(f"{graph()}/{container_id}",
                                params={"fields": "status_code,status", "access_token": _token()}),
                     "container status")
    except (MetaError, httpx.HTTPError) as exc:
        logger.warning("Instagram container %s status unreadable (%s); retrying the upload", container_id, exc)
        return ""
    return info.get("status_code", "")


def _wait_container(client, container_id: str, budget: float) -> str:
    deadline = time.time() + budget
    status = ""
    while time.time() < deadline:
        info = _json(client.get(f"{graph()}/{container_id}",
                                params={"fields": "status_code,status", "access_token": _token()}),
                     "container status")
        status = info.get("status_code", "")
        if status == "FINISHED":
            return status
        if status in ("ERROR", "EXPIRED"):
            raise MetaError(f"Instagram rejected the video: {info.get('status')}")
        time.sleep(POLL_EVERY)
    return status or "IN_PROGRESS"


def _publish_container(client, container_id: str) -> dict[str, Any]:
    ig = env("META_IG_USER_ID")
    media = _json(client.post(f"{graph()}/{ig}/media_publish",
                              data={"creation_id": container_id, "access_token": _token()}),
                  "publish to Instagram")
    info = _json(client.get(f"{graph()}/{media['id']}",
                            params={"fields": "permalink", "access_token": _token()}), "permalink")
    return {"id": media["id"], "url": info.get("permalink")}


def _lighter_copy(video: Path) -> Optional[Path]:
    """A 720-px-wide copy of ``video``: Meta's ingest is bounded by pixels x frames, not by MB."""
    out = video.with_name(video.stem + ".ig720.mp4")
    try:
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(video), "-vf", "scale='min(720,iw)':-2",
                        "-c:v", "libx264", "-profile:v", "high", "-preset", "veryfast", "-crf", "20",
                        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart",
                        str(out)],
                       check=True, stdin=subprocess.DEVNULL, capture_output=True, timeout=300)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
        logger.warning("Instagram 720p copy failed (%s); retrying with the full-resolution video", exc)
        out.unlink(missing_ok=True)
        return None
    return out


def _upload_with_retries(client, ig: str, data: dict[str, Any], video: Path, kind: str,
                         warnings: list[str]) -> str:
    """Fresh container per attempt; retries carry a 720p copy. Returns the container id.

    A ``ProcessingFailedError`` is sometimes spurious: one status read decides whether
    Meta already finished that very container before the retry throws it away.
    """
    last: Optional[MetaError] = None
    light: Optional[Path] = None
    light_used = False
    container_id = ""
    try:
        for attempt in range(1, IG_UPLOAD_ATTEMPTS + 1):
            container = _json(client.post(f"{graph()}/{ig}/media", data=data), f"create {kind} container")
            container_id = container["id"]
            if attempt == 2:
                light = _lighter_copy(video)
            source = light if light is not None else video
            try:
                _rupload(client, f"https://rupload.facebook.com/ig-api-upload/{_v()}/{container_id}", source)
                last = None
                light_used = source is not video
                break
            except MetaError as exc:
                if not ("ProcessingFailedError" in str(exc) or "HTTP 5" in str(exc)):
                    raise
                last = exc
                if "ProcessingFailedError" not in str(exc):
                    if attempt < IG_UPLOAD_ATTEMPTS:
                        time.sleep(IG_RETRY_WAIT)
                    continue
                time.sleep(IG_RETRY_WAIT)
                if _container_status(client, container_id) == "FINISHED":
                    last = None
                    light_used = source is not video
                    warnings.append("Instagram answered ProcessingFailedError but finished processing the upload")
                    break
        if last is not None:
            raise MetaError(f"Instagram upload failed after {IG_UPLOAD_ATTEMPTS} attempts: {last}")
    finally:
        if light is not None:
            light.unlink(missing_ok=True)
    if light_used:
        warnings.append("Instagram got a 720p copy: the full-resolution upload ran past Meta's processing deadline")
    return container_id


def instagram(video: Path, *, kind: str, caption: str = "", cover: Optional[Path] = None,
              pending_container: Optional[str] = None, ai_generated: bool = False) -> dict[str, Any]:
    """Publish a Reel (``kind='reel'``) or Story (``kind='story'``).

    Returns ``{"id", "url"}`` when live, or ``{"pending": container_id}`` when
    Instagram is still processing — call again with ``pending_container``.
    """
    if not configured(instagram=True):
        raise MetaError("Instagram is not configured (META_PAGE_ACCESS_TOKEN / META_IG_USER_ID)")
    ig = env("META_IG_USER_ID")
    warnings = []
    with _client() as client:
        container_id = pending_container
        if not container_id:
            data = {"upload_type": "resumable", "access_token": _token()}
            if kind == "reel":
                data.update({"media_type": "REELS", "caption": caption[:2200], "share_to_feed": "true"})
                if cover is not None and cover.exists():
                    try:
                        url = _cover_url(client, cover)
                        if url:
                            data["cover_url"] = url
                    except MetaError as exc:
                        warnings.append(f"titled cover not attached ({exc}); using a frame from the hook")
                if "cover_url" not in data:
                    data["thumb_offset"] = "1500"  # the hook title is on screen at 1.5s
            elif kind == "story":
                data["media_type"] = "STORIES"
            else:
                raise MetaError(f"unknown Instagram kind {kind!r}")
            if ai_generated:
                data["is_ai_generated"] = "true"
            container_id = _upload_with_retries(client, ig, data, video, kind, warnings)

        status = _wait_container(client, container_id, PROCESS_BUDGET)
        if status != "FINISHED":
            return {"pending": container_id, "status": status, "warnings": warnings}
        result = _publish_container(client, container_id)
    result["warnings"] = warnings
    return result


# ---------------------------------------------------------------------------
# Facebook Page posts and links
# ---------------------------------------------------------------------------

def facebook_link(link: str, message: str) -> dict[str, Any]:
    """Post a link to the Page feed; Facebook builds the preview card itself."""
    if not configured():
        raise MetaError("Meta is not configured (META_PAGE_ID / META_PAGE_ACCESS_TOKEN)")
    page = env("META_PAGE_ID")
    with _client() as client:
        post = _json(client.post(f"{graph()}/{page}/feed",
                                 data={"link": link, "message": message[:5000], "access_token": _token()}),
                     "post link to Facebook")
    return {"id": post["id"], "url": f"https://www.facebook.com/{post['id']}"}


def page_posts(limit: int = 25) -> list[dict[str, Any]]:
    """The Page's published posts and Reels, newest first."""
    if not configured():
        raise MetaError("Meta is not configured (META_PAGE_ID / META_PAGE_ACCESS_TOKEN)")
    page = env("META_PAGE_ID")
    with _client() as client:
        posts = _json(client.get(f"{graph()}/{page}/published_posts",
                                 params={"fields": "id,permalink_url,created_time,message",
                                         "access_token": _token()}), "read Facebook posts")
        reels = _json(client.get(f"{graph()}/{page}/video_reels",
                                 params={"fields": "id,permalink_url,created_time,description",
                                         "access_token": _token()}), "read Facebook reels")
    seen: set = set()
    items = []
    for raw in (posts.get("data") or []) + (reels.get("data") or []):
        if raw.get("id") in seen:
            continue
        seen.add(raw.get("id"))
        url = raw.get("permalink_url")  # relative ("/reel/<id>/") on /video_reels
        items.append({"id": raw.get("id"),
                      "url": f"https://www.facebook.com{url}" if str(url or "").startswith("/") else url,
                      "created": raw.get("created_time"),
                      "text": raw.get("message") or raw.get("description") or ""})
    items.sort(key=lambda item: item.get("created") or "", reverse=True)
    return items[:limit]


def scheduled_texts() -> list[str]:
    """The text of every post and video the Page has scheduled and not published yet."""
    page = env("META_PAGE_ID")
    with _client() as client:
        body = _json(client.get(f"{graph()}/{page}/scheduled_posts",
                                params={"fields": "id,message", "limit": 100, "access_token": _token()}),
                     "read the scheduled Facebook posts")
    return [str(post.get("message") or "") for post in body.get("data") or []]


def page_comments(posts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Top-level comments on ``posts``; ``answered`` once the Page itself replied.

    A Reel is listed both as a published post and as a video, and both return the
    same comments, so each comment id is kept once.
    """
    if not configured():
        raise MetaError("Meta is not configured (META_PAGE_ID / META_PAGE_ACCESS_TOKEN)")
    page = str(env("META_PAGE_ID"))
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    with _client() as client:
        for post in posts:
            try:
                body = _json(client.get(f"{graph()}/{post['id']}/comments", params={
                    "filter": "toplevel", "order": "reverse_chronological",
                    "fields": "id,from{id,name},message,created_time,comments.limit(100){from{id}}",
                    "limit": 50, "access_token": _token()}), "read Facebook comments")
            except MetaError as exc:
                logger.warning("page_comments: skipping post %s: %s", post.get("id"), exc)
                continue
            for comment in body.get("data") or []:
                author = comment.get("from") or {}
                if str(author.get("id")) == page or comment.get("id") in seen:
                    continue
                seen.add(comment.get("id"))
                replies = (comment.get("comments") or {}).get("data") or []
                answered = any(str((reply.get("from") or {}).get("id")) == page for reply in replies)
                out.append({"network": "facebook", "comment_id": comment.get("id"),
                            "author": author.get("name") or "", "text": comment.get("message") or "",
                            "author_id": str(author.get("id") or ""),
                            "created": comment.get("created_time"), "post_url": post.get("url"),
                            "answered": answered})
    return out


# ---------------------------------------------------------------------------
# Instagram media and comments
# ---------------------------------------------------------------------------

def instagram_image(image_url: str, caption: str) -> dict[str, Any]:
    """Publish a single image post; the container is processed and published in one call."""
    if not configured(instagram=True):
        raise MetaError("Instagram is not configured (META_PAGE_ACCESS_TOKEN / META_IG_USER_ID)")
    ig = env("META_IG_USER_ID")
    with _client() as client:
        container = _json(client.post(f"{graph()}/{ig}/media",
                                      data={"image_url": image_url, "caption": caption[:2200],
                                            "access_token": _token()}),
                          "create Instagram image container")
        container_id = container["id"]
        status = _wait_container(client, container_id, PROCESS_BUDGET)
        if status != "FINISHED":
            return {"pending": container_id}
        return _publish_container(client, container_id)


def ig_media(limit: int = 25) -> list[dict[str, Any]]:
    """The Instagram account's recent media, newest first."""
    if not configured(instagram=True):
        raise MetaError("Instagram is not configured (META_PAGE_ACCESS_TOKEN / META_IG_USER_ID)")
    ig = env("META_IG_USER_ID")
    with _client() as client:
        body = _json(client.get(f"{graph()}/{ig}/media", params={
            "fields": "id,permalink,timestamp,caption,media_type,like_count,comments_count",
            "limit": limit, "access_token": _token()}), "read Instagram media")
    return [{"id": media.get("id"), "url": media.get("permalink"), "created": media.get("timestamp"),
             "text": media.get("caption") or "", "type": media.get("media_type"),
             "likes": media.get("like_count"), "comments": media.get("comments_count")}
            for media in body.get("data") or []]


def ig_comments(media: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Top-level comments on ``media``; ``answered`` once our own account replied."""
    if not configured(instagram=True):
        raise MetaError("Instagram is not configured (META_PAGE_ACCESS_TOKEN / META_IG_USER_ID)")
    ig = env("META_IG_USER_ID")
    out: list[dict[str, Any]] = []
    with _client() as client:
        me = _json(client.get(f"{graph()}/{ig}", params={"fields": "username", "access_token": _token()}),
                   "read Instagram username").get("username") or ""
        for item in media:
            try:
                body = _json(client.get(f"{graph()}/{item['id']}/comments", params={
                    "fields": "id,username,text,timestamp,replies.limit(100){username}",
                    "limit": 50, "access_token": _token()}), "read Instagram comments")
            except MetaError as exc:
                logger.warning("ig_comments: skipping media %s: %s", item.get("id"), exc)
                continue
            for comment in body.get("data") or []:
                if comment.get("username") == me:
                    continue
                replies = (comment.get("replies") or {}).get("data") or []
                answered = any(reply.get("username") == me for reply in replies)
                out.append({"network": "instagram", "comment_id": comment.get("id"),
                            "author": comment.get("username") or "", "text": comment.get("text") or "",
                            "author_id": comment.get("username") or "",
                            "created": comment.get("timestamp"), "post_url": item.get("url"),
                            "answered": answered})
    return out


def reply_comment(network: str, comment_id: str, text: str) -> dict[str, Any]:
    """Reply to one comment as the Page (Facebook) or as the professional account (Instagram)."""
    if not COMMENT_ID.fullmatch(comment_id):
        raise MetaError("invalid comment id")
    if network == "facebook":
        if not configured():
            raise MetaError("Meta is not configured (META_PAGE_ID / META_PAGE_ACCESS_TOKEN)")
        path = "comments"
    elif network == "instagram":
        if not configured(instagram=True):
            raise MetaError("Instagram is not configured (META_PAGE_ACCESS_TOKEN / META_IG_USER_ID)")
        path = "replies"
    else:
        raise MetaError(f"unknown network {network!r}")
    with _client() as client:
        body = _json(client.post(f"{graph()}/{comment_id}/{path}",
                                 data={"message": text, "access_token": _token()}),
                     f"reply to {network} comment")
    return {"id": body.get("id")}


def private_reply(comment_id: str, text: str) -> dict[str, Any]:
    """Send the one private reply Meta allows to the author of a comment (either network)."""
    if not COMMENT_ID.fullmatch(comment_id):
        raise MetaError("invalid comment id")
    if not configured():
        raise MetaError("Meta is not configured (META_PAGE_ID / META_PAGE_ACCESS_TOKEN)")
    page = env("META_PAGE_ID")
    token = env("META_DM_PAGE_TOKEN") or _token()
    with _client() as client:
        body = _json(client.post(f"{graph()}/{page}/messages", data={
            "recipient": json.dumps({"comment_id": comment_id}),
            "message": json.dumps({"text": text}, ensure_ascii=False),
            "access_token": token}), "private reply to comment")
    return {"id": body.get("message_id"), "recipient_id": body.get("recipient_id")}


# ---------------------------------------------------------------------------
# Daily metrics
# ---------------------------------------------------------------------------

def _when(raw: Any) -> Optional[datetime]:
    """Meta's ISO timestamps, as an aware UTC datetime (``None`` when unparseable)."""
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        value = datetime.fromisoformat(text)
    except ValueError:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def _metric_value(body: dict[str, Any], name: str) -> Optional[int]:
    # Facebook gives a video metric twice, for its whole life and for the day.
    for item in sorted(body.get("data") or [], key=lambda item: item.get("period") != "lifetime"):
        if item.get("name") != name:
            continue
        values = item.get("values") or []
        if values:
            return values[0].get("value")
        return (item.get("total_value") or {}).get("value")
    return None


def _best_metric(client, path: str, metric: str) -> Optional[int]:
    """One insights metric; a missing or renamed one is ``None``, never an exception."""
    try:
        body = _json(client.get(f"{graph()}/{path}",
                                params={"metric": metric, "access_token": _token()}),
                     f"read {metric}")
    except MetaError as exc:
        logger.warning("post_metrics: %s unavailable for %s: %s", metric, path, exc)
        return None
    return _metric_value(body, metric)


def _facebook_row(client, post: dict[str, Any], created: datetime) -> dict[str, Any]:
    url = post.get("url") or ""
    kind = "reel" if "/reel/" in url else "post"
    likes = comments = shares = None
    try:
        body = _json(client.get(f"{graph()}/{post['id']}", params={
            "fields": "reactions.summary(total_count).limit(0),comments.summary(total_count).limit(0),shares",
            "access_token": _token()}), "read Facebook post metrics")
        likes = ((body.get("reactions") or {}).get("summary") or {}).get("total_count")
        comments = ((body.get("comments") or {}).get("summary") or {}).get("total_count")
        shares = (body.get("shares") or {}).get("count")
    except MetaError as exc:
        logger.warning("post_metrics: no Facebook totals for %s: %s", post.get("id"), exc)
    # Meta withdrew the impressions and reach metrics in 2026 for these two "media view" ones.
    reach = _best_metric(client, f"{post['id']}/insights", "post_total_media_view_unique")
    views = _best_metric(client, f"{post['id']}/insights", "post_media_view")
    return {"fecha": created.date().isoformat(), "red": "facebook", "enlace": url, "tipo": kind,
            "alcance": reach, "vistas": views, "likes": likes, "comentarios": comments,
            "compartidos": shares, "guardados": None}


def _instagram_row(client, media: dict[str, Any], created: datetime) -> dict[str, Any]:
    insights: dict[str, Optional[int]] = {}
    try:
        body = _json(client.get(f"{graph()}/{media['id']}/insights",
                                params={"metric": "reach,views,shares,saved", "access_token": _token()}),
                     "read Instagram insights")
        insights = {name: _metric_value(body, name) for name in ("reach", "views", "shares", "saved")}
    except MetaError as exc:
        logger.warning("post_metrics: combined insights failed for %s (%s); asking one by one", media.get("id"), exc)
        for name in ("reach", "views", "shares", "saved"):
            value = _best_metric(client, f"{media['id']}/insights", name)
            if value is not None:
                insights[name] = value
    return {"fecha": created.date().isoformat(), "red": "instagram", "enlace": media.get("url") or "",
            "tipo": media.get("type") or "", "alcance": insights.get("reach"), "vistas": insights.get("views"),
            "likes": media.get("likes"), "comentarios": media.get("comments"),
            "compartidos": insights.get("shares"), "guardados": insights.get("saved")}


def _without_repeated_reels(posts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A Reel comes twice: as a post, which has the totals and insights, and as a video, which has
    neither. Keep the post: the one whose link names the other's id."""
    named_by_another = {part for post in posts for part in (post.get("url") or "").split("/")
                        if part != str(post.get("id"))}
    return [post for post in posts if str(post.get("id")) not in named_by_another]


def _begins(item: dict[str, Any], wanted: bool) -> dict[str, str]:
    return {"texto": " ".join(str(item.get("text") or "").split())[:80]} if wanted else {}


def _watched(client, item: dict[str, Any], wanted: bool, reel: str = "") -> dict[str, Optional[float]]:
    """How long a video is watched on average, given in milliseconds, and how long it is (only Facebook says).

    ``reel``: the Facebook video's id. The two networks count repeats differently, so neither is held to the other."""
    if not wanted:
        return {}
    value = _best_metric(client, f"{item['id']}/insights", "post_video_avg_time_watched" if reel else "ig_reels_avg_watch_time")
    length = None
    if reel:
        try:
            length = _json(client.get(f"{graph()}/{reel}", params={"fields": "length", "access_token": _token()}),
                           "read the video's length").get("length")
        except MetaError as exc:
            logger.warning("post_metrics: no length for %s: %s", reel, exc)
    return {"segundos": value / 1000 if value is not None else None, "duracion": length}


def post_metrics(days: int = 14, with_text: bool = False, with_watch: bool = False) -> list[dict[str, Any]]:
    """One row per Facebook post and Instagram media created in the last ``days`` days, newest first.

    ``with_text`` adds how each one begins, under ``texto``; ``with_watch``, the seconds a video is watched and lasts, under ``segundos`` and ``duracion``.
    Insights metric names change often, so every metric is best effort: a metric
    that Meta refuses is ``None`` and never fails the table.
    """
    if not configured(instagram=True):
        raise MetaError("Instagram is not configured (META_PAGE_ACCESS_TOKEN / META_IG_USER_ID)")
    cutoff = datetime.now(UTC) - timedelta(days=days)
    rows: list[tuple[datetime, dict[str, Any]]] = []
    with _client() as client:
        for post in _without_repeated_reels(page_posts()):
            created = _when(post.get("created"))
            if created is not None and created >= cutoff:
                rows.append((created, _facebook_row(client, post, created) | _begins(post, with_text)
                             | _watched(client, post, with_watch and "/reel/" in str(post.get("url")),
                                        str(post.get("url")).rstrip("/").rsplit("/", 1)[-1])))
        for media in ig_media():
            created = _when(media.get("created"))
            if created is not None and created >= cutoff:
                rows.append((created, _instagram_row(client, media, created) | _begins(media, with_text)
                             | _watched(client, media, with_watch and media.get("type") == "VIDEO")))
    rows.sort(key=lambda row: row[0], reverse=True)
    return [row for _created, row in rows]


# ---------------------------------------------------------------------------
# The accounts, day by day
# ---------------------------------------------------------------------------

ACCOUNT_DAYS = 28  # Meta refuses a daily series longer than 30


def _daily(client, node: str, metric: str, **extra: str) -> dict[str, int]:
    """One account metric as ``{day: value}``; Meta stamps each value with the end of its day."""
    until = datetime.now(UTC)
    body = _json(client.get(f"{graph()}/{node}/insights", params={
        "metric": metric, "period": "day", "since": int((until - timedelta(days=ACCOUNT_DAYS)).timestamp()),
        "until": int(until.timestamp()), "access_token": _token(), **extra}), f"read daily {metric}")
    found = {}
    for item in body.get("data") or []:
        for value in item.get("values") or [] if item.get("name") == metric else []:
            ended = _when(value.get("end_time"))
            if ended and isinstance(value.get("value"), int):
                found[(ended - timedelta(hours=12)).date().isoformat()] = value["value"]
    return found


def _followers(client, node: str) -> Optional[int]:
    body = _json(client.get(f"{graph()}/{node}", params={"fields": "followers_count", "access_token": _token()}), "read followers")
    count = body.get("followers_count")
    return count if isinstance(count, int) else None


def account_metrics() -> tuple[dict[str, dict[str, int]], dict[str, int]]:
    """``({series: {day: value}}, {network: followers})`` of the Page and of Instagram.

    Best effort, as ``post_metrics``: a metric Meta refuses is left out. All refused raises."""
    if not configured():
        raise MetaError("Meta is not configured (META_PAGE_ID / META_PAGE_ACCESS_TOKEN)")
    page = env("META_PAGE_ID")
    wanted = [("facebook_views", page, "page_media_view", {})]
    nodes = {"facebook": page}
    if configured(instagram=True):
        nodes["instagram"] = env("META_IG_USER_ID")
        wanted.append(("instagram_reach", nodes["instagram"], "reach", {"metric_type": "time_series"}))
    series: dict[str, dict[str, int]] = {}
    followers: dict[str, int] = {}
    failures = []
    with _client() as client:
        for name, node, metric, extra in wanted:
            try:
                if found := _daily(client, node, metric, **extra):
                    series[name] = found
            except MetaError as exc:
                failures.append(exc)
        for network, node in nodes.items():
            try:
                if (count := _followers(client, node)) is not None:
                    followers[network] = count
            except MetaError as exc:
                failures.append(exc)
    for exc in failures:
        logger.warning("account_metrics: %s", exc)
    if failures and not series and not followers:
        raise failures[0]
    return series, followers
