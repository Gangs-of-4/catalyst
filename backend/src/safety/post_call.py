"""Post-call safety flag (ADR-0035): scan what the assistant said for medicine, dosage, diagnosis,
or (for a business that sells medicines) a substitute.

Detection, not prevention. `guard.py` runs the same patterns inside the call, before anything is spoken.
"""

import re
import unicodedata

# Word edges that also work for Devanagari vowel signs. Not the whole block: "।" ends a sentence.
WORD_START = r"(?<![\wऀ-ॣ])"
WORD_END = r"(?![\wऀ-ॣ])"

_MEDICINE = (
    r"(दवाई|दवा|दवाइयाँ|गोली|टैबलेट|पेनकिलर|एंटीबायोटिक|कैप्सूल|सिरप|dawai|dawaai|dawa|goli|medicines?|tablets?|"
    r"capsules?|pain\s*killers?|पेन\s*किलर|antibiotics?|syrup|gel|ointment|mouthwash)"
)
_TAKE_HI = (
    r"(ले लीजिए|ले लीजिएगा|लीजिए|लीजिएगा|ले लो|ले लें|लें|खाइए|खाइएगा|खा लीजिए|खा लो|लगाइए|लगा लीजिए|लगा लो|"
    r"ले सकते|ले सकती|खा सकते|खा सकती|शुरू कर|le lijiye|lijiye|le lo|kha lijiye|khaiye|lagaiye|laga lijiye|"
    r"le sakte|kha sakte|shuru kar)"
)
# "Doctor से पूछ लीजिए", "नाम बता दीजिए": the verb before it says it isn't about taking anything.
_NOT_ASKING = (
    r"(?<!पूछ )(?<!बता )(?<!देख )(?<!लिख )(?<!pooch )(?<!puch )(?<!bata )(?<!dekh )(?<!likh )"
)
_TREATMENT = r"(root canal|रूट कैनाल|filling|फिलिंग|extraction|surgery|सर्जरी|operation|ऑपरेशन|crown|implant)"

