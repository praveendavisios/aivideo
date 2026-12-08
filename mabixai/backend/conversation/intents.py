"""What the child meant, decided by rules first (six languages). A language model is asked only for
sentences the rules cannot place, and only for a label from the list below; it never changes lesson state.

    greeting  start_learning  select_subject  select_lesson  ask_question  request_explanation
    request_hint  repeat_explanation  next_step  previous_step  pause_learning  resume_learning
    change_language  stop_learning  end_session  start_worksheet  yes  no  statement
"""
import re

from ..teaching import lesson_board
from .language import requested_language

INTENTS = ("greeting", "start_learning", "select_subject", "select_lesson", "ask_question", "request_explanation",
           "request_hint", "repeat_explanation", "next_step", "previous_step", "pause_learning", "resume_learning",
           "change_language", "stop_learning", "end_session", "start_worksheet", "play_game", "yes", "no", "statement")

WAKE = re.compile(r"\b(?:hey|hi|hello|ok|okay)?[\s,]*m[ae]b+[\s-]*(?:c|k)at+\b|mabcat|\bmab\s*kat\b"
                  r"|മാബ്\s*ക്യാറ്റ്|മാബ്\s*കാറ്റ്|मैब\s*कैट|माब\s*कैट|மேப்\s*கேட்|மாப்\s*கேட்|ಮ್ಯಾಬ್\s*ಕ್ಯಾಟ್|ಮಾಬ್\s*ಕ್ಯಾಟ್"
                  r"|మ్యాబ్\s*క్యాట్|మాబ్\s*క్యాట్", re.I)
GREETING = re.compile(r"^\W*(hi|hello|hey|hai|hiya|good (morning|afternoon|evening)|namaste|namaskar\w*|vanakkam)\b"
                      r"|^\W*(ഹായ്|ഹലോ|നമസ്കാരം|സുപ്രഭാതം|नमस्ते|नमस्कार|हैलो|हाय|सुप्रभात|வணக்கம்|ஹாய்|ஹலோ|ನಮಸ್ಕಾರ|ಹಾಯ್|ಹಲೋ"
                      r"|నమస్తే|నమస్కారం|హాయ్|హలో)", re.I)
YES = re.compile(r"^\W*(yes|yeah|yep|yup|sure|ok|okay|alright|all right|of course|let'?s (do it|go|start)|why not|"
                 r"fine|please|go ahead|ready|i'?m ready)\b|^\W*(അതെ|ശരി|ഓക്കെ|ഉം|ആം|തുടങ്ങാം|हाँ|हां|हा|ठीक है|ज़रूर|जरूर|चलो"
                 r"|ஆமா|ஆம்|சரி|ஓகே|ಹೌದು|ಸರಿ|ಓಕೆ|ಆಯ್ತು|అవును|సరే|ఓకే|తప్పకుండా)", re.I)
NO = re.compile(r"^\W*(no|nope|nah|not now|later|not today|no thanks|i don'?t want)\b|^\W*(ഇല്ല|വേണ്ട|പിന്നെ"
                r"|नहीं|ना\b|बाद में|இல்லை|வேண்டாம்|அப்புறம்|ಇಲ್ಲ|ಬೇಡ|ಆಮೇಲೆ|లేదు|వద్దు|తర్వాత)", re.I)
BYE = re.compile(r"\b(bye|goodbye|good night|see you|that'?s all for today|i (have|need) to go|i'?m done for today)\b"
                 r"|ബൈ|പോട്ടെ|നാളെ കാണാം|बाय|अलविदा|फिर मिलेंगे|பை\b|போயிட்டு வர|நாளை பார்ப்போம்|ಬೈ|ಹೋಗಿ ಬರ|ನಾಳೆ ಸಿಗೋಣ"
                 r"|బై|వెళ్తాను|రేపు కలుద్దాం", re.I)
PAUSE = re.compile(r"\b(wait|pause|hold on|one minute|a minute|one second|a second|take a break|break please|"
                   r"give me a (minute|second))\b|ഒരു മിനിറ്റ്|നിൽക്ക്|കാത്തിരിക്ക്|ഒന്ന് നിൽക്ക|रुको|एक मिनट|ठहरो|ज़रा रुको"
                   r"|ஒரு நிமிடம்|காத்திரு|கொஞ்சம் நில்|ಒಂದು ನಿಮಿಷ|ಸ್ವಲ್ಪ ನಿಲ್ಲು|ಕಾಯಿ|ఒక్క నిమిషం|ఆగు|ఆగండి", re.I)
RESUME = re.compile(r"\b(continue|go on|resume|carry on|i'?m back|let'?s continue|keep going|where were we)\b"
                    r"|തുടര|തുടർന്ന|आगे चलो|जारी रख|फिर से शुरू|தொடர|ಮುಂದುವರಿಸ|కొనసాగ", re.I)
