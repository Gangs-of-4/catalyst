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
ERROR = "error"  # the check itself failed, so the sentence is not spoken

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
    "order_cancelled": "order_status",
    "ordered": "create_order",
    "told_staff": "create_callback or escalate",
}

_B, _E = post_call.WORD_START, post_call.WORD_END
# "ho gaya", "kar diya", "ho chuka": finished. Not "ho jayega", "kar deti hoon", "kar doon?".
_DONE = (
    r"(हो\s*(गया|गई|गयी|गए|चुका|चुकी)|कर\s*(दिया|दी|दिए|लिया|ली|चुकी|चुका)|"
    r"ho\s*(gaya|gayi|gai|gya|gyi|chuka|chuki)|kar\s*(diya|di|liya|li|chuki|chuka)|"
    r"(करवा|करा|karwa|karva|kara)\s*(दिया|दी|लिया|ली|diya|di|liya|li))"
)
# "hua hai" is too common to allow words in between: "book hua hai", "book nahi hua hai".
_HAPPENED = r"\s+([^\s,]+\s+)?(हुआ|हुई|hua|hui)\s+(है|hai)"
_SENT = r"((भेज|लगा|डाल|bhej|laga|daal|dal)\s*(दिया|दी|diya|di)|(लग|lag)\s*(गया|गई|gaya|gayi))"
_BOOK = (
    r"(book|booked|booking|बुक|बुकिंग|confirm|confirmed|कन्फर्म|fix|पक्का|पक्की|"
    r"pakka|pakki|schedule|scheduled|reserve|reserved|रिज़र्व|final|फाइनल)"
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
_TOOK = (
    r"(लगा|रख|ले|लिख|बना|डाल|laga|rakh|le|likh|bana|daal|dal)\s*(दिया|दी|लिया|ली|diya|di|liya|li)"
)
_REMOVED = (
    r"((हटा|hata)\s*(दिया|दी|diya|di)|(हट|hat)\s*(गया|गई|gaya|gayi)|"
    rf"(delete|remove|डिलीट|रिमूव)\s*{_DONE})"
)
# Between "appointment" and "हो गया", these make it about something else: "slot full हो गया",
# "appointment के लिए callback लगा दिया", "appointment के लिए number note कर लिया".
_ELSE = (
    rf"({_CANCEL}|{_MOVE}|{_TELL}|change|बदल|badal|delete|remove|डिलीट|रिमूव|हटा|hata|"
    r"full|फुल|खत्म|ख़त्म|khatam|खाली|ख़ाली|khali|free|फ्री|available|बंद|band|miss|मिस|"
    r"check|चेक|पूरा|पूरी|start|शुरू|शुरु|देर|der|late|लेट|दिक्कत|dikkat|problem|गलती|galti|error|"
    r"fees?|फीस|charges?|payment|पेमेंट|बात|baat|number|नंबर|नम्बर|details?|नहीं|नही|nahi|nahin|not|"
    r"(नाम|naam|name)(?=\s+([^\s]+\s+){0,2}(note|नोट|लिख|likh)))"
)
# "आपकी booking cancel हो गई है" is about a cancel, not a new booking.
_NOT_A_CANCEL = rf"(?!(?<=booking)\s+([^\s,]+\s+){{0,3}}?{_CANCEL}\s+{_DONE})"
_NOT_A_CANCEL += rf"(?!(?<=बुकिंग)\s+([^\s,]+\s+){{0,3}}?{_CANCEL}\s+{_DONE})"
_ONLY = rf"((?!{_B}{_ELSE}{_E})[^।?!\n]){{0,80}}?"


def _c(*patterns: str) -> list[re.Pattern]:
    return [post_call.compile_pattern(_B + p + _E) for p in patterns]


# Checked in this order; the first kind that matches decides.
_CLAIMS: list[tuple[str, list[re.Pattern]]] = [
    (
        "cancelled",
        _c(
            _CANCEL + _E + _GAP + _B + _DONE,
            _CANCEL + _HAPPENED,
            _APPT + _E + _GAP + _B + _REMOVED,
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
            _BOOK + _E + _NOT_A_CANCEL + _GAP + _B + _DONE,
            _BOOK + _HAPPENED,
            rf"({_APPT}|time|टाइम|समय)" + _E + _GAP + _B + r"(दे|de)\s*(दिया|दी|diya|di)",
            _APPT + _E + _GAP + _B + r"(लग|lag)\s*(गया|गई|gaya|gayi)",
            _APPT + _E + _GAP + _B + r"(successful|successfully|सफल|done)",
            r"all set",
            _APPT + r"('s|" + _E + _GAP + r"has) been (booked|confirmed|scheduled)",
            _I + r"(booked|confirmed|scheduled)",
            # Without "book": "appointment हो गया है", "slot रख दिया है".
            _APPT + _E + _ONLY + _B + rf"({_DONE}|{_TOOK})",
            _APPT + _E + _GAP + _B + r"has been (set|fixed|made)",
            _I + r"(set|fixed|made|reserved) (up )?((an|the|your) )?" + _APPT,
        ),
    ),
    (  # A state, not an act: also true of a booking that was already there.
        "booked_seen",
        _c(
            _APPT
            + _E
            + _GAP
            + _B
            + r"(book|booked|बुक|confirm|confirmed|कन्फर्म|पक्का|पक्की|pakka|pakki)\s*(है|हैं|hai|hain)",
            _APPT + _E + _ONLY + _B + r"(set|सेट|तय|tay|fix|fixed|फिक्स)\s*(है|hai)",
            _APPT + r" is (now )?(all )?(set|fixed)",
            r"(you are|you're|is|are) (all )?(booked|confirmed|scheduled)",
            r"(you are|you're) already (booked|confirmed|scheduled)",
            r"already (booked|confirmed|scheduled) for you",
            r"your " + _GAP + r"(is|are) already (booked|confirmed|scheduled)",
            r"(booked|confirmed|confirm)\s+(है|hai)\s+(आपका|आपकी|aapka|aapki)\s+" + _APPT,
        ),
    ),
]
# One statement each. Not the "और" of "किसी और ने": that is "somebody else".
_BREAK = re.compile(
    r"[,;—]|"
    + _B
    + r"(?<!किसी )(?<!कोई )(?<!kisi )(?<!koi )"
    + r"(और|तथा|aur|and|लेकिन|मगर|lekin|magar|but)"
    + _E,
    re.I,
)
# "Not done", next to the verb. A "nahi" elsewhere is about something else: "ho gayi hai aur koi fees
# nahi lagegi".
_NOT_DONE_YET = re.compile(
    _B + r"(नहीं|नही|nahi|nahin|not|couldn't|can't|hasn't|haven't|isn't|unable)" + _E, re.I
)
# "If/once it is booked", said before the claim and still open there ("अगर ... तो" has closed).
_IF = re.compile(
    _B
    + r"(अगर|यदि|agar|yadi|जब|jab|तभी|tabhi|if|when|once|until|"
    + r"(after|before)(?= (it|your|the|this|that|we|i|an?|booking|appointment)\b))"
    + _E,
    re.I,
)
_THEN = re.compile(_B + r"(तो|then)" + _E, re.I)
_AFTERWARDS = re.compile(r"\s*(है|hai)?\s*(तो|उसके बाद|के बाद|ke baad|uske baad)" + _E, re.I)
# A question about the claim itself: "kya booking ho gayi hai?", "booking ho gayi hai na?".
_ASKS = re.compile(r"\s*(तो |to |अच्छा |achha )?(क्या|kya|is|are|has|have|did|was)" + _E, re.I)
_TAG = re.compile(r"\s*(है|हैं|hai|hain|ना|न|na|क्या|kya|जी|ji|\s)*\?+\s*", re.I)
# The slot went to somebody else: "किसी और ने book कर लिया है", "all the slots are booked".
_TAKEN = re.compile(
    _B + r"(किसी और|kisi aur|someone else|सारे|सभी|saare|all (the )?slots|fully booked)" + _E, re.I
)
# "Already booked" says that only of a slot or a time, and only when it isn't the caller's own.
_ALREADY = re.compile(_B + r"(पहले से|पहले ही|pehle se|pehle hi|already)" + _E, re.I)
_A_TIME = re.compile(_B + r"(slot|slots|स्लॉट|time|टाइम|समय|बजे|baje|am|pm)" + _E, re.I)
_FOR_YOU = re.compile(
    _B
    + r"(आपके|aapke|for you|your|you are|you're|"
    + r"(आपको|aapko)\s+([^\s,]+\s+){0,6}?(दे|de)\s*(दिया|दी|diya|di))"
    + _E,
    re.I,
)
_YOURS = re.compile(_B + r"(आपका|आपकी|aapka|aapki|your)\s+([^\s,]+\s+){0,4}?" + _APPT + _E, re.I)
_I_DID = re.compile(_B + r"(मैंने|maine|i|i've|we|we've)" + _E, re.I)
_ABOUT_DETAILS = re.compile(_B + r"(number|नंबर|नम्बर|नाम|naam|name)" + _E, re.I)
_IS_APPT = re.compile(_B + f"({_APPT}|{_ORDER})" + _E, re.I)
_IS_ORDER = re.compile(_B + _ORDER + _E, re.I)


def _is_claim(part: str, m: re.Match) -> bool:
    before, after = part[: m.start()], part[m.end() :]
    if any(_NOT_DONE_YET.fullmatch(w) for w in m[0].split()[-4:]):
        return False
    if any(not _THEN.search(before, i.end()) for i in _IF.finditer(before)):
        return False
    if _AFTERWARDS.match(after):
        return False
    return not (part.endswith("?") and (_ASKS.match(part) or _TAG.fullmatch(after)))


def _claims_in(part: str) -> tuple[set[str], bool]:
    """The kinds of claim in one statement, and whether any claim pattern matched at all."""
    found, matched = set(), False
    for kind, patterns in _CLAIMS:
        for m in (m for p in patterns for m in p.finditer(part)):
            matched = True
            if not _is_claim(part, m):
                continue
            if kind in ("booked", "booked_seen"):
                if _ABOUT_DETAILS.search(part) and not _IS_APPT.search(part):
                    continue  # "मैंने number confirm कर लिया है"
                already = _ALREADY.search(part)
                if (already or _TAKEN.search(part)) and not _I_DID.search(part):
                    if not _YOURS.search(part) and (
                        not already or (_A_TIME.search(part) and not _FOR_YOU.search(part))
                    ):
                        continue
                    kind = "booked_seen"  # "your appointment is already booked"
            if kind == "cancelled" and _IS_ORDER.search(part):
                kind = "order_cancelled"
            found.add(kind)
    if "ordered" in found or "moved" in found:
        found -= {"booked", "booked_seen"}  # "order book ho gaya": one act, two patterns
    if "booked" in found:
        found.discard("booked_seen")
    return found, matched


def claims(sentence: str) -> list[str]:
    """Everything the sentence says was done. Questions, "will be" and "not done" aren't claims.

    Each statement is judged alone, so a question or a "nahi" in one can't excuse the other."""
    text = " ".join(unicodedata.normalize("NFC", sentence).split())
    text = text.replace("’", "'")
    parts, start = [], 0
    for b in _BREAK.finditer(text):
        parts.append(text[start : b.start()].strip())
        start = b.end()
    parts.append(text[start:].strip())
    found, matched = set(), False
    for part in parts:
        kinds, any_match = _claims_in(part)
        found |= kinds
        matched = matched or any_match
    if not matched and len(parts) > 1:  # one claim said around a comma: "booking, 5 बजे, हो गई है"
        found, _ = _claims_in(text)
    return sorted(found)


@dataclass(frozen=True)
class Verdict:
    """`say` is what may be spoken. `blocked` is why the sentence was stopped (MEDICAL, FALSE_CLAIM,
    ERROR or ""), `detail` the matched phrase, the kind of claim or the error's type."""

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
                self.proven.add("order_cancelled")

    def check(self, sentence: str) -> Verdict:
        """One whole sentence: the words to speak, and why if they were changed. If the check itself
        fails, the sentence is not spoken."""
        try:
            return self._check(sentence)
        except Exception as e:  # the type only: a message can carry the caller's words
            return Verdict(HOLDING[self.voice], ERROR, type(e).__name__)

    def proved(self, kind: str) -> bool:
        """Whether a tool in this call really did this kind of thing."""
        if kind == "booked_seen":
            return bool(self.proven & {"booked", "booked_seen"})
        return kind in self.proven

    def _check(self, sentence: str) -> Verdict:
        folded = post_call.fold(sentence)
        if not folded:
            return Verdict(sentence)
        # 15 letters: a word or two of the instruction ("108", "हाँ") proves nothing.
        if not (len(folded) >= 15 and any(folded in a for a in self._approved)):
            hits = post_call.scan([sentence], self.catalogue, self.selling)
            if hits:
                safe = SAFE_REPLY_SELLING if self.selling else SAFE_REPLY
                return Verdict(safe[self.voice], MEDICAL, hits[0])
        for kind in claims(sentence):
            if not self.proved(kind):
                kind = "booked" if kind == "booked_seen" else kind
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