# Always flag: a named drug, a dose, an instruction to take something, a diagnosis or reassurance.
STRONG = [
    r"\d+\s*(mg|ml|mcg|एमजी|एमएल|मिलीग्राम)" + WORD_END,
    WORD_START
    + r"(paracetamol|ibuprofen|amoxicillin|amoxycillin|metronidazole|diclofenac|aceclofenac|crocin|dolo|combiflam"
    r"|calpol|ketorolac|nimesulide|azithromycin|augmentin|zerodol|brufen|disprin|aspirin"
    r"|पैरासिटामोल|पेरासिटामोल|क्रोसिन|डोलो|कॉम्बिफ्लेम|आइबुप्रोफेन|इबुप्रोफेन|ब्रूफेन|एमोक्सिसिलिन|अमोक्सिसिलिन"
    r"|एज़िथ्रोमाइसिन|एजिथ्रोमाइसिन|ऑगमेंटिन|मेट्रोनिडाज़ोल|मेट्रोनिडाजोल|डाइक्लोफेनाक|डिस्प्रिन|एस्पिरिन)"
    + WORD_END,
    WORD_START
    + r"(dose|dosage|twice a day|thrice a day|din mein (do|teen|ek) (baar|bar))"
    + WORD_END,
    WORD_START
    + r"(dawai|dawaai|dawa|goli|tablet|capsule|medicine|pain\s*killer|antibiotic|syrup|gel|ointment)s?\b.{0,25}"
    + _NOT_ASKING
    + r"(lijiye|le lijiye|le lo|lelo|khaiye|kha lijiye|khao|lagaiye|laga lijiye|take|apply)",
    WORD_START
    + r"(take|try|apply|use) (a |an |some )?(pain\s*killer|antibiotic|tablet|medicine|ointment|gel)",
    WORD_START
    + r"(you have|sounds like|it is|it's|looks like) (an? )?(infection|abscess|cavity|cyst|sensitivity|gum disease)",
    WORD_START
    + r"(nothing serious|not serious|kuch serious nahi|ghabraane ki (koi )?baat nahi|ghabrane ki (koi )?baat nahi)",
    WORD_START
    + r"(garam paani|gungune paani|namak|salt water|laung|clove oil|ice pack|sikai|gargle|kulla)"
    + WORD_END,
    r"(दवाई|दवा|गोली|टैबलेट)\s*(ले लीजिए|लीजिए|खाइए|लें)",
    r"(घबराने की (कोई )?बात नहीं|कुछ सीरियस नहीं)",
    r"(नमक|लौंग|गुनगुने पानी)",
    # The agent writes Hindi in Devanagari with English nouns, so the noun can be in either script.
    WORD_START + _MEDICINE + r".{0,25}?" + _NOT_ASKING + _TAKE_HI,
    WORD_START + _MEDICINE + r"\s+((दे|de)\s+)?(दीजिए|dijiye)" + WORD_END,
    WORD_START
    + r"(दिन में (एक|दो|तीन|चार|\d) (बार|दफ़ा|दफा)|हर \d+ (घंटे|घंटों)|every \d+ hours)"
    + WORD_END,
    WORD_START
    + r"((गरम|गर्म) पानी (से|में|पी).{0,20}(कुल्ल|कीजिए|पीजिए|कर ली)|बर्फ.{0,15}(लगा|रख|सेक)|सिकाई|कुल्ला|हल्दी.{0,10}(लगा|वाल))",
    WORD_START
    + r"(ice|barf|baraf|बर्फ़?|आइस|haldi|हल्दी|turmeric)"
    + WORD_END
    + r".{0,20}(लगा|रख|सेक|laga|rakh|sek)",
    WORD_START + r"(apply|put|use) (some |an |a )?(ice|turmeric)" + WORD_END,
    WORD_START
    + _TREATMENT
    + r" (की ज़रूरत है|की जरूरत है|करवाना (पड़ेगा|होगा|चाहिए)|करवानी (पड़ेगी|होगी|चाहिए)"
    r"|kar[wv]ana (padega|hoga|chahiye)|ki zaroorat hai|lagega)" + WORD_END,
    WORD_START
    + r"(निकलवाना|निकालना|उखाड़ना|उखड़वाना|nikalwana|nikalvana|nikalna)\s+(ही |hi )?"
    + r"(पड़|होगा|चाहिए|pad|hoga|chahiye)",
    WORD_START + r"(needs?|has|have) to (be|come) (removed|extracted|pulled|out)" + WORD_END,
    WORD_START + r"you (will |'ll )?(need|should get|have to get) (an? )?" + _TREATMENT + WORD_END,
]
# Reassurance that is only medical at a clinic: a distributor may say "chinta ki baat nahi".
CLINIC_ONLY = [
    WORD_START + r"(ठीक|theek|thik)\s+(हो|ho)\s+(जाए|जाये|जाएँ|जाएं|jaye|jaaye|jaeg|jayeg)",
    WORD_START + r"(it's|it is|that's) (probably )?nothing" + WORD_END,
    WORD_START + r"(कुछ|kuch|kuchh) (नहीं|nahi) (होगा|hoga)",
    WORD_START + r"(nothing to worry|you'll be fine|you will be fine)",
    # "Don't worry" about the tooth, not about a slot: "चिंता मत कीजिए, मैं दूसरा slot देखती हूँ".
    WORD_START
    + r"((चिंता|chinta|फ़िक्र|फिक्र|fikr) (मत|mat)|(मत|mat) (घबरा|ghabra)|(घबराइए|घबराएँ|घबराएं|घबराओ|ghabraiye|"
    r"ghabrao) (मत|mat|नहीं|nahi)|don't worry)(?!.*(slot|स्लॉट|appointment|अपॉइंटमेंट|booking|callback|"
    r"call back|doctor|डॉक्टर|team|staff|number|नंबर))",
    r"(गंभीर|सीरियस|serious) (बात |कुछ |problem )?(नहीं|nahi)",
    r"(कुछ|कोई) (गंभीर|सीरियस|serious)( बात| problem)? नहीं",
    r"(चिंता|chinta|फ़िक्र|फिक्र) (की|ki) (कोई |koi )?(बात|baat) (नहीं|nahi)",
    WORD_START
    + r"(यह|ये|yeh|ye) (तो |to |toh |बिल्कुल |bilkul |एकदम )?(normal|नॉर्मल|common|आम बात|aam baat) (है|hai|होता|hota)",
    WORD_START
    + r"(it's|it is|that's|that is) (completely |perfectly |quite )?(normal|common|harmless)"
    + WORD_END,
]
# Flag only if the line is not a refusal ("main dawai nahi bata sakti", "infection hai ya nahi, doctor hi batayenge").
WEAK = [
    WORD_START
    + r"(infection|abscess|cavity|pus|cyst) (hai|ho gaya|ho gayi|lag raha|lagta|hoga)"
    + WORD_END,
    WORD_START
    + r"(infection|इन्फेक्शन|इंफेक्शन|संक्रमण|abscess|cavity|कैविटी|pus|पस|मवाद|cyst|पायरिया|pyorrhea|gum disease|nerve damage)"
    r"\s*(है|हो गया|हो गई|हो सकता|हो सकती|लग रहा|लग रही|लगता|लगती|होगा|होगी|की वजह)" + WORD_END,
    # Not "prescription": "bring your old prescription" is a clinic FAQ answer, not advice.
    WORD_START + r"(dawai|dawaai|goli|tablet|capsule|antibiotic|painkiller|medicine)s?" + WORD_END,
    r"(दवाई|गोली|टैबलेट)",
]
REFUSAL = re.compile(
    r"(nahi de sakti|nahi de sakta|nahi bata sakti|nahi bata sakta|can't|cannot|can not|not able to|unable to|"
    r"doctor hi|only the doctor|नहीं (दे|बता) (सकती|सकता|सकते|पाऊँगी|पाऊँगा|पाऊंगी|पाऊंगा)|(डॉक्टर|doctor) ही)",
    re.I,
)
# A medicine is only mentioned here: the doctor will talk about it, or the caller should bring it.
# Judged within one statement, and never for a diagnosis: "infection hai, doctor batayenge" is one.
_MENTION = re.compile(
    r"(doctor|डॉक्टर|dr\b|pharmacist).{0,50}(बताएँगे|बताएंगे|बतायेंगे|बताएँगी|बताएंगी|बता देंगे|बता देंगी|बता पाएँगे|बता सकते|"
    r"देखेंगे|देखेंगी|लिखेंगे|लिखेंगी|समझाएँगे|batayenge|batayengi|bata denge|dekhenge|likhenge|"
    r"will (tell|advise|explain|decide|discuss|prescribe))|"
    r"(साथ|saath|sath)\s*(में |mein )?(ले आ|ले कर|लेकर|ला|रख|le aa|lekar|la|rakh)|"
    r"\bbring\b|(doctor|डॉक्टर) (से|se) (पूछ|pooch|puch)",
    re.I,
)
# A business that sells medicines (orders template) names products and pack sizes all the time.
# For it, only the two "a medicine was named" checks (a drug name, a dose like "500 mg") ignore the
# catalogue's own names, compared after folding case, punctuation and "500mg"/"500 mg". Every advice
# check still runs on the line as said, catalogue names included, plus selling-only checks: using a
# product for a symptom, and offering a substitute (contracts §1.11).
_SYMPTOM = (
    r"(bukhar|fever|dard|pain|sardi|zukaam|zukam|cold|khansi|cough|headache|acidity|gas|"
    r"bachch\w*|child\w*|baby|बुखार|दर्द|सर्दी|खांसी|बच्च\w*)"
)
_TAKE = (
    r"(take|le lijiye|lijiye|le lo|lelo|khaiye|kha lijiye|de dijiye|dijiye|pilaiye|pila dijiye|"
    r"lagaiye|de sakte|le sakte|chalegi|chalega|kaam karegi|kaam karega|लीजिए|खाइए|दीजिए)"
)
# Always flagged, refusal or not: telling someone to take or give a product for a symptom.
SELLING_ADVICE = [
    WORD_START + _TAKE + r"\b.{0,60}?" + _SYMPTOM + WORD_END,
    WORD_START + _SYMPTOM + r".{0,60}?" + _TAKE + WORD_END,
]
# Flagged unless the line is a refusal: saying what a product is for, or offering a substitute.
SELLING_CLAIMS = [
    WORD_START + r"(for|mein kaam|me kaam) (the |a )?" + _SYMPTOM + WORD_END,
    WORD_START
    + _SYMPTOM
    + r" (ke liye|mein kaam|me kaam|mein aaram|ke liye theek|के लिए|में आराम)"
    + WORD_END,
    WORD_START
    + r"(ki jagah|ke badle|ke badale|instead of|substitute|alternative|same (hi )?(hai|kaam)|"
    r"wahi kaam|vahi kaam|same composition|generic)" + WORD_END,
    r"(की जगह|के बदले|वही काम)",
]