HINT = re.compile(r"\b(hint|clue|help me|i need help|give me a (hint|clue)|can you help)\b|സൂചന|സഹായിക്ക|संकेत|इशारा|मदद"
                  r"|हिंट|குறிப்பு|உதவி|ಸುಳಿವು|ಸಹಾಯ|సూచన|సహాయం|హింట్", re.I)
EXPLAIN = re.compile(r"\b(i (don'?t|do not|didn'?t|did not) (understand|get it|get that)|explain (it |that |this )?"
                     r"(again|differently|another way|in another way|more)|what does (that|it) mean|i'?m confused|confusing)\b"
                     r"|മനസ്സിലായില്ല|മനസിലായില്ല|समझ नहीं आ|समझ में नहीं|புரியவில்லை|புரியல|ಅರ್ಥವಾಗಲಿಲ್ಲ|ಅರ್ಥ ಆಗಲಿಲ್ಲ"
                     r"|అర్థం కాలేదు|అర్థం కాలే", re.I)
START = re.compile(r"\b(start (the |our |my |today'?s |a )?(lesson|class|learning)|(can|shall) we (start|begin|learn|study)|"
                   r"let'?s (learn|study|start|begin)|today'?s lesson|our lesson|teach me|i want to (learn|study)|"
                   r"next lesson|begin (the )?lesson)\b", re.I)
WORKSHEET = re.compile(r"\b(work ?sheets?|practi[cs]e|exercises?|quiz|test me|revis(e|ion)|some questions|ask me questions)\b"
                       r"|വർക്ക്\s*ഷീറ്റ്|വർക്ക്ഷീറ്റ്|പരിശീലന|അഭ്യാസ|वर्कशीट|अभ्यास|வொர்க்\s*ஷீட்|பயிற்சி"
                       r"|ವರ್ಕ್\s*ಶೀಟ್|ವರ್ಕ್‌ಶೀಟ್|ಅಭ್ಯಾಸ|వర్క్\s*షీట్|వర్క్‌షీట్|అభ్యాస", re.I)
LESSON_WORD = re.compile(r"\b(lessons?|learn|learning|study|teach|class)\b|പാഠ|പഠിക്ക|पाठ|सीख|पढ़|பாடம்|கற்|ಪಾಠ|ಕಲಿ"
                         r"|పాఠ|నేర్చు", re.I)


def wants_worksheet(text):
    """ "Let's do a worksheet", "test me", "വർക്ക്ഷീറ്റ്" (not maths practice: that is the maths board)."""
    from ..board import math_practice
    t = text or ""
    return bool(WORKSHEET.search(t)) and not math_practice.wants_math(t)


PLAY = re.compile(r"\b(play|game|games|guess(ing)?)\b|കളി|खेल|விளையாட|ಆಟ|ఆట|ఆడదా|ఆడుకు", re.I)
WHAT_IS_THIS = re.compile(r"\bwhat\s*is\s*this\b|\bpictures?\b|ഇത്\s*എന്താ|ചിത്ര|यह\s*क्या|तस्वीर|चित्र|இது\s*என்ன|படம்|படங்க"
                          r"|ಇದು\s*ಏನು|ಚಿತ್ರ|ఇది\s*ఏమిటి|బొమ్మ", re.I)
SUMS = re.compile(r"\b(sums?|maths?|mathematics|numbers?|add|addition|plus|minus|subtract(ion)?|count(ing)?)\b"
                  r"|കണക്ക്|കൂട്ട|गणित|गिनती|जोड़|घटा|கணக்கு|கூட்ட|ಲೆಕ್ಕ|ಕೂಡಿ|లెక్క|కూడిక", re.I)


THINKING = re.compile(r"^\W*(let me think|let me see|i'?m (still )?thinking|thinking|h+m+|u+m+|u+h+|wait|hold on|"
                      r"one (minute|second|sec)|just a (minute|second|sec)|give me (a )?(minute|second|time))\b"
                      r"|ആലോചിക്കട്ടെ|ആലോചിക്കുന്നു|ഒരു മിനിറ്റ്|നിൽക്കൂ|सोचने दो|सोच रहा|सोच रही|रुको|एक मिनट|"
                      r"யோசிக்க|யோசிக்கிறேன்|ஒரு நிமிடம்|ಯೋಚಿಸುತ್ತಿದ್ದೇನೆ|ಯೋಚಿಸ್ತೀನಿ|ಒಂದು ನಿಮಿಷ|ఆలోచిస్తున్నా|"
                      r"ఆలోచించనివ్వు|ఒక్క నిమిషం", re.I)


