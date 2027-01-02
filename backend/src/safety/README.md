# `backend/src/safety/`

**Purpose.** Guard layer (blocks diagnosis/medicine/dosage in every LLM reply) and the red-flag engine (reads `escalation-rules.yaml`).

**`guard.py`: the in-call guard.** One `Guard` per call checks every sentence before it is spoken. It stops medical advice, and it stops false confirmations ("booking ho gayi" when no booking tool succeeded). How to use it is in `contracts.md` §2. **It isn't connected to live calls yet:** our own voice stack plugs it in (#82), and the Vapi route would use the same class.

What it can't do: it matches phrases, so advice worded in a new way can get through, including a medicine brand that isn't listed and isn't said with a pain word or "kha lijiye". Add every miss to `backend/tests/test_guard.py`. After one real booking, it can't tell that a second one in the same call is false.

**`post_call.py`: the patterns, and the check after the call.** It flags calls whose assistant lines contain medicine, dosage or diagnosis language, for review on `/desk`. Detection, not prevention: on Vapi this is still the only check (ADR-0035). For a business that sells products (orders template), `scan(..., catalogue, selling=True)`: only the "a medicine was named" checks (drug name, "500 mg") ignore the catalogue's own names and pack sizes, compared after folding case, punctuation and "500mg"/"500 mg". Advice checks run on the line as said, catalogue names included, plus selling checks: a product for a symptom ("bukhar mein le lijiye", "for the pain", "bachche ko de dijiye") and substitutes ("ki jagah", "same hi hai"). The remedy and symptom words inside a catalogue name ("Tata Namak", "Baby soap") count only when the line puts something to use ("kulla kijiye", "lagaiye", "dard"). Refusals ("substitute nahi bata sakti") are not flagged.

**Capabilities served.** C5, C6

**Contracts used.** `contracts.md` §1.7 (`escalate`), §2 (custom-LLM route)

**Must not.** Be optional or prompt-only for clinics; let any code path speak an unguarded LLM reply on a clinic call.
