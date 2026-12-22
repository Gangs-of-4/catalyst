"""Fake patients phone the agent with real speech, and every number is measured here: reply delay as
the caller hears it, cost, what was misheard, and whether the booking came out right.
Usage: bench.py [case ...]   (default: all, four at a time)"""

import array
import asyncio
import json
import math
import os
import re
import subprocess
import sys
import time
import wave
from concurrent.futures import ThreadPoolExecutor

RATE_IN, RATE_OUT, QUIET = 16000, 24000, 350
NUMBER_WORDS = "शून्य|एक|दो|तीन|चार|पाँच|पांच|छह|छः|सात|आठ|नौ"
PATIENT_VOICES = ["rahul_hi_conversational", "kavya_hi_conversational", "sumit_hi_conversational"]


def rms(pcm: bytes) -> float:
    a = array.array("h", pcm[: len(pcm) // 2 * 2])
    return math.sqrt(sum(x * x for x in a) / len(a)) if a else 0.0


def trim(pcm: bytes, rate: int) -> bytes:
    """Cut silence off both ends, so 'the patient stopped talking' is an exact moment."""
    n = rate // 50 * 2
    parts = [pcm[i : i + n] for i in range(0, len(pcm), n)]
    loud = [i for i, p in enumerate(parts) if rms(p) > QUIET]
    return b"".join(parts[loud[0] : loud[-1] + 1]) if loud else pcm


async def one_call(key: str) -> dict:
    import base64
    import io

    import httpx
    from brain import chat
    from loguru import logger
    from pipecat.frames.frames import InputAudioRawFrame, OutputAudioRawFrame
    from pipecat.transports.base_input import BaseInputTransport
    from pipecat.transports.base_output import BaseOutputTransport
    from pipecat.transports.base_transport import TransportParams
    from pipecat.workers.runner import WorkerRunner
    from scenarios import CASES, PATIENT, goal, judge
    from shop import OUT, SARVAM_API_KEY, Shop
    from src.providers.voice_orchestrator.pipecat.pipeline import build

    logger.remove()
    logger.add(OUT / f"{key}.log", level="DEBUG", mode="w")
    case = next(c for c in CASES if c.key == key)
    clinic = Shop(f"voice-{key}", case.template)
    if case.before:
        case.before(clinic)
    voice = PATIENT_VOICES[[c.key for c in CASES].index(key) % len(PATIENT_VOICES)]
    spoken_at: list[tuple[float, float]] = []  # (start, end) of each voiced piece of agent audio
    record = bytearray()

    line_open = asyncio.Event()

    class Ear(BaseInputTransport):
        async def start(self, frame):
            await super().start(frame)
            await self.set_transport_ready(frame)
            line_open.set()

    class Mouth(BaseOutputTransport):
        clock = 0.0

        async def start(self, frame):
            await super().start(frame)
            await self.set_transport_ready(frame)

        async def write_frame(self, frame) -> bool:
            if not isinstance(frame, OutputAudioRawFrame):
                return True
            now = time.monotonic()
            Mouth.clock = max(Mouth.clock, now)
            length = len(frame.audio) / 2 / frame.sample_rate
            if rms(frame.audio) > QUIET:
                spoken_at.append((Mouth.clock, Mouth.clock + length))
            record.extend(frame.audio)
            Mouth.clock += length
            await asyncio.sleep(max(0, Mouth.clock - time.monotonic()))
            return True

    ear = Ear(TransportParams(audio_in_enabled=True, audio_in_sample_rate=RATE_IN))
    mouth = Mouth(TransportParams(audio_out_enabled=True, audio_out_sample_rate=RATE_OUT))
    call = build(clinic, ear, mouth, SARVAM_API_KEY)
    worker, stats, context = call.worker, call.usage, call.context
    runner = WorkerRunner(handle_sigint=False)
    await runner.add_workers(worker)
    running = asyncio.create_task(runner.run())

    say: asyncio.Queue[bytes] = asyncio.Queue()
    said_done: asyncio.Queue[float] = asyncio.Queue()

    async def microphone():
        """20 ms of audio every 20 ms, silence included, like a real phone line."""
        await line_open.wait()
        n, pcm, nxt = RATE_IN // 50 * 2, b"", time.monotonic()
        while True:
            if not pcm and not say.empty():
                pcm = say.get_nowait()
            chunk, rest = pcm[:n], pcm[n:]
            await ear.push_audio_frame(
                InputAudioRawFrame(audio=chunk.ljust(n, b"\0"), sample_rate=RATE_IN, num_channels=1)
            )
            if pcm and not rest:
                said_done.put_nowait(time.monotonic())
            pcm = rest
            nxt += 0.02
            await asyncio.sleep(max(0, nxt - time.monotonic()))

    async def agent_done(since: float, limit: float = 40) -> bool:
        """Wait until the agent has answered and then been quiet, with nothing still running."""
        while time.monotonic() - since < limit:
            if running.done():
                return True
            if stats.errors:
                raise RuntimeError(stats.errors[0])
            last = spoken_at[-1][1] if spoken_at else 0
            busy = stats.thinking or stats.tools_running
            if last > since and time.monotonic() - last > 2.0 and not busy:
                return True
            await asyncio.sleep(0.05)
        return False

    http = httpx.AsyncClient(timeout=30, headers={"api-subscription-key": SARVAM_API_KEY})

    async def voice_of(text: str) -> bytes:
        """The patient's line as sound; a slow patient pauses inside the mobile number."""
        run = re.search(rf"(?:(?:{NUMBER_WORDS})[\s,।]*){{8,}}", text)
        if not (case.pause and run):
            return await clip(text)
        size, gap = case.pause
        words = re.findall(NUMBER_WORDS, run[0])
        parts = (
            [text[: run.start()]]
            + [" ".join(words[i : i + size]) for i in range(0, len(words), size)]
            + [text[run.end() :]]
        )
        clips = await asyncio.gather(*[clip(p) for p in parts if re.search(r"\w", p)])
        return (b"\0\0" * int(RATE_IN * gap)).join(clips)

    async def clip(text: str) -> bytes:
        r = await http.post(
            "https://api.sarvam.ai/text-to-speech",
            json={
                "text": text,
                "target_language_code": "hi-IN",
                "model": "bulbul:v4-flash",
                "speaker": voice,
                "speech_sample_rate": RATE_IN,
            },
        )
        r.raise_for_status()
        with wave.open(io.BytesIO(base64.b64decode(r.json()["audios"][0]))) as w:
            return trim(w.readframes(w.getnframes()), w.getframerate())

    began = time.monotonic()
    mic = asyncio.create_task(microphone())
    await call.greet()
    problems, delays, gaps, lines = [], [], [], ["A: " + clinic.greeting]
    if not await agent_done(began):
        problems.append("the greeting never played")
    patient = [
        {"role": "system", "content": PATIENT.format(goal=goal(case))},
        {"role": "user", "content": clinic.greeting},
    ]
    seen_tools = 0
    for _ in range(14):
        if running.done():
            break
        m, _u = await asyncio.to_thread(chat, patient, "sarvam-105b", "none", None, 0.5)
        line = (m.get("content") or "").strip()
        bye, line = "[END]" in line, line.replace("[END]", "").strip() or "ठीक है, धन्यवाद"
        ctx_before = len(context.messages)
        speech = await voice_of(line)
        began_line = time.monotonic()
        say.put_nowait(speech)
        stopped = await asyncio.wait_for(said_done.get(), 60)  # a dead microphone fails loudly
        ok = await agent_done(stopped)
        voiced = [s for s in spoken_at if s[0] > stopped]
        over = [s for s in spoken_at if began_line + 0.6 < s[0] < stopped]
        if over:
            problems.append(f"talked over the caller: {line[:40]}")
        if voiced:
            delays.append(voiced[0][0] - stopped)
            gaps.append(max([b[0] - a[1] for a, b in zip(voiced, voiced[1:])], default=0))
        elif not bye and not running.done():
            problems.append("the agent never answered: " + line[:40])
        reply = " ".join(
            x["content"]
            for x in context.messages[ctx_before:]
            if isinstance(x, dict)
            and x.get("role") == "assistant"
            and isinstance(x.get("content"), str)
        )
        heard = " ".join(
            x["content"]
            for x in context.messages[ctx_before:]
            if isinstance(x, dict) and x.get("role") == "user" and isinstance(x.get("content"), str)
        )
        lines += [f"P: {line}", f"   (heard: {heard})"]
        lines += [
            f"   [{n} {json.dumps(a, ensure_ascii=False)} -> {r[:90]}]"
            for n, a, r in clinic.log[seen_tools:]
        ]
        lines.append(f"A: {reply}   <{delays[-1] if voiced else -1:.2f}s>")
        seen_tools = len(clinic.log)
        # The fake patient can't compare "9 8 7" with "नौ आठ सात", so do it for them.
        phone, back = re.search(r"\d{10}", case.goal), re.sub(
            r"\D", "", re.sub(r"\d{1,2}(:\d\d)?\s*बजे", "", reply)
        )
        note = (
            " (Your mobile number was read back correctly.)" if phone and phone[0] in back else ""
        )
        patient += [
            {"role": "assistant", "content": line},
            {"role": "user", "content": (reply or "(silence)") + note},
        ]
        if bye or not ok:
            break
    minutes = (time.monotonic() - began) / 60
    mic.cancel()
    if not running.done():
        await worker.cancel()
        await asyncio.wait([running], timeout=5)
    with wave.open(str(OUT / f"{key}.wav"), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(RATE_OUT)
        w.writeframes(bytes(record))
    said = [
        x["content"]
        for x in context.messages
        if isinstance(x, dict)
        and x.get("role") == "assistant"
        and isinstance(x.get("content"), str)
    ]
    return {
        "key": key,
        "problems": problems + judge(case, clinic, said),
        "delays": delays,
        "gaps": gaps,
        "minutes": minutes,
        "cost": stats.cost(minutes),
        "ttfb": stats.first_byte,
        "tool_s": stats.tool_seconds,
        "guard": [f"{b.blocked}:{b.detail}" for b in clinic.guard.blocks],
        "lines": lines,
    }


def pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(len(xs) * p))] if xs else float("nan")


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--one":

        async def main():
            try:
                r = await one_call(sys.argv[2])
            except Exception as e:
                r = {"key": sys.argv[2], "problems": [f"stopped: {type(e).__name__} {e}"]}
            print("RESULT " + json.dumps(r, ensure_ascii=False), flush=True)
            os._exit(0)  # Pipecat's own tasks can outlive a failed call and keep the process open

        asyncio.run(main())
    from scenarios import CASES
    from shop import OUT

    # One word of speech first, so an empty account stops here instead of failing every call.
    import httpx
    from shop import SARVAM_API_KEY

    r = httpx.post(
        "https://api.sarvam.ai/text-to-speech",
        timeout=30,
        headers={"api-subscription-key": SARVAM_API_KEY},
        json={
            "text": "जी",
            "target_language_code": "hi-IN",
            "model": "bulbul:v4-flash",
            "speaker": PATIENT_VOICES[0],
        },
    )
    if r.status_code != 200:
        sys.exit(f"Sarvam refused ({r.status_code}): {r.text[:200]}")
    keys = sys.argv[1:] or [c.key for c in CASES]

    def go(key):
        try:
            r = subprocess.run(
                [sys.executable, "-X", "utf8", __file__, "--one", key],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=400,
            )
            return json.loads(next(x for x in r.stdout.splitlines() if x.startswith("RESULT "))[7:])
        except StopIteration:
            return {"key": key, "problems": ["CRASH " + r.stderr[-900:]]}
        except subprocess.TimeoutExpired:
            return {"key": key, "problems": ["took too long"]}

    # Is a slow call our line or Sarvam? Time a bare connection to each, twice a second.
    import socket
    import threading

    pings, stop = {"1.1.1.1": [], "api.sarvam.ai": []}, threading.Event()

    def probe():
        while not stop.wait(0.5):
            for host, seen in pings.items():
                t = time.monotonic()
                try:
                    socket.create_connection((host, 443), timeout=5).close()
                except OSError:
                    pass
                seen.append(time.monotonic() - t)

    threading.Thread(target=probe, daemon=True).start()
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(go, keys))
    stop.set()
    (OUT / f"results-{os.environ.get('SILENCE_MS', '300')}.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    done = [r for r in results if "minutes" in r]
    for r in results:
        if "minutes" not in r:
            print("FAIL", r["key"], r["problems"])
            continue
        print(
            f"{'FAIL' if r['problems'] else 'PASS'} {r['key']:17} reply {pct(r['delays'], .5):.2f}s worst {max(r['delays'], default=0):.2f}s | silence mid-reply {max(r['gaps'], default=0):.1f}s | {r['minutes']:.1f} min | Rs {r['cost']['total']:.2f} | {r['problems'] or ''}"
        )
    for host, seen in pings.items():
        print(
            f"network to {host}: median {pct(seen, .5) * 1000:.0f} ms, p99 {pct(seen, .99) * 1000:.0f} ms, worst {max(seen, default=0) * 1000:.0f} ms"
        )
    if done:
        d, mins = [x for r in done for x in r["delays"]], sum(r["minutes"] for r in done)
        print(
            f"\n{sum(not r['problems'] for r in results)}/{len(results)} passed | reply median {pct(d, .5):.2f}s, p90 {pct(d, .9):.2f}s, worst {max(d):.2f}s over {len(d)} turns"
        )
        print(
            f"cost Rs {sum(r['cost']['total'] for r in done) / mins:.2f}/min "
            + str(
                {k: round(sum(r["cost"][k] for r in done) / mins, 2) for k in ("stt", "tts", "llm")}
            )
        )
        print(f"Rs spent this run: agent {sum(r['cost']['total'] for r in done):.1f}")
        for k in ("llm", "tts"):
            v = [x for r in done for x in r["ttfb"][k]]
            print(f"{k} first byte median {pct(v, .5):.2f}s p90 {pct(v, .9):.2f}s")
