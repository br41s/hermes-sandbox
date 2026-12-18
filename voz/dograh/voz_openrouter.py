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
- Some server events carry nulls pipecat's models refuse (``speech_started``); they are filled in,
  and any message pipecat still cannot read is skipped instead of ending the receive loop.
- OpenRouter refuses an input transcription setting, but sends the caller's transcript anyway.
- OpenRouter takes 2-4 s to accept the socket. It is opened as soon as the service exists, and
  the call start rings (``event_handlers.py``, patched) until it is open, instead of silence.
"""

import asyncio
import json
import re

from loguru import logger
from websockets.asyncio.client import connect as websocket_connect

from api.services.pipecat.realtime.openai_realtime import DograhOpenAIRealtimeLLMService
from pipecat.processors.frame_processor import FrameDirection
from pipecat.services.openai.realtime import events

OPENROUTER_REALTIME_URL = "wss://openrouter.ai/api/alpha/realtime"

# Client events OpenRouter's Gemini Live refuses; sending one would end the call.
DROPPED_EVENTS = frozenset({"response.cancel", "conversation.item.truncate", "output_audio_buffer.clear"})
# Error codes for what this class already avoids or skips; never fatal here. Not
# ``unsupported_option``: a refused session.update would leave Ali without its prompt and tools.
TOLERATED_ERRORS = frozenset({"unsupported_event", "session_already_configured"})


SKIPPED_MESSAGE = '{"type": "openrouter.skipped"}'
UNREADABLE_ERROR_MESSAGE = json.dumps({"type": "error", "event_id": "", "error": {
    "type": "server_error", "code": "unreadable_error", "message": "OpenRouter sent an error pipecat cannot read"}})
# OpenRouter sends these with null fields that pipecat's models require (17/12/2026, call 57).
_NULL_DEFAULTS = {
    "input_audio_buffer.speech_started": {"audio_start_ms": 0, "item_id": ""},
    "input_audio_buffer.speech_stopped": {"audio_end_ms": 0, "item_id": ""},
    # The caller's transcript does arrive (run 58), with a null item_id.
    "conversation.item.input_audio_transcription.delta": {"item_id": "", "content_index": 0},
    "conversation.item.input_audio_transcription.completed": {"item_id": "", "content_index": 0},
}


def normalize_server_message(message):
    """``message`` with OpenRouter's nulls filled in, or SKIPPED_MESSAGE if pipecat still can't read it.

    A message pipecat cannot parse ends its receive loop, and the call goes deaf.
    """
    kind = "?"
    try:
        data = json.loads(message)
        kind = data.get("type") if isinstance(data.get("type"), str) else "?"
        for field, default in _NULL_DEFAULTS.get(kind, {}).items():
            if data.get(field) is None:
                data[field] = default
        normalized = json.dumps(data)
        events.parse_server_event(normalized)
        return normalized
    # pipecat's parse_server_event re-raises every failure as a bare Exception; the traceback
    # would carry the message, i.e. what the caller said, so only its type is logged.
    except Exception as e:  # health: allow BLE001 -- parse_server_event raises bare Exception
        if kind == "error":
            # Still an error, in a shape pipecat reads: the call ends through its error path.
            return UNREADABLE_ERROR_MESSAGE
        # Type and exception class only: the message can carry what the caller said.
        safe_kind = re.sub(r"[^A-Za-z0-9._-]", "", kind)[:64] or "?"
        logger.warning(f"OpenRouter: skipping a {safe_kind} message pipecat cannot read ({type(e).__name__})")
        return SKIPPED_MESSAGE


class _OpenRouterSocket:
    """The websocket, with every incoming message passed through normalize_server_message."""

    def __init__(self, websocket):
        self._socket = websocket

    def __getattr__(self, name):
        return getattr(self._socket, name)

    async def __aiter__(self):
        async for message in self._socket:
            yield normalize_server_message(message)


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
        self._or_socket_open = asyncio.Event()
        self._or_early_socket = None
        try:
            # OpenRouter takes 2-4 s to accept the socket (17/12/2026): start now, not at StartFrame.
            self._or_early_socket = asyncio.get_running_loop().create_task(
                websocket_connect(uri=self.base_url, additional_headers={"Authorization": f"Bearer {self.api_key}"})
            )
        except RuntimeError:
            pass  # no running loop (tests): pipecat connects at StartFrame as usual

    @property
    def socket_open(self) -> bool:
        return self._or_socket_open.is_set()

    async def wait_until_socket_open(self, timeout: float) -> bool:
        """True once the socket is open; False if ``timeout`` seconds pass first."""
        try:
            await asyncio.wait_for(self._or_socket_open.wait(), timeout)
            return True
        except TimeoutError:
            return False

    async def _connect(self):
        early, self._or_early_socket = self._or_early_socket, None
        if early is not None and not self._websocket:
            try:
                self._websocket = await early
                self._receive_task = self.create_task(self._receive_task_handler())
            except Exception as e:  # health: allow BLE001 -- falls back to pipecat's connect, which reports errors
                logger.warning(f"{self} OpenRouter: early socket failed ({type(e).__name__}), connecting now")
                self._websocket = None
        if not self._websocket:
            await super()._connect()
        if self._websocket:
            self._or_socket_open.set()

    async def _disconnect(self):
        self._or_socket_open.clear()
        await super()._disconnect()

    async def cleanup(self):
        # A call that ends before StartFrame never claims the early socket: close it.
        early, self._or_early_socket = self._or_early_socket, None
        if early is not None:
            if not early.done():
                early.cancel()
            done = await asyncio.gather(early, return_exceptions=True)
            if done and not isinstance(done[0], BaseException):
                await done[0].close()
        await super().cleanup()

    async def send_client_event(self, event):
        outgoing = outgoing_event(event, self._or_session_configured)
        if outgoing is None:
            if event.type != "input_audio_buffer.append":
                logger.debug(f"{self} OpenRouter: not sending {event.type}")
            return
        await super().send_client_event(outgoing)

    async def _receive_task_handler(self):
        if self._websocket is not None and not isinstance(self._websocket, _OpenRouterSocket):
            self._websocket = _OpenRouterSocket(self._websocket)
        await super()._receive_task_handler()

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
