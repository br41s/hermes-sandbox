"""Ali on OpenRouter's realtime API (alpha), paid with the customer's own OpenRouter key.

A flow whose realtime model is an OpenRouter id (it has a slash: ``google/gemini-3.8-live``)
runs through Dograh's OpenAI Realtime service pointed at ``wss://openrouter.ai/api/alpha/realtime``.
OpenRouter translates the OpenAI events for Gemini Live, with gaps measured on 17/12/2026
(tasks/fase-e-autoservicio-plan.md, E0) that this subclass works around:

- The session is configured once per connection: the first ``session.update`` wins and any later
  one is refused (``session_already_configured``), and audio sent before it locks the defaults.
  So the update waits until the call's context (prompt and tools) exists, audio waits for the
  update, and later updates (node changes) are skipped.
- ``response.cancel`` and ``conversation.item.truncate`` do not exist: Gemini stops by itself when
  the caller talks. They are not sent.
- ``response.create`` only takes ``instructions`` (``tool_choice`` makes it fail), and after a tool
  result Gemini goes on by itself, so no response is asked for then.
- Every error event closes Dograh's connection; the refusals above are logged instead.
- There is no transcript of the caller (OpenRouter refuses input transcription), only Ali's.
"""

from loguru import logger

from api.services.pipecat.realtime.openai_realtime import DograhOpenAIRealtimeLLMService
from pipecat.processors.frame_processor import FrameDirection
from pipecat.services.openai.realtime import events

OPENROUTER_REALTIME_URL = "wss://openrouter.ai/api/alpha/realtime"

# Client events OpenRouter's Gemini Live refuses; sending one would end the call.
DROPPED_EVENTS = frozenset({"response.cancel", "conversation.item.truncate", "output_audio_buffer.clear"})
# Error codes for what this class already avoids or skips; never fatal here.
TOLERATED_ERRORS = frozenset({"unsupported_event", "session_already_configured", "unsupported_option"})


def is_openrouter_model(model: str | None) -> bool:
    """OpenRouter ids carry the provider (``google/gemini-3.8-live``); OpenAI's do not."""
    return "/" in (model or "")


def outgoing_event(event, session_configured: bool):
    """The event to send to OpenRouter in place of ``event``, or None to send nothing."""
    if event.type in DROPPED_EVENTS:
        return None
    if event.type == "input_audio_buffer.append" and not session_configured:
        return None
    if event.type == "response.create":
        instructions = event.response.instructions if event.response else None
        return events.ResponseCreateEvent(
            response=events.ResponseProperties(instructions=instructions) if instructions else None
        )
    return event


class OpenRouterRealtimeLLMService(DograhOpenAIRealtimeLLMService):
    """Dograh's OpenAI Realtime service, speaking to OpenRouter. See the module docstring."""

    def __init__(self, **kwargs):
        super().__init__(base_url=OPENROUTER_REALTIME_URL, **kwargs)
        self._or_session_configured = False
        self._or_session_update_owed = False

    async def send_client_event(self, event):
        outgoing = outgoing_event(event, self._or_session_configured)
        if outgoing is None:
            if event.type != "input_audio_buffer.append":
                logger.debug(f"{self} OpenRouter: not sending {event.type}")
            return
        await super().send_client_event(outgoing)

    async def _handle_evt_session_created(self, evt):
        # A new connection takes a new configuration.
        self._or_session_configured = False
        await super()._handle_evt_session_created(evt)

    async def _send_session_update(self):
        if self._or_session_configured:
            logger.info(f"{self} OpenRouter: session already configured, update skipped")
            return
        if self._context is None:
            # Without the context the update would carry no prompt and no tools, and it is final.
            self._or_session_update_owed = True
            return
        self._or_session_update_owed = False
        self._or_session_configured = True
        await super()._send_session_update()

    async def _flush_owed_session_update(self):
        if self._or_session_update_owed and self._context is not None and self._websocket:
            await self._send_session_update()

    async def _handle_initial_greeting(self, context, greeting_text):
        await super()._handle_initial_greeting(context, greeting_text)
        await self._flush_owed_session_update()

    async def _open_after_prerecorded_greeting(self, transcript):
        await super()._open_after_prerecorded_greeting(transcript)
        await self._flush_owed_session_update()

    async def _handle_context(self, context, direction=FrameDirection.DOWNSTREAM):
        if not self._handled_initial_context:
            await super()._handle_context(context, direction)
            await self._flush_owed_session_update()
            return
        # After a tool result Gemini answers by itself; asking for a response would add a turn.
        self._context = context
        await self._process_completed_function_calls(send_new_results=True)
        self._results_awaiting_response = False

    async def _maybe_handle_evt_retrieve_conversation_item_error(self, evt):
        if evt.error.code in TOLERATED_ERRORS:
            logger.warning(f"{self} OpenRouter refused: {evt.error.code}: {evt.error.message}")
            return True
        return await super()._maybe_handle_evt_retrieve_conversation_item_error(evt)