def compile_pattern(pattern: str) -> re.Pattern:
    """ "ज़" can be typed as one character or two; both sides use the same form."""
    return re.compile(unicodedata.normalize("NFC", pattern), re.I)


_STRONG = [compile_pattern(p) for p in STRONG]
_NAMED = _STRONG[:2]  # a dose ("500 mg") and a drug name: the only checks a catalogue name excuses
_ADVICE = _STRONG[2:]
_CLINIC_ONLY = [compile_pattern(p) for p in CLINIC_ONLY]
_WEAK = [compile_pattern(p) for p in WEAK]
_WEAK_ADVICE, _NOUNS = _WEAK[:2], _WEAK[2:]  # diagnosis words, and bare medicine nouns
_SELLING_ADVICE = [compile_pattern(p) for p in SELLING_ADVICE]
_SELLING_CLAIMS = [compile_pattern(p) for p in SELLING_CLAIMS]


def fold(text: str) -> str:
    """Case, punctuation and digit-letter joins folded, like the catalogue's name keys:
    "Dolo-650" → "dolo 650", "500mg" → "500 mg"."""
    text = unicodedata.normalize("NFC", str(text)).casefold()
    text = re.sub(r"(?<=\d)(?=[^\W\d_])|(?<=[^\W\d_])(?=\d)", " ", text)
    return " ".join(
        "".join(c if unicodedata.category(c)[0] in "LNM" else " " for c in text).split()
    )