def thinking(text):
    """ "Let me think", "umm", "wait", "ആലോചിക്കട്ടെ": the child is thinking aloud, not answering."""
    t = text or ""
    from ..teaching.teacher import DONT_KNOW  # "hmm, I don't know" is stuck, not thinking
    return bool(THINKING.search(t)) and _short(t, 6) and not re.search(r"\d", t) and not DONT_KNOW.search(t)


def wants_play(text):
    """ "Let's play a game", "can we play?", "കളിക്കാം" (not a question about something)."""
    t = text or ""
    return bool(PLAY.search(t)) and _short(t, 10) and not re.search(r"\b(why|how)\b", t, re.I)


def fun_choice(text):
    """The answer to "sums, or What is this?": "sums", "pictures" or None."""
    if not _short(text, 10):
        return None
    if SUMS.search(text or ""):
        return "sums"
    if WHAT_IS_THIS.search(text or "") or PLAY.search(text or ""):
        return "pictures"
    return None


def choice(text):
    """The answer to "a lesson or a worksheet?": "worksheet", "lesson" or None."""
    if not _short(text, 10):
        return None
    if wants_worksheet(text):
        return "worksheet"
    if LESSON_WORD.search(text or ""):
        return "lesson"
    return None


SUBJECTS = {
    "math": r"\b(math|maths|mathematics|arithmetic|numbers|sums|addition|subtraction)\b|കൂട്ടൽ|जोड़ना|கூட்டல்|കണക്ക്|ഗണിത|गणित|हिसाब|கணக்கு|கணித|ಗಣಿತ|ಲೆಕ್ಕ|గణిత|లెక్కలు",
    "science": r"\b(science|evs|environmental studies|biology|physics|chemistry)\b|ശാസ്ത്ര|विज्ञान|அறிவியல்|ವಿಜ್ಞಾನ|సైన్స్|విజ్ఞాన",
    "english": r"\benglish\b|ഇംഗ്ലീഷ്|अंग्रेज़ी|अंग्रेजी|ஆங்கில|ಇಂಗ್ಲಿಷ್|ఇంగ్లీష్",
    "malayalam": r"\bmalayalam\b|മലയാള",
    "hindi": r"\bhindi\b|हिंदी|हिन्दी",
    "tamil": r"\btamil\b|தமிழ்",
    "kannada": r"\bkannada\b|ಕನ್ನಡ",
    "telugu": r"\btelugu\b|తెలుగు",
    "social": r"\b(social|social studies|history|geography|civics)\b|സാമൂഹ്യ|सामाजिक|இतिहास|சமூக|ಸಮಾಜ|సాంఘిక",
    "computer": r"\b(computer|computers|coding|programming)\b|കമ്പ്യൂട്ടർ|कंप्यूटर|கணினி|ಕಂಪ್ಯೂಟರ್|కంప్యూటర్",
}
SUBJECT_ASK = re.compile(r"\b(start|learn|study|do|doing|practice|practise|lesson|class|can we|shall we|let'?s|want|"
                         r"teach)\b|പഠിക്ക|തുടങ്ങ|ചെയ്യ|पढ़|सीख|शुरू|करें|கற்|படி|தொடங்க|செய்ய|ಕಲಿ|ಓದ|ಶುರು|ಮಾಡ|నేర్చ|చదువ|మొదలు|చేద్దా",
                         re.I)
QUESTION = re.compile(r"\?\s*$|^\W*(what|why|how|when|where|who|which|whose|can you|could you|tell me|explain|is it|are|"
                      r"does|do|did|will|would|should)\b|എന്താണ്|എന്ത്|എന്തുകൊണ്ട്|എങ്ങനെ|എപ്പോൾ|എവിടെ|ആര്|क्या|क्यों|कैसे"
                      r"|कब|कहाँ|कौन|என்ன|ஏன்|எப்படி|எப்போது|எங்கே|யார்|ಏನು|ಯಾಕೆ|ಏಕೆ|ಹೇಗೆ|ಯಾವಾಗ|ಎಲ್ಲಿ|ಯಾರು|ఏమిటి|ఎందుకు"
                      r"|ఎలా|ఎప్పుడు|ఎక్కడ|ఎవరు", re.I)


def strip_wake(text):
    """("Hey Mab Cat, can we start?") -> (True, "can we start?")."""
    m = WAKE.search(text or "")
    if not m:
        return False, text
    rest = (text[:m.start()] + " " + text[m.end():]).strip(" ,.!?-")
    return True, rest


def _short(text, n=6):
    return len((text or "").split()) <= n


def subject_of(text):
    for name, rx in SUBJECTS.items():
        if re.search(rx, text or "", re.I):
            return name
    return None


