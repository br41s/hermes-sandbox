"""model_watch reads the image model the plugin really runs when the service env sets none.

Boot no longer writes an image model into any profile (Brais, 2026-12-16): the OpenRouter
image plugin takes ``OPENROUTER_IMAGE_MODEL`` first and its own ``DEFAULT_MODEL`` after that,
so that default, not a boot constant, is the model the watch must compare.
"""

from hermes_cli.fork_ext.boot_reconcile import AUDITOR_ORCHESTRATOR_DEFAULT, FALLBACK_MODEL_DEFAULT
from model_watch import watch
from plugins.image_gen.openrouter import DEFAULT_MODEL


def test_the_watch_defaults_are_the_live_ones_not_its_hardcoded_fallback():
    assert watch._load_defaults() == (FALLBACK_MODEL_DEFAULT, AUDITOR_ORCHESTRATOR_DEFAULT, DEFAULT_MODEL)
