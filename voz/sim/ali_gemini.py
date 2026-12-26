"""Ali sobre Gemini Live, como en producción, para el simulador de llamadas.

Réplica de lo que Dograh ejecuta en su workflow de Gemini: mismo modelo realtime, misma voz y el
mismo saludo estático. Importa api.* y google.genai, que solo existen dentro de la imagen de
Dograh, así que simulate.py lo carga solo con --ali gemini.
"""

import asyncio
from contextlib import AsyncExitStack

from api.db import db_client
from api.services.configuration.model_connections import resolve_model_configuration
from api.services.configuration.run_model_configuration import get_workflow_model_override
from api.services.pipecat.realtime.static_greeting import format_static_greeting_prompt
from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from pipecat.services.google.gemini_live.llm import (
    gemini_api_http_options,
    update_google_client_http_options,
)

from websockets.exceptions import WebSocketException

from simulate import DEFAULT_TOOL_LIST, error_text, tool_result

TURN_TIMEOUT = 60.0
# What a Live session raises when the API refuses or the socket drops; simulate.run_one records a
# RuntimeError as a broken run and goes on with the next one.
GEMINI_ERRORS = (genai_errors.APIError, WebSocketException)


async def load_realtime(workflow_id):
    """Realtime configuration of the workflow: api_key, model, voice and language."""
    workflow = await db_client.get_workflow(workflow_id, organization_id=1)
    configuration = await resolve_model_configuration(
        1,
        workflow_override=get_workflow_model_override(workflow.workflow_configurations or {}),
    )
    realtime = configuration.effective.realtime
    if realtime is None:
        raise SystemExit(f"workflow {workflow_id} is not on Gemini realtime")
    return realtime


def _tool(tools=DEFAULT_TOOL_LIST):
    """The same functions Ali has in production, built from simulate's schemas."""
    return types.Tool(
        function_declarations=[
            types.FunctionDeclaration(
                name=tool["function"]["name"],
                description=tool["function"]["description"],
                parameters=tool["function"]["parameters"],
            )
            for tool in tools
        ]
    )


def _config(realtime, ali_prompt, tools=DEFAULT_TOOL_LIST):
    return types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        system_instruction=ali_prompt,
        tools=[_tool(tools)],
        output_audio_transcription=types.AudioTranscriptionConfig(),
        speech_config=types.SpeechConfig(
            voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=realtime.voice)
            )
        ),
    )


async def _read_turn(session):
    """Transcript and tool calls of one model turn; audio bytes are ignored."""
    parts = []
    calls = []
    async for message in session.receive():
        content = message.server_content
        if content and content.output_transcription and content.output_transcription.text:
            parts.append(content.output_transcription.text)
        if message.tool_call:
            for call in message.tool_call.function_calls or []:
                calls.append((call.id, call.name, dict(call.args or {})))
            break
        if content and content.turn_complete:
            break
    return "".join(parts).strip(), calls


async def _within(coroutine):
    """Bound one model turn: a stuck socket must not stall the whole run."""
    try:
        return await asyncio.wait_for(coroutine, TURN_TIMEOUT)
    except TimeoutError:
        raise RuntimeError("gemini turn timeout") from None
    except GEMINI_ERRORS as exc:
        # The reason tells a spent quota from a dropped socket; run.sh redacts what it prints.
        raise RuntimeError(f"gemini: {error_text(exc)}") from exc


class GeminiAli:
    """Ali on Gemini Live inside one simulated call. Use it as an async context manager."""

    def __init__(self, realtime, ali_prompt, scenario, tools=DEFAULT_TOOL_LIST):
        self.realtime = realtime
        self.ali_prompt = ali_prompt
        self.scenario = scenario
        self.tools = tools
        self.session = None
        self._client = None
        self._stack = None

    async def __aenter__(self):
        self._client = genai.Client(
            api_key=self.realtime.api_key,
            http_options=gemini_api_http_options(update_google_client_http_options(None)),
        )
        self._stack = AsyncExitStack()
        connect = self._client.aio.live.connect(
            model=f"models/{self.realtime.model}",
            config=_config(self.realtime, self.ali_prompt, self.tools),
        )
        try:
            self.session = await _within(self._stack.enter_async_context(connect))
        except BaseException:
            # __aexit__ never runs when __aenter__ fails: close a half-open session here.
            await self._stack.aclose()
            raise
        return self

    async def __aexit__(self, *exc_info):
        if self._stack is None:
            return False
        return await self._stack.__aexit__(*exc_info)

    async def greet(self, greeting):
        """First turn: the static greeting prompt Dograh sends, then whatever Ali says."""
        transcript, _ = await _within(
            self._send_and_read(format_static_greeting_prompt(greeting))
        )
        return transcript

    async def reply(self, user_text):
        """One Ali reply as (raw, text, tool calls, hung up), like simulate.ali_reply."""
        return await _within(self._reply(user_text))

    async def _send_and_read(self, text):
        await self.session.send_client_content(
            turns=types.Content(role="user", parts=[types.Part(text=text)]),
            turn_complete=True,
        )
        return await _read_turn(self.session)

    async def _answer(self, calls):
        responses = []
        for call_id, name, arguments in calls:
            if name == "despedida":
                response = {"ok": True}
            else:
                response = tool_result(name, arguments, self.scenario)
            responses.append(types.FunctionResponse(id=call_id, name=name, response=response))
        await self.session.send_tool_response(function_responses=responses)

    async def _read_after_tool(self):
        # The first turn after a tool response can complete empty (seen on the server): read past it.
        transcript, calls = await _read_turn(self.session)
        extra = 0
        while not transcript and not calls and extra < 2:
            extra += 1
            transcript, calls = await _read_turn(self.session)
        return transcript, calls

    async def _reply(self, user_text):
        raw, calls = await self._send_and_read(user_text)
        tool_calls = []
        ended = False
        rounds = 0
        while calls and rounds < 4:
            rounds += 1
            for _, name, arguments in calls:
                # `at`: how much of `raw` was said before the call, so the judge sees the order.
                tool_calls.append({"name": name, "arguments": arguments, "at": len(raw)})
            if any(name == "despedida" for _, name, _ in calls):
                ended = True
                break
            await self._answer(calls)
            said, calls = await self._read_after_tool()
            if said:
                raw = f"{raw} {said}".strip()
        # Production Gemini never cuts after the first question: raw is what the judge sees.
        return raw, raw, tool_calls, ended
