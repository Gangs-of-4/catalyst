"""Hearing a mobile number said slowly, and saying numbers so the voice reads them right (C2)."""

import pytest

from src.agents.listening import speakable, unfinished_number

ASK = "अपना 10-digit mobile number बता दीजिए।"


@pytest.mark.parametrize(
    ("heard", "asked", "wait"),
    [
        ("9", ASK, True),
        ("9 8 7 6 5", ASK, True),
        ("नौ आठ", ASK, True),
        ("9876543210", ASK, False),
        ("मेरा मोबाइल नंबर है", ASK, True),
        ("मेरा नाम टेस्ट है और मेरा मोबाइल नंबर है। 9।", "नाम बताइए", True),
        ("मेरा मोबाइल नंबर है 98765", "", True),
        ("नहीं, नंबर गलत है। यह", "सही है?", True),
        ("हाँ, सही है।", "9 8 7 6 5, 4 3 2 1 0, यही number है?", False),
        ("हाँ, नंबर सही है।", "सही है?", False),
        ("नंबर क्यों चाहिए?", ASK, False),
        ("कल शाम 5 बजे", ASK, False),
        ("कल शाम 5 बजे का अपॉइंटमेंट", "कब आना है?", False),
        ("28 October को", ASK, False),
        ("मेरा नाम टेस्ट कुमार है", "नाम बताइए", False),
        ("एक अपॉइंटमेंट चाहिए", "नमस्ते", False),
        ("", ASK, False),
    ],
)
def test_waits_only_inside_a_number(heard, asked, wait):
    assert unfinished_number(heard, asked) is wait


def test_numbers_the_voice_reads_wrongly_become_words():
    assert speakable("अपना 10-digit number") == "अपना दस digit number"
    assert speakable("108 पर call कीजिए") == "एक सौ आठ पर call कीजिए"
    assert speakable("9 8 7 1 0 8, 5:10 बजे, ₹1,108") == "9 8 7 1 0 8, 5:10 बजे, ₹1,108"
