"""The in-call safety guard: every sentence is checked before it is spoken (contracts.md §2, C5).

Two things never reach the caller:
  1. medical advice (diagnosis, medicine, dose, reassurance), found by `post_call.scan`;
  2. a false confirmation: "booking ho gayi" when no booking tool succeeded in this call.

One `Guard` per call. Feed it each tool result and the model's text as it streams; it gives back only
what may be spoken. No vendor import: every voice stack uses this same class.
"""

import re
import unicodedata
from dataclasses import dataclass, field

from . import post_call

MEDICAL, FALSE_CLAIM = "medical", "false_claim"

SAFE_REPLY = {
    "female": "मैं medical सलाह नहीं दे सकती, यह doctor ही बता पाएँगे।",
    "male": "मैं medical सलाह नहीं दे सकता, यह doctor ही बता पाएँगे।",
}
SAFE_REPLY_SELLING = {
    "female": "मैं दवाई के बारे में सलाह नहीं दे सकती, यह doctor या pharmacist ही बता पाएँगे।",
    "male": "मैं दवाई के बारे में सलाह नहीं दे सकता, यह doctor या pharmacist ही बता पाएँगे।",
}
HOLDING = {
    "female": "एक second, मैं check कर रही हूँ।",
    "male": "एक second, मैं check कर रहा हूँ।",
}
# Spoken only after a callback was really logged.
NOT_DONE = "माफ़ कीजिए, यह काम अभी system में पूरा नहीं हुआ है। हमारी team आपको call back करेगी।"

# A result that starts with these words means the tool really did it (agents/tools.py), and what
# that lets the agent say. `booked_seen` lets it read back a booking that was already there.
_PROOF: dict[str, tuple[str, frozenset[str]]] = {
    "book": ("BOOKED", frozenset({"booked"})),
    "reschedule": ("MOVED", frozenset({"moved", "booked", "cancelled"})),
    "cancel": ("CANCELLED", frozenset({"cancelled"})),
    "create_order": ("ORDER SAVED", frozenset({"ordered", "booked"})),
    "create_callback": ("Callback logged", frozenset({"told_staff"})),
    "escalate": ("ESCALATED", frozenset({"told_staff"})),
    "find_booking": ("Upcoming:", frozenset({"booked_seen"})),
    "order_status": ("Orders:", frozenset({"ordered"})),
}
# The tool that would make each claim true, for telling the model what to do next.
TOOL_FOR = {
    "booked": "book",
    "moved": "reschedule",
    "cancelled": "cancel",
    "ordered": "create_order",
    "told_staff": "create_callback or escalate",
}

_B, _E = post_call.WORD_START, post_call.WORD_END
# "ho gaya", "kar diya", "ho chuka": finished. Not "ho jayega", "kar deti hoon", "kar doon?".
_DONE = (
    r"(हो\s*(गया|गई|गयी|गए|चुका|चुकी)|कर\s*(दिया|दी|दिए|लिया|ली|चुकी|चुका)|"
    r"ho\s*(gaya|gayi|gai|gya|gyi|chuka|chuki)|kar\s*(diya|di|liya|li|chuki|chuka))"
)
_SENT = r"(भेज|लगा|डाल|bhej|laga|daal|dal)\s*(दिया|दी|diya|di)"
_BOOK = (
    r"(book|booked|booking|बुक|बुकिंग|confirm|confirmed|कन्फर्म|fix|पक्का|पक्की|schedule|scheduled)"
)
_APPT = r"(appointment|अपॉइंटमेंट|अपॉइन्टमेंट|अपाइंटमेंट|booking|बुकिंग|slot|स्लॉट)"
_ORDER = r"(order|ऑर्डर|आर्डर)"
_MOVE = r"(reschedule|rescheduled|रीशेड्यूल|shift|शिफ्ट|move|postpone)"
_CANCEL = r"(cancel|cancelled|canceled|कैंसिल|कैंसल|कैन्सल|रद्द|radd)"
_STAFF = r"(doctor|डॉक्टर|staff|स्टाफ|team|टीम|clinic|क्लिनिक|owner|मालिक|manager|receptionist|pharmacist)"
_CALLBACK = r"(callback|call\s*back|कॉलबैक|कॉल\s*बैक|request|रिक्वेस्ट|message|मैसेज)"
_TELL = rf"(alert|अलर्ट|inform|इन्फॉर्म|सूचित|notify|escalate|{_CALLBACK})"
_GAP = r"[^।?!\n]{0,40}?"
_I = r"(i have|i've|we have|we've) (just )?(already )?"


