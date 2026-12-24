"""The WordPress Infographic Engineer prompt shares the drawing rules word for word.

One set of drawing rules serves every site (infographic/infographic-engineer.prompt says
"Never edit this prompt's rules for one client"). The WordPress lane needs its own prompt only
because it has no terminal: each script the shared prompt runs over the shell is a
``site_infographic`` action there. These pin that the rules did not fork with it.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SHARED = ROOT / "infographic" / "infographic-engineer.prompt"
WORDPRESS = ROOT / "infographic" / "wordpress-infographic-engineer.prompt"

SHARED_SECTIONS = (
    ("2. THE ARTWORK NEVER CARRIES INFORMATION.", "   Nothing machine-checks that a plate is textless"),
    ("Read the whole article.", "If neither helps"),
    ("BUILD THE GRAPHIC AROUND THE DRAWING", "THE SYSTEM IS FIXED."),
    ("THE BAR. A numbered vertical stack", "FORMAT. A poster is a fixed-palette printed plate"),
    ('  - `viewBox="0 0 800 <height>"`.', "  - COMPUTE THE GEOMETRY, DO NOT TYPE IT."),
    ("1. WRITE THE BRIEF.", "2. GENERATE with"),
    ("Place the block immediately BEFORE the heading", "Always place it in a normal section, above the FAQ."),
)


def _section(text, start, end):
    begin = text.index(start)
    return text[begin:text.index(end, begin)]


def test_the_drawing_rules_are_the_shared_prompts_word_for_word():
    shared = SHARED.read_text(encoding="utf-8")
    wordpress = WORDPRESS.read_text(encoding="utf-8")
    for start, end in SHARED_SECTIONS:
        assert _section(wordpress, start, end) == _section(shared, start, end), start


def test_every_step_goes_through_the_tool_never_the_shell():
    text = WORDPRESS.read_text(encoding="utf-8")
    for action in ("candidates", "plate", "check", "insert", "skip"):
        assert f'action:"{action}"' in text, action
    assert '`bl_site_publish`\naction:"get_post"' in text or 'action:"get_post"' in text
    # The bl-site lane's shell steps must not leak in: there is no terminal to run them.
    for shell_step in ("python3 ", "printenv", "mktemp", "git ", "upload_image", "/api/"):
        assert shell_step not in text, shell_step
    assert "[SILENT]" in text and "RUN FAILED" in text


def test_it_only_ever_illustrates_agent_posts_and_never_rewrites_the_body():
    text = WORDPRESS.read_text(encoding="utf-8")
    assert "Only the posts an agent wrote" in text
    assert 'Never send `bl_site_publish`\n   action:"update_blog_post"' in text
