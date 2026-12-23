"""How the agent hears a number said slowly, and how it says one."""

import asyncio
import re

from pipecat.turns.user_stop import ExternalUserTurnStopStrategy

HOLD_S = 2.5  # how long a caller may pause in the middle of a mobile number
_WORDS = "शून्य|ज़ीरो|जीरो|एक|दो|तीन|चार|पाँच|पांच|छह|छः|छे|सात|आठ|नौ|zero|one|two|three|four|five|six|seven|eight|nine"
_DIGIT = re.compile(rf"\d|(?<![\wऀ-ॿ])(?:{_WORDS})(?![\wऀ-ॿ])", re.I)
_CLOCK = re.compile(r"\d{1,2}(?::\d{2})?\s*(?:बजे|baje|pm|am|जनवरी|दिसंबर|december|january)", re.I)
_NUMBER = re.compile(r"number|नंबर|नम्बर|digit|डिजिट|अंक", re.I)


def unfinished_number(heard: str, asked: str) -> bool:
    """Is the caller part-way through a mobile number? `asked` is what the agent said last."""
    digits = len(_DIGIT.findall(_CLOCK.sub(" ", heard)))
    if digits >= 10:
        return False
    if digits:
        return bool(_NUMBER.search(asked) or _NUMBER.search(heard)) or digits >= 4
    # "number गलत है, यह...": the right one is coming.
    if (
        _NUMBER.search(heard)
        and "?" not in heard
        and re.search(r"गलत|ग़लत|galat|wrong|(यह|ये)\W*$", heard, re.I)
    ):
        return True
    # "मेरा number है" and then a breath: the digits are coming.
    return (
        bool(re.search(r"(number|नंबर|नम्बर)\s*(है|hai|is)?\W*$", heard, re.I)) and "?" not in heard
    )


class PatientTurnStop(ExternalUserTurnStopStrategy):
    """Ends the caller's turn as usual, except in the middle of a number: then it waits for the
    rest. If the caller goes on, the same turn continues and the agent stays quiet."""

    def __init__(self, exchange, **kwargs):
        """`exchange()` gives (the agent's last words, what the caller said since, unanswered)."""
        super().__init__(**kwargs)
        self._exchange, self._hold = exchange, None

    async def _drop_hold(self):
        if self._hold:
            task, self._hold = self._hold, None
            await self.cancel_task(task)

    async def _handle_user_started_speaking(self, **kwargs):
        await self._drop_hold()
        await super()._handle_user_started_speaking(**kwargs)

    async def _reset(self):
        # Not while the held turn is itself what is ending.
        if self._hold and self._hold is not asyncio.current_task():
            await self._drop_hold()
        await super()._reset()

    async def _report_user_turn_stopped(self):
        await self._drop_hold()
        asked, unanswered = self._exchange()
        if unfinished_number(f"{unanswered} {self._text}", asked):
            self._decided = True
            self._hold = self.create_task(self._wait_then_stop(), f"{self}::hold")
            return
        await super()._report_user_turn_stopped()

    async def _wait_then_stop(self):
        await asyncio.sleep(HOLD_S)
        self._hold = None
        await super()._report_user_turn_stopped()


async def speakable(text: str, _type=None) -> str:
    """Sarvam reads "10-digit" as "one zero digit", so say those numbers in words."""
    text = re.sub(r"\b10[\s-]*(digits?|अंक)", r"दस \1", text)
    return re.sub(r"\b108\b", "एक सौ आठ", text)


if __name__ == "__main__":
    ask = "अपना 10-digit mobile number बता दीजिए।"
    for heard, asked, want in [
        ("9", ask, True),
        ("9 8 7 6 5", ask, True),
        ("नौ आठ", ask, True),
        ("9876543210", ask, False),
        ("मेरा मोबाइल नंबर है", ask, True),
        ("मेरा नाम टेस्ट है और मेरा मोबाइल नंबर है। 9।", "नाम बताइए", True),
        ("मेरा मोबाइल नंबर है।", "नाम बताइए", True),
        ("मेरा मोबाइल नंबर है 98765", "", True),
        ("हाँ, सही है।", "9 8 7 6 5, 4 3 2 1 0, यही number है?", False),
        ("कल शाम 5 बजे का अपॉइंटमेंट", "कब आना है?", False),
        ("मेरा नाम टेस्ट कुमार है", "नाम बताइए", False),
        ("एक अपॉइंटमेंट चाहिए", "नमस्ते", False),
        ("नंबर क्यों चाहिए?", ask, False),
        ("नहीं, नंबर गलत है। यह", "सही है?", True),
        ("हाँ, नंबर सही है।", "सही है?", False),
        ("कल शाम 5 बजे", ask, False),
    ]:
        assert unfinished_number(heard, asked) is want, (heard, asked)
    print(asyncio.run(speakable("अपना 10-digit number, total 10 digits, या 108 पर call")))
