"""Stand-ins for the prompts of the private repo (``hermes_cli/fork_ext/private_files.py``).

Code that creates or syncs jobs needs *a* prompt file, not the real text: that lives in
br41s/hermes-privado, with the tests about what it says.
"""

from pathlib import Path


def stand_ins(root: Path, monkeypatch) -> Path:
    """Make ``root`` the private checkout, with one stand-in for every prompt the setup scripts name."""
    from scripts import provision_bl_client as provision
    from scripts import setup_explorador_job as explorador

    sources = {spec[0] for catalog in (provision.AGENT_SOURCES, provision.WORDPRESS_AGENT_SOURCES)
               for spec in catalog.values()}
    for source in sources | {explorador.PROMPT_SOURCE, "gap-hunter/biglobster-gap-hunter.prompt"}:
        path = root / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"Stand-in for {source}.\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_PRIVATE_DIR", str(root))
    return root
