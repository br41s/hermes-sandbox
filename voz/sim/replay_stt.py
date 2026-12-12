"""Download run 26's user track and replay it through the live STT class, printing interim
and final transcripts with their offsets, plus a speech-energy timeline. Never prints a key."""
import asyncio, sys, time, wave, array, math
from loguru import logger
from api.services.storage import storage_fs
from api.services.configuration.model_connections import resolve_model_configuration
from api.services.pipecat.audio_config import create_audio_config
from api.services.pipecat.service_factory import create_stt_service

async def main(run):
    path = f"/rec/user{run}.wav"
    await storage_fs.adownload_file(f"recordings/{run}/user.wav", path)
    w = wave.open(path); sr = w.getframerate(); pcm = w.readframes(w.getnframes())
    print("user track", sr, "Hz", round(len(pcm) / 2 / sr, 1), "s")
    step = sr  # 0.5 s of 16-bit = sr bytes
    def rms(b):
        a = array.array("h", b); return math.sqrt(sum(x*x for x in a) / max(1, len(a)))
    line = "".join("#" if rms(pcm[i:i+step]) > 300 else "." for i in range(0, len(pcm), step))
    for k in range(0, len(line), 60):
        print(f"  {k/2:6.1f}s {line[k:k+60]}")
    logger.remove()
    logger.add(lambda m: print("  LOG", m.strip()) if "Azure STT" in m else None)
    uc = (await resolve_model_configuration(1)).effective
    stt = create_stt_service(uc, create_audio_config("smallwebrtc"))
    loop = asyncio.get_running_loop(); t0 = time.monotonic()
    async def push_frame(frame, *a, **k):
        n = type(frame).__name__
        if n in ("TranscriptionFrame", "InterimTranscriptionFrame"):
            print(f"  {time.monotonic()-t0:6.1f}s {'F' if n[0]=='T' else 'i'} {frame.text}")
    async def noop(*a, **k): return None
    stt.push_frame = push_frame; stt._handle_transcription = noop
    stt.emit_stt_usage_metrics = noop; stt.get_event_loop = lambda: loop
    stt._sample_rate = sr
    await stt._connect()
    chunk = sr * 2 // 50
    for i in range(0, len(pcm), chunk):
        async for _ in stt.run_stt(pcm[i:i+chunk]): pass
        await asyncio.sleep(0.02)
    for _ in range(100):
        async for _ in stt.run_stt(b"\x00" * chunk): pass
        await asyncio.sleep(0.02)
    await stt._disconnect()

asyncio.run(main(sys.argv[1]))
