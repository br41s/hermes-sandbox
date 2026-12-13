"""Feed Dograh's user-aggregator configuration the frame orders seen on call 26 and print
which user turns reach the LLM. No network, no keys."""
import asyncio, sys
from loguru import logger
from pipecat.frames.frames import (BotStartedSpeakingFrame, BotStoppedSpeakingFrame,
    VADUserStartedSpeakingFrame, VADUserStoppedSpeakingFrame, TranscriptionFrame,
    InterimTranscriptionFrame, LLMContextFrame, EndFrame)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.task import PipelineTask, PipelineParams
from pipecat.processors.frame_processor import FrameProcessor, FrameDirection
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair, LLMUserAggregatorParams)
from pipecat.turns.user_start import MinWordsUserTurnStartStrategy
from pipecat.turns.user_stop import SpeechTimeoutUserTurnStopStrategy
from pipecat.turns.user_turn_strategies import UserTurnStrategies
from pipecat.utils.time import time_now_iso8601

T0 = None
FIX = False
def now():
    return asyncio.get_running_loop().time() - T0

class Capture(FrameProcessor):
    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMContextFrame):
            msgs = [m for m in frame.context.get_messages() if m.get("role") == "user"]
            print(f"   {now():5.2f}s -> LLM gets user: {msgs[-1]['content'] if msgs else None!r}")
        await self.push_frame(frame, direction)

def F(text):  return TranscriptionFrame(text, "u", time_now_iso8601(), finalized=True)
def I(text):  return InterimTranscriptionFrame(text, "u", time_now_iso8601())

BOT = [(0, BotStartedSpeakingFrame()), (2.0, BotStoppedSpeakingFrame())]
class Emitter(FrameProcessor):
    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)

SCEN = {
  "A interim then final, after VAD stop": BOT + [(3, VADUserStartedSpeakingFrame()), (0.6, VADUserStoppedSpeakingFrame(stop_secs=0.2)), (0.3, I("no")), (0.2, F("No tengo."))],
  "B final only, after VAD stop":         BOT + [(3, VADUserStartedSpeakingFrame()), (0.6, VADUserStoppedSpeakingFrame(stop_secs=0.2)), (0.5, F("No tengo."))],
  "C final 0.1s BEFORE VAD start":        BOT + [(3, I("de qué va eso")), (0.0, F("¿De qué va eso?")), (0.1, VADUserStartedSpeakingFrame()), (0.6, VADUserStoppedSpeakingFrame(stop_secs=0.2))],
  "D final arrives 4s after VAD stop":    BOT + [(3, VADUserStartedSpeakingFrame()), (0.6, VADUserStoppedSpeakingFrame(stop_secs=0.2)), (4.0, I("no")), (0.1, F("No tengo."))],
  "E control: one word, VAD first":       BOT + [(3, VADUserStartedSpeakingFrame()), (0.4, I("sí")), (0.05, F("Sí.")), (0.3, VADUserStoppedSpeakingFrame(stop_secs=0.2))],
}

async def run(name, seq):
    global T0
    print(f"== {name}")
    ctx = LLMContext()
    params = LLMUserAggregatorParams(
        user_turn_strategies=UserTurnStrategies(
            start=[MinWordsUserTurnStartStrategy(min_words=2)],
            stop=[SpeechTimeoutUserTurnStopStrategy()]),
        user_turn_stop_timeout=5.0, user_idle_timeout=0)
    user, _ = LLMContextAggregatorPair(ctx, user_params=params)
    em = Emitter()
    task = PipelineTask(Pipeline([em, user, Capture()]), params=PipelineParams(), enable_rtvi=False, idle_timeout_secs=None)
    async def feed():
        global T0
        await asyncio.sleep(0.5); T0 = asyncio.get_running_loop().time()
        for d, f in seq:
            await asyncio.sleep(d)
            if f == "BURST":
                fin = F("No tengo.")
                if FIX: fin.interruptible = False
                print(f"   {now():5.2f}s    burst: interim 'no' + final 'No tengo.' back to back (interruptible={fin.interruptible})")
                await em.push_frame(I("no")); await em.push_frame(fin)
                continue
            print(f"   {now():5.2f}s    {type(f).__name__} {getattr(f,'text','')}")
            await task.queue_frame(f)
        await asyncio.sleep(7); print(f"   {now():5.2f}s    (end)")
        await task.queue_frame(EndFrame())
    await asyncio.gather(PipelineRunner(handle_sigint=False).run(task), feed())

async def main():
    logger.remove()
    logger.add(lambda m: print("      dbg", m.strip()[:200]) if any(k in m for k in ("should_trigger", "turn started", "turn stopped", "reset", "timeout")) else None, level="DEBUG")
    global FIX
    seq = BOT + [(3, VADUserStartedSpeakingFrame()), (0.6, VADUserStoppedSpeakingFrame(stop_secs=0.2)), (0.3, "BURST")]
    for FIX in (False, True):
        await run(f"burst, fix={FIX}", seq)

asyncio.run(main())
