"""Talk to the agent yourself: run `talk.py`, open http://localhost:7860 and press Connect.
Each call gets a fresh demo clinic; when it ends, the terminal prints what it cost and booked."""

import time

# First: importing the runner loads the real .env into the process, and `shop` then removes the
# live database, Vapi and Twilio settings again.
from pipecat.runner.run import main  # isort: skip
from agent import build, greet  # isort: skip
from pipecat.runner.types import SmallWebRTCRunnerArguments
from pipecat.transports.base_transport import TransportParams
from pipecat.transports.smallwebrtc.transport import SmallWebRTCTransport
from pipecat.workers.runner import WorkerRunner
from shop import Clinic


async def bot(args: SmallWebRTCRunnerArguments):
    clinic = Clinic(f"talk-{int(time.time())}")
    transport = SmallWebRTCTransport(
        webrtc_connection=args.webrtc_connection,
        params=TransportParams(
            audio_in_enabled=True,
            audio_in_sample_rate=16000,
            audio_out_enabled=True,
            audio_out_sample_rate=24000,
        ),
    )
    worker, stats, _ = build(transport.input(), transport.output(), clinic)
    began = time.time()

    @transport.event_handler("on_client_connected")
    async def connected(_t, _c):
        await greet(worker, clinic)

    @transport.event_handler("on_client_disconnected")
    async def disconnected(_t, _c):
        await worker.cancel()

    runner = WorkerRunner(handle_sigint=False)
    await runner.add_workers(worker)
    await runner.run()
    minutes = (time.time() - began) / 60
    cost = stats.cost(minutes)["total"]
    print(f"\n=== {minutes:.1f} min, Rs {cost:.2f} (Rs {cost / max(minutes, 0.1):.2f}/min) ===")
    for b in clinic.rows("bookings"):
        print("booking:", b["date"], b["time"], b["status"])
    print("inbox items:", len(clinic.rows("inbox")), "| tools:", [n for n, _, _ in clinic.log])


if __name__ == "__main__":
    main()
