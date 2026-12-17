"""Tests for voz_openrouter's event filter. Run inside the Dograh image (needs pipecat):
docker exec -i voz-api-1 sh -c "cd /app && python -" < test_voz_openrouter.py"""

import unittest

from api.services.pipecat.voz_openrouter import is_openrouter_model, outgoing_event
from pipecat.services.openai.realtime import events


class OutgoingEventTest(unittest.TestCase):
    def test_refused_events_are_dropped(self):
        for ev in (events.ResponseCancelEvent(),
                   events.ConversationItemTruncateEvent(item_id="i", content_index=0, audio_end_ms=1)):
            self.assertIsNone(outgoing_event(ev, True))

    def test_audio_waits_for_the_session(self):
        ev = events.InputAudioBufferAppendEvent(audio="AAAA")
        self.assertIsNone(outgoing_event(ev, False))
        self.assertIs(outgoing_event(ev, True), ev)

    def test_response_create_keeps_only_instructions(self):
        ev = events.ResponseCreateEvent(response=events.ResponseProperties(
            output_modalities=["audio"], instructions="Saluda", tool_choice="none"))
        out = outgoing_event(ev, True).model_dump(exclude_none=True)["response"]
        self.assertEqual(out["instructions"], "Saluda")
        self.assertNotIn("tool_choice", out)
        bare = outgoing_event(events.ResponseCreateEvent(
            response=events.ResponseProperties(output_modalities=["audio"])), True)
        self.assertNotIn("tool_choice", bare.model_dump(exclude_none=True).get("response", {}))

    def test_other_events_pass(self):
        ev = events.InputAudioBufferClearEvent()
        self.assertIs(outgoing_event(ev, True), ev)

    def test_openrouter_ids(self):
        self.assertTrue(is_openrouter_model("google/gemini-3.8-live"))
        self.assertFalse(is_openrouter_model("gpt-realtime-2"))
        self.assertFalse(is_openrouter_model(None))


unittest.main(argv=["x", "-v"], exit=False)