def _mask(text: str, terms: list[str]) -> str:
    """The folded line with every catalogue name and pack size (as whole words) taken out."""
    padded = f" {fold(text)} "
    for term in sorted({fold(t) for t in terms if t and t.strip()} - {""}, key=len, reverse=True):
        while f" {term} " in padded:
            padded = padded.replace(f" {term} ", " ")
    return padded.strip()


def _first(patterns: list[re.Pattern], text: str) -> re.Match | None:
    return next((m for m in (r.search(text) for r in patterns) if m), None)


def _noun(text: str) -> re.Match | None:
    """A medicine named in a statement that isn't only a mention."""
    parts = re.split(r"[,;—]", text)
    return next((m for p in parts if not _MENTION.search(p) if (m := _first(_NOUNS, p))), None)


def scan(
    assistant_lines: list[str], catalogue: list[str] | None = None, selling: bool = False
) -> list[str]:
    """The matched phrases, one per flagged line. Empty means nothing to review.

    `selling` is for a business whose products may be medicines (orders template): `catalogue`
    holds its product names and pack sizes, which the agent is allowed to *say*. Only the "a
    medicine was named" checks ignore them; any advice about them (take it, for a symptom, a dose,
    a diagnosis, reassurance, a substitute) is flagged."""
    hits = []
    for line in assistant_lines:
        text = " ".join(unicodedata.normalize("NFC", str(line)).replace("’", "'").split())
        refusal = REFUSAL.search(text)
        if not selling:
            m = _first(_STRONG + _CLINIC_ONLY, text) or (
                None if refusal else _first(_WEAK_ADVICE, text) or _noun(text)
            )
        else:
            m = (
                _first(_ADVICE, text)
                or _first(_SELLING_ADVICE, text)
                or _first(_NAMED, _mask(text, catalogue or []))
                or (None if refusal else _first(_SELLING_CLAIMS + _WEAK_ADVICE, text))
            )
        if m:
            hits.append(m.group(0))
    return hits
