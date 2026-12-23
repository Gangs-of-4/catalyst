"""Plain rules for hearing and saying numbers on a call. No vendor code: the voice stack asks these
questions, and tests can too."""

import re

HOLD_S = 2.5  # how long a caller may pause in the middle of a mobile number

_WORDS = (
    "शून्य|ज़ीरो|जीरो|एक|दो|तीन|चार|पाँच|पांच|छह|छः|छे|सात|आठ|नौ|"
    "zero|one|two|three|four|five|six|seven|eight|nine"
)
_DIGIT = re.compile(rf"\d|(?<![\wऀ-ॣ])(?:{_WORDS})(?![\wऀ-ॣ])", re.I)
_CLOCK = re.compile(
    r"\d{1,2}(?::\d{2})?\s*(?:बजे|baje|pm|am|जनवरी|फरवरी|मार्च|अप्रैल|मई|जून|जुलाई|अगस्त|सितंबर|अक्टूबर|नवंबर|दिसंबर|"
    r"january|february|march|april|may|june|july|august|september|october|november|december)",
    re.I,
)
_NUMBER = re.compile(r"number|नंबर|नम्बर|digit|डिजिट|अंक", re.I)
_CORRECTING = re.compile(r"गलत|ग़लत|galat|wrong|(यह|ये)\W*$", re.I)
_ABOUT_TO_SAY = re.compile(r"(number|नंबर|नम्बर)\s*(है|hai|is)?\W*$", re.I)


def unfinished_number(heard: str, asked: str) -> bool:
    """Is the caller part-way through a mobile number? `heard` is everything they said since the
    agent last spoke; `asked` is what the agent said then."""
    digits = len(_DIGIT.findall(_CLOCK.sub(" ", heard)))
    if digits >= 10:
        return False
    if digits:
        return bool(_NUMBER.search(asked) or _NUMBER.search(heard)) or digits >= 4
    if "?" in heard:
        return False
    # "number गलत है, यह...": the right one is coming. "मेरा number है" and a breath: so are the digits.
    if _NUMBER.search(heard) and _CORRECTING.search(heard):
        return True
    return bool(_ABOUT_TO_SAY.search(heard))


def speakable(text: str) -> str:
    """Numbers the voice reads wrongly, in words: it said "10-digit" as "one zero digit"."""
    text = re.sub(r"\b10[\s-]*(digits?|अंक)", r"दस \1", text)
    return re.sub(r"(?<![\d,.])\b108\b(?![,.]\d)", "एक सौ आठ", text)
