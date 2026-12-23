# Spikes (Week 1)

Run these before heavy building. Each spike answers one question with evidence. Fill in **Result** and **Decision** when done, and link any recordings or data. The data itself (consented call audio) stays outside the repo.

## S1 — Call forwarding into the voice stack

- **Question:** Can a call forwarded from an Indian SIM or landline reach the chosen voice stack reliably? Does an Indian telephony provider (e.g. Exotel) have to sit in between?
- **Plan:**
  1. Set conditional forwarding (busy, no answer, unreachable) from a test SIM to a candidate number.
  2. Call it from several networks, at busy and at no-answer.
  3. Test transfer out to a separate mobile.
  4. Check caller-ID passthrough.
- **Regulatory:** VERIFY whether a foreign virtual number may receive forwarded Indian calls, and what an Indian provider requires (KYC, DLT for inbound vs outbound).
- **Feeds:** D2 / ADR-0030, D1.
- **Owner:** TBD · **Result:** _pending_ · **Decision:** _pending_

### S1 provider research (V9, #88)

Desk research only, done 23 Dec 2026. Nothing was bought and no call was placed. Every figure is `VERIFY`: the vendors' own pages disagree with each other in places, and no number should be budgeted until the vendor confirms it in writing. This feeds D2; it does not decide it.

| | **Exotel** | **Plivo** | **Edesy** |
|---|---|---|---|
| **KYC documents** | Business registration: PAN, GST or an equivalent. DLT as well for SMS in India (`VERIFY`) | Voice: Certificate of Incorporation and GST certificate. A business without GST may self-declare as unregistered (`VERIFY`) | Individual: PAN and Aadhaar (masked Aadhaar accepted). Company: business documents |
| **Fit for us (no registered business)** | Unclear. Whether "equivalent" includes an individual's PAN has to be asked | Poor. Only a business registered in India can rent an Indian number | Best on paper: an individual can pass KYC. No independent reviews found |
| **KYC time** | 1–3 working days | Not found | About 24 hours |
| **Number rent** | Not published; sales quote | ₹200 or ₹250 a month (two pages disagree) | ₹499 or ₹449 a month (two pages disagree), no setup fee, plus 18% GST |
| **Per-minute cost** | Not published. A third-party page says about ₹0.50–1.50 | Outbound ₹0.40 a minute, from a developer page only | Agent ₹4 or ₹6 a minute (two pages disagree), telephony billed at cost on top |
| **Call forwarding** | Yes, forwards to multiple numbers | Not found | A forwarded number is accepted (`VERIFY`) |
| **Fit with our stack** | Pipecat supports Exotel's audio stream (`VERIFY`) | Not found | Edesy sells its own voice agent. Whether our Pipecat agent can answer on its number is unknown |
| **Other constraints** | No number purchase before KYC approval; trial credits allow testing | Caller ID must be a Plivo India number; payment in INR by Indian credit card | Number purchase fails until KYC is approved |

**Open questions to put to the vendors:**
1. Exotel: does the "equivalent" document include an individual's PAN, or is a registered business required?
2. Edesy: can our own agent (Pipecat, ADR-0040) answer on an Edesy number, or only Edesy's agent? Can a call forwarded from a clinic number reach it?
3. All three: written price for one number and for inbound minutes.

**Sources:** [Exotel KYC](https://developer.exotel.com/docs/getting-started/kyc-verification) · [Exotel account FAQ](https://developer.exotel.com/docs/faqs/account-setup) · [Exotel overview](https://developer.exotel.com/docs/getting-started/overview) · [Exotel numbers](https://exotel.com/virtual-phone-number) · [Plivo India calling](https://docs.plivo.com/docs/faq/voice-api-and-SIP-trunking/india-calling) · [Plivo India requirements](https://old-support.plivo.com/hc/en-us/articles/45875255505305-Requirements-for-Sending-SMS-and-Calls-to-India) · [Plivo India pricing](https://www.plivo.com/voice/pricing/in/) · [Edesy pricing](https://edesy.in/pricing) · [Edesy KYC](https://edesy.in/docs/voice-api/account/kyc) · [Edesy: Indian number for an agent](https://edesy.in/blog/indian-number-for-ai-agent-company-abroad-2026)

## S2 — Hinglish speech-to-text

- **Question:** Which of 2–3 STT options handles Hinglish clinic-style calls, Indian names and dates best?
- **Plan:**
  1. Collect a small set of real recorded Hinglish clinic-style calls **with consent**.
  2. Transcribe each with every candidate.
  3. Compare word error rate on names, dates and times ("kal shaam 5 baje"), plus latency.
- **Feeds:** D1, C2.
- **Owner:** TBD · **Result:** _pending_ · **Decision:** _pending_

## S3 — Latency and voice acceptance

- **Question:** What is the real end-to-end latency on the chosen stack, including our custom-LLM guard hop? Do older listeners accept the voice?
- **Plan:**
  1. Measure the time from end of caller speech to the first audio of the reply, over 20+ turns; report p50 and p95.
  2. Have a few older people listen to sample calls and say whether they'd stay on the line.
- **Target:** under ~1 s (C2). ADR-0015 assumed 1.2–2 s for self-hosted.
- **Feeds:** D1, ADR-0015, ADR-0040.
- **Owner:** TBD · **Result:** partial, 22 Dec 2026: Pipecat + Sarvam prototype, 12 calls by fake patients, median 1.57 s and p90 2.32 s (`voice-stack.md` §2). Not done: real callers, older listeners, a phone line. · **Decision:** _pending_