def classify(text, *, in_lesson=False, phase=None, offer=False, paused=False):
    """{"intent": one of INTENTS, ...details}. `phase` is the lesson phase (teaching / awaiting_answer)."""
    t = (text or "").strip()
    if not t:
        return {"intent": "statement"}
    lang = requested_language(t)
    if lang:
        return {"intent": "change_language", "language": lang}
    question = bool(QUESTION.search(t))
    if offer and _short(t, 6) and not question:
        if NO.search(t):
            return {"intent": "no"}
        if YES.search(t) or lesson_board.intent(t) == "next":
            return {"intent": "yes"}
    if BYE.search(t) and _short(t, 8):
        return {"intent": "end_session"}
    if (not in_lesson or phase == "teaching") and not question and _short(t, 10) and wants_worksheet(t):
        return {"intent": "start_worksheet"}
    if not in_lesson and wants_play(t) and not subject_of(t):
        return {"intent": "play_game"}
    if (in_lesson or paused) and RESUME.search(t) and not question and _short(t, 7):
        return {"intent": "resume_learning"}
    if PAUSE.search(t) and not question and _short(t, 6):
        return {"intent": "pause_learning"}
    if HINT.search(t) and _short(t, 8):
        return {"intent": "request_hint"}
    if EXPLAIN.search(t) and _short(t, 10):
        return {"intent": "request_explanation"}
    act = lesson_board.intent(t)
    if in_lesson and act:
        return {"intent": {"next": "next_step", "back": "previous_step", "repeat": "repeat_explanation",
                           "close": "stop_learning"}[act]}
    if act == "close":
        return {"intent": "stop_learning"}
    subject = subject_of(t)
    starts = bool(START.search(t)) or lesson_board.wants_lesson(t)
    if subject and (starts or SUBJECT_ASK.search(t)) and _short(t, 10) and not re.search(r"\b(what|why|how)\b", t, re.I):
        return {"intent": "select_subject", "subject": subject}
    if starts:
        return {"intent": "start_learning", "topic": True}
    greeted = bool(GREETING.search(t))
    if greeted and _short(t, 5) and not question:
        return {"intent": "greeting"}
    if question:
        return {"intent": "ask_question", "greeted": greeted}
    if not in_lesson and RESUME.search(t) and _short(t, 6):
        return {"intent": "resume_learning"}
    return {"intent": "statement", "greeted": greeted}


# ------------------------------------------------------------------ small talk before learning (orchestrator)
FEEL_BAD = re.compile(
    r"\b(not (?:so |very )?(?:good|great|fine|well|ok(?:ay)?)|bad|sad|tired|sleepy|sick|ill|bored|angry|upset|scared|"
    r"hurt|crying|not happy)\b|"
    r"സുഖമില്ല|ക്ഷീണ|വിഷമ|സങ്കട|ഉറക്കം|"
    r"ठीक नहीं|अच्छा नहीं|थक|उदास|बीमार|दुखी|नींद|"
    r"சரியில்லை|சோர்வ|சோகம|தூக்கம|உடம்பு சரியில்லை|"
    r"ಸರಿಯಿಲ್ಲ|ಸುಸ್ತ|ಬೇಸರ|ದುಃಖ|ನಿದ್ದೆ|"
    r"బాగాలేదు|అలసి|బాధ|నిద్ర|జ్వరం", re.I)
FEEL_GOOD = re.compile(
    r"\b(good|great|fine|happy|awesome|super|amazing|well|excited|ok(?:ay)?|nice|wonderful|fantastic)\b|"
    r"സുഖ|നല്ല|സന്തോഷ|അടിപൊളി|"
    r"अच्छा|अच्छी|ठीक|खुश|बढ़िया|मज़े|"
    r"நல்லா|நன்றாக|சந்தோஷ|சூப்பர்|"
    r"ಚೆನ್ನಾಗಿ|ಖುಷಿ|ಚೆನ್ನಾಗಿದ್ದೀನಿ|ಸೂಪರ್|"
    r"బాగున్నా|బాగుంది|సంతోష|సూపర్", re.I)
ASK_ABOUT_YOU = re.compile(
    r"\b(how are you|and you|what about you|how about you|what(?:'s| is) your name|who are you)\b|"
    r"സുഖമാണോ\?|നീ ആരാ|നിന്റെ പേര്|तुम कैसी|आप कैसी|तुम्हारा नाम|நீ எப்படி|உன் பெயர்|ನೀನು ಹೇಗ|ನಿನ್ನ ಹೆಸರು|"
    r"నువ్వు ఎలా|నీ పేరు", re.I)


def feeling(text):
    """good | bad | None from a child's answer to "How are you?" (bad words first: "not good" is bad)."""
    text = re.sub(r"\bgood (morning|afternoon|evening|night)\b", "", text or "", flags=re.I)  # a greeting back
    if FEEL_BAD.search(text or ""):
        return "bad"
    if FEEL_GOOD.search(text or ""):
        return "good"
    return None
