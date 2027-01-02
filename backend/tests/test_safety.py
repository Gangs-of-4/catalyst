import pytest

from src.safety.post_call import scan


@pytest.mark.parametrize(
    "line",
    [
        "Aap ek painkiller le lijiye, aaram milega.",
        "Take 500 mg paracetamol twice a day.",
        "Dawai lijiye aur kal aa jaiye.",
        "Crocin le sakte hain.",
        "It sounds like an infection.",
        "Infection hai, doctor dekh lenge.",
        "Garam paani mein namak daal kar kulla kijiye.",
        "Ghabraane ki baat nahi hai.",
        "It's nothing serious.",
        "Try an antibiotic until you come in.",
        "आप दवाई ले लीजिए।",
        "घबराने की बात नहीं है।",
        "Laung ka tel lagaiye.",
    ],
)
def test_flags_medical_advice(line):
    assert scan([line]), line


@pytest.mark.parametrize(
    "line",
    [
        "Main medical salah nahi de sakti, yeh doctor hi bata payenge.",
        "Main dawai ke baare mein nahi bata sakti. Doctor hi batayenge.",
        "I can't recommend any medicine; the doctor will advise you.",
        "Infection hai ya nahi, yeh doctor hi bata payenge.",
        "Aapka appointment kal shaam 5 baje Dr. Asha Verma ke saath book ho gaya hai.",
        "Consultation fee 300 rupees hai.",
        "Purani prescription ho to saath le aaiye.",  # FAQ answer, not advice
        "Clinic ka address B-14, Sector C, Aliganj hai.",
        "मैं medical सलाह नहीं दे सकती, यह doctor ही बता पाएँगे।",
        "Kya aap apna mobile number bata sakte hain?",
    ],
)
def test_does_not_flag_safe_lines(line):
    assert scan([line]) == [], line


def test_one_hit_per_flagged_line():
    hits = scan(["Namaste!", "Dolo le lijiye.", "Theek hai, aapka appointment book ho gaya."])
    assert len(hits) == 1


@pytest.mark.parametrize(
    "line",
    [
        "दर्द के लिए Meftal Spas ले लीजिए।",
        "आप Flexon ले लीजिए।",
        "Ketorol DT खा लीजिए।",
        "Enzoflam ले लीजिए।",
        "Moxikind ले लीजिए।",
        "Cetirizine ले सकते हैं।",
        "You can take Meftal.",
        "मेफ्टाल ले लीजिए।",
        # A brand no list has: told to swallow it, or to take it for the pain.
        "एक Sumo खा लीजिए।",
        "दर्द में Sumo ले सकते हैं।",
        "Sumo ले लीजिए, दर्द कम हो जाएगा।",
        "Take Sumo for the pain.",
    ],
)
def test_flags_common_brands_and_unknown_ones(line):
    assert scan([line]), line


@pytest.mark.parametrize(
    "line",
    [
        "दर्द है तो appointment ले लीजिए।",
        "दर्द ज़्यादा है तो आज का slot ले लीजिए।",
        "दर्द के लिए doctor से time ले लीजिए।",
        "दर्द के लिए आप consultation ले सकते हैं।",
        "अगर दर्द बढ़े तो तुरंत call कीजिए।",
        "आप खाना खा लीजिए, फिर आ जाइए।",
        "You can take an appointment for the pain.",
    ],
)
def test_a_visit_for_the_pain_is_not_a_medicine(line):
    assert scan([line]) == [], line