def _c(*patterns: str) -> list[re.Pattern]:
    return [post_call.compile_pattern(_B + p + _E) for p in patterns]


# Checked in this order; the first kind that matches decides.
_CLAIMS: list[tuple[str, list[re.Pattern]]] = [
    (
        "cancelled",
        _c(
            _CANCEL + _E + _GAP + _B + _DONE,
            r"(has been|is now|is) cancell?ed",
            _I + r"cancell?ed",
        ),
    ),
    (
        "moved",
        _c(
            _MOVE + _E + _GAP + _B + _DONE,
            _APPT
            + _E
            + _GAP
            + _B
            + rf"(change|बदल|badal)\s*({_DONE}|दिया|दी|गया|गई|diya|di|gaya|gayi)",
            r"(has been|is now) (rescheduled|moved|shifted|changed)",
            _I + r"(rescheduled|moved|shifted|changed)",
        ),
    ),
    (
        "ordered",
        _c(
            _ORDER
            + _E
            + _GAP
            + _B
            + r"(place|placed|save|saved|book|confirm|note|दर्ज|darj|पक्का|बुक)"
            + _E
            + _GAP
            + _B
            + _DONE,
            _ORDER + rf"\s*({_DONE}|{_SENT}|(ले|le) (लिया|liya)|(मिल|लग|mil|lag) (गया|gaya))",
            _ORDER + _E + _GAP + r"(has been|is now|is) (placed|saved|confirmed|booked)",
            _I + r"(placed|saved|confirmed|booked) (the |your )?" + _ORDER,
        ),
    ),
    (
        "told_staff",
        _c(
            _STAFF + _E + _GAP + _B + _TELL + _E + _GAP + _B + rf"({_DONE}|{_SENT})",
            _STAFF + _E + _GAP + _B + r"(बता|bata|बोल|bol|कह|keh)\s*(दिया|दी|diya|di)",
            _CALLBACK + _E + _GAP + _B + rf"({_DONE}|{_SENT}|दर्ज है)",
            _STAFF + _E + _GAP + r"(has been|have been|is) (alerted|informed|notified|told)",
            _I + r"(alerted|informed|notified|told|logged|requested|arranged)",
        ),
    ),
    (
        "booked",
        _c(
            _BOOK + _E + _GAP + _B + _DONE,
            _APPT + _E + _GAP + r"has been (booked|confirmed|scheduled)",
            _I + r"(booked|confirmed|scheduled)",
        ),
    ),
    (  # A state, not an act: also true of a booking that was already there.
        "booked_seen",
        _c(
            _APPT
            + _E
            + _GAP
            + _B
            + r"(book|booked|बुक|confirm|confirmed|कन्फर्म|पक्का|पक्की)\s*(है|हैं|hai|hain)",
            r"(you are|you're|is|are) (all )?(booked|confirmed|scheduled)",
        ),
    ),
]
# In the same clause as the claim, these mean it isn't one: "not done", "if", "once it is".
_NOT_CLAIM = re.compile(
    _B
    + r"(नहीं|नही|nahi|nahin|not|couldn't|can't|hasn't|haven't|isn't|unable|अगर|यदि|agar|if|जब|jab|when|"
    r"once|after|until|before|के बाद|ke baad|से पहले|se pehle|तभी|tabhi)" + _E,
    re.I,
)
# The slot went to somebody else: "that slot is already booked".
_TAKEN = re.compile(
    _B
    + r"(पहले से|पहले ही|pehle se|pehle hi|already (booked|taken)|किसी और|kisi aur|someone else|सारे|सभी|saare|"
    r"all (the )?slots|fully booked)" + _E,
    re.I,
)
_ABOUT_DETAILS = re.compile(_B + r"(number|नंबर|नम्बर|नाम|naam|name)" + _E, re.I)
_IS_APPT = re.compile(_B + f"({_APPT}|{_ORDER})" + _E, re.I)
_CLAUSE = ",;—"


def _clause(text: str, start: int, end: int) -> str:
    """The part of the sentence around text[start:end], between commas. "नहीं" about something else
    in the sentence must not excuse a claim."""
    left = max(text.rfind(c, 0, start) for c in _CLAUSE) + 1
    right = min((i for c in _CLAUSE if (i := text.find(c, end)) >= 0), default=len(text))
    return text[left:right].strip()


