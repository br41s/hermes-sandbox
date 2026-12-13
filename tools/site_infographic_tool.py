"""``site_infographic``: the Infographic Engineer's WordPress tool (fork-owned).

A tool of its own rather than more ``bl_site_publish`` actions, so the schema every bl-site
rental sends on each call stays byte-for-byte what it was: only the WordPress infographic
lane (``scripts/provision_bl_client.py`` ``WORDPRESS_AGENT_SOURCES``) carries this toolset.
The work is in ``tools/site_adapters/wordpress_infographic.py``; this module is the schema,
the platform gate and the error shape. Registered by the bundled ``bl_site`` plugin.
"""

from __future__ import annotations

from tools.bl_site_publish_tool import _download_bytes
from tools.registry import tool_error
from tools.site_adapters import platform_refusal
from tools.site_adapters import wordpress_infographic

TOOL = "site_infographic"

SITE_INFOGRAPHIC_SCHEMA = {
    "name": TOOL,
    "description": (
        "Add ONE infographic (inline SVG, or an HTML table) to ONE agent-written post on this "
        "profile's WordPress. You never write markup to the site yourself: this tool sanitises "
        "it, validates it, builds the figure and saves it. "
        "action='candidates': the posts you may illustrate (oldest first), the site's 'palette' "
        "(literal hex roles: ink, slate, atext, accent, deep, on_accent, ground), 'delivery' "
        "('inline_svg' or 'png') and the 'previous' graphic's schematic and archetype. "
        "action='plate' with 'image_url' (what image_generate returned): snaps the artwork to the "
        "palette and gates it; returns 'usable' and a 'plate_id'. "
        "action='check' with 'post_id', 'format' ('svg' or 'table'), 'svg' or 'table', "
        "'before_heading', 'caption' (and for delivery 'png': 'alt' and 'summary'; optional "
        "'plates'): runs every check insert runs and writes nothing; returns 'findings'. "
        "action='insert' with the same fields plus 'base_hash' (the content_hash from check or "
        "get_post), 'schematic' and 'archetype': uploads the artwork, inserts the figure right "
        "before that heading and saves the post. "
        "action='skip' with 'post_id' and 'reason': records that a post does not suit a graphic, "
        "so later runs move on."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["candidates", "plate", "check", "insert", "skip"]},
            "post_id": {"type": "string", "description": "The post's id, from 'candidates'."},
            "image_url": {"type": "string", "description": "For plate: the URL or file path image_generate returned."},
            "format": {"type": "string", "enum": ["svg", "table"]},
            "svg": {"type": "string", "description": 'One <svg viewBox="0 0 800 H" role="img"> with <title> and <desc>.'},
            "table": {"type": "string", "description": "One <table>, no attributes but scope/colspan/rowspan."},
            "before_heading": {
                "type": "string",
                "description": "The exact text of the h2/h3 the graphic goes right before (never after the FAQ).",
            },
            "caption": {"type": "string", "description": "The figcaption: the conclusion, in the article's language."},
            "alt": {"type": "string", "description": "For delivery 'png': the image's alt text, describing the graphic."},
            "summary": {
                "type": "array",
                "items": {"type": "string"},
                "description": "For delivery 'png': the graphic's data as 2-12 short lines, shown as a list.",
            },
            "plates": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "plate_id": {"type": "string"},
                        "rect": {"type": "array", "items": {"type": "integer"}, "description": "[x, y, width, height]"},
                    },
                },
                "description": "Usable plates and where they sit on the 800-wide canvas (at most 2).",
            },
            "base_hash": {"type": "string", "description": "For insert: the content_hash check returned."},
            "schematic": {"type": "string", "description": "For insert: the schematic used, e.g. 'QUANTITY'."},
            "archetype": {"type": "string", "description": "For insert: the layout archetype, e.g. 'SPLIT'."},
            "reason": {"type": "string", "description": "For skip: one line on why the post gets no graphic."},
        },
        "required": ["action"],
    },
}


def site_infographic(args: dict) -> str:
    refusal = platform_refusal(TOOL)
    if refusal:
        return tool_error(refusal)
    action = str(args.get("action") or "")
    try:
        return wordpress_infographic.run(action, args, download=_download_bytes)
    except RuntimeError as error:  # Refusal and WordPressError are RuntimeErrors
        return tool_error(str(error))


def register(ctx) -> None:
    """Add this tool to Hermes. Called by the bundled ``bl_site`` plugin (plugins/bl_site/)."""
    ctx.register_tool(
        name=TOOL,
        toolset=TOOL,
        schema=SITE_INFOGRAPHIC_SCHEMA,
        handler=lambda args, **kw: site_infographic(args),
    )
