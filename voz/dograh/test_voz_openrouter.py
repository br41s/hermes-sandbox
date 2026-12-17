"""Tests for voz_openrouter's event filter. Run inside the Dograh image (needs pipecat):
docker exec -i voz-api-1 sh -c "cd /app && python -" < test_voz_openrouter.py"""

import unittest

import json

from api.services.pipecat.voz_openrouter import (
    SKIPPED_MESSAGE,
    is_openrouter_model,
    normalize_server_message,
    outgoing_event,
)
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


class NormalizeServerMessageTest(unittest.TestCase):
    def test_speech_started_nulls_are_filled(self):
        raw = '{"type":"input_audio_buffer.speech_started","event_id":"event_52","audio_start_ms":null,"item_id":null}'
        evt = events.parse_server_event(normalize_server_message(raw))
        self.assertEqual((evt.audio_start_ms, evt.item_id), (0, ""))

    def test_speech_stopped_nulls_are_filled(self):
        raw = '{"type":"input_audio_buffer.speech_stopped","event_id":"e","audio_end_ms":null,"item_id":null}'
        self.assertEqual(events.parse_server_event(normalize_server_message(raw)).audio_end_ms, 0)

    def test_caller_transcript_nulls_are_filled(self):
        raw = '{"type":"conversation.item.input_audio_transcription.completed","event_id":"e","item_id":null,"content_index":null,"transcript":"hola"}'
        self.assertEqual(events.parse_server_event(normalize_server_message(raw)).transcript, "hola")

    def test_unreadable_message_is_skipped(self):
        raw = '{"type":"response.done","event_id":"e","response":null}'
        self.assertEqual(normalize_server_message(raw), SKIPPED_MESSAGE)
        self.assertIsNone(events.parse_server_event(SKIPPED_MESSAGE))

    def test_unreadable_error_is_not_skipped(self):
        raw = '{"type":"error","event_id":"e","error":null}'
        evt = events.parse_server_event(normalize_server_message(raw))
        self.assertEqual((evt.type, evt.error.code), ("error", "unreadable_error"))

    def test_good_message_passes(self):
        raw = '{"type":"openrouter.keepalive"}'
        self.assertEqual(json.loads(normalize_server_message(raw)), json.loads(raw))


unittest.main(argv=["x", "-v"], exit=False)