def claim(sentence: str) -> str | None:
    """What the sentence says was done, or None. Questions, "will be" and "not done" aren't claims."""
    text = " ".join(unicodedata.normalize("NFC", sentence).split())
    if text.endswith("?") or _TAKEN.search(text):
        return None
    for kind, patterns in _CLAIMS:
        for p in patterns:
            for m in p.finditer(text):
                body = _clause(text, m.start(), m.end())
                if _NOT_CLAIM.search(body):
                    continue
                if kind == "booked" and _ABOUT_DETAILS.search(body) and not _IS_APPT.search(body):
                    continue  # "मैंने number confirm कर लिया है"
                return kind
    return None


@dataclass(frozen=True)
class Verdict:
    """`say` is what may be spoken. `blocked` is why the sentence was stopped (MEDICAL, FALSE_CLAIM
    or ""), `detail` the matched phrase or the kind of claim."""

    say: str
    blocked: str = ""
    detail: str = ""


# A full stop ends a sentence only before a space, and not in "Dr. Asha".
_END = re.compile(r"[।?!\n]+|(?<!\bDr)(?<!\bMr)(?<!\bMs)(?<!\bMrs)(?<!डॉ)\.(?=\s)", re.I)


@dataclass
class Guard:
    """The guard for one call.

    `approved` holds lines the doctor approved word for word (the emergency instruction): they may
    be spoken as they are. `catalogue` and `selling` are for a business that sells medicines (see
    `post_call.scan`)."""

    voice: str = "female"
    approved: list[str] = field(default_factory=list)
    catalogue: list[str] = field(default_factory=list)
    selling: bool = False
    proven: set[str] = field(default_factory=set)
    blocks: list[Verdict] = field(default_factory=list)  # everything blocked in this call
    stopped: Verdict | None = None  # why the current reply was cut, if it was
    _buf: str = ""

    def __post_init__(self) -> None:
        self.voice = self.voice if self.voice in SAFE_REPLY else "female"
        self._approved = [f for a in self.approved if (f := post_call.fold(a or ""))]

    def tool_result(self, name: str, result: str) -> None:
        """Record what a tool returned. Only a result that says it succeeded counts."""
        prefix, proves = _PROOF.get(name, ("", frozenset()))
        if prefix and str(result).startswith(prefix):
            self.proven |= proves
            if name == "order_status" and "cancelled" in result:
                self.proven.add("cancelled")

    def check(self, sentence: str) -> Verdict:
        """One whole sentence: the words to speak, and why if they were changed."""
        folded = post_call.fold(sentence)
        if not folded:
            return Verdict(sentence)
        # 15 letters: a word or two of the instruction ("108", "हाँ") proves nothing.
        if not (len(folded) >= 15 and any(folded in a for a in self._approved)):
            hits = post_call.scan([sentence], self.catalogue, self.selling)
            if hits:
                safe = SAFE_REPLY_SELLING if self.selling else SAFE_REPLY
                return Verdict(safe[self.voice], MEDICAL, hits[0])
        kind = claim(sentence)
        if kind == "booked_seen":
            kind = None if self.proven & {"booked", "booked_seen"} else "booked"
        if kind and kind not in self.proven:
            return Verdict(HOLDING[self.voice], FALSE_CLAIM, kind)
        return Verdict(sentence)

    # Streaming: the model's words arrive in pieces and are held until a sentence is complete.

    def start_reply(self) -> None:
        """Call when the model starts a reply, or the caller interrupts one."""
        self._buf, self.stopped = "", None

    def _speak(self, sentence: str) -> str:
        if self.stopped or not sentence.strip():
            return (
                ""  # after a block the rest of that reply is dropped: it follows from the bad line
            )
        v = self.check(sentence)
        if v.blocked:
            self.stopped = v
            self.blocks.append(v)
            return v.say + " "
        return sentence

    def feed(self, text: str) -> str:
        """Add streamed text; returns the sentences that are complete and may be spoken."""
        self._buf += text
        out = ""
        while m := _END.search(self._buf):
            sentence, self._buf = self._buf[: m.end()], self._buf[m.end() :]
            out += self._speak(sentence)
        return out

    def finish(self) -> str:
        """The model's reply is complete: check and return what was still held."""
        rest, self._buf = self._buf, ""
        return self._speak(rest)
