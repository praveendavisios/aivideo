"""Math practice on the board: Mab Cat writes a sum, the child writes (or says) the answer.

The sums come from the student's assigned curricula (their lesson questions and worked examples, the
current lesson's first): Mab Cat teaches strictly from the curriculum. Made-up sums by level only when a
parent or teacher has turned on curiosity mode, or in the fun corner while no curriculum is assigned
(teaching/fun.py; see curriculum_problems() and websocket._board_start).

The correct answer is always computed here in Python, never by the language model.
Board coordinates: 800 x 380 (the robot's screen below its 100 px top bar); clients scale them.

    ┌──────────────────────── 800 ────────────────────────┐
    │   1  +  2  =                         ┌──────────┐   │
    │                                       │  answer  │   │ 380
    │   ●     ● ●      (counting dots)      │   box    │   │
    │                                       └──────────┘   │
    │                                  [Clear]   [Done]    │  ← drawn by the client
    └──────────────────────────────────────────────────────┘
"""
import random
import re
import unicodedata
import uuid

from .. import languages
from . import glyphs, handwriting

BOARD_W, BOARD_H = 800, 380
ANSWER_BOX = [548, 24, 232, 232]          # x, y, w, h
EXPR_AREA = (24, 24, 500, 232)            # where the sum is written
INK, DOT_A, DOT_B, GOOD = "#1d2b53", "#3b82f6", "#f97316", "#16a34a"
ROUND = 5                                 # problems per practice round

# Accept / ask / re-write thresholds for handwriting
SURE, UNSURE = 0.80, 0.45

PHRASES = {
    "en": {
        "start": "Let's do some maths on my board!",
        "none": "Your lessons don't have sums to practise yet, so let's keep going with your lesson.",
        "add": "What is {a} plus {b}?",
        "sub": "What is {a} minus {b}?",
        "mul": "What is {a} times {b}?",
        "div": "What is {a} divided by {b}?",
        "solve": "Let's solve it on my board!",
        "your_turn": "Write your answer on my board!",
        "correct": ["Yes! {a} {op} {b} is {c}. Well done!", "Great job! It's {c}!", "Correct! {c}. You're a star!"],
        "wrong": "Not quite. Let's count together.",
        "wrong_big": "Not quite. Try once more.",
        "solution": "The answer is {c}. Let's try another one.",
        "mirrored": "So close! Your {d} is facing the other way. Write it like mine.",
        "confirm": "Did you write {n}?",
        "unreadable": "I couldn't read that. Please write it again, nice and big.",
        "hint_add": "Count all the dots: the blue ones and the orange ones.",
        "hint_sub": "Count the dots that are not crossed out.",
        "hint_big": "Start at {a} and count {b} {more}.",
        "hint_mul": "Think of {a} groups of {b}.",
        "hint_div": "How many times does {b} fit into {a}?",
        "more": {"add": "more", "sub": "back"},
        "done": "You got {k} out of {n}! {cheer}",
        "cheer_good": "Fantastic work!", "cheer_ok": "Good practice! We'll get even better.",
        "stop": "Okay, we'll do more maths later!",
        "explain_count": "Let's count the dots together, one by one.",
        "explain_add": "Let's split it. {a} plus {t} is {p}. Now add {u} more.",
        "explain_sub": "Let's split it. {a} minus {t} is {p}. Now take away {u} more.",
        "explain_mul": "{a} groups of {b}: {b}, {b2}, and so on, {a} times.",
        "explain_div": "Count in {b}s until you reach {a}. How many did you count?",
        "together": "Let's solve it together.",
        "op": {"add": "plus", "sub": "minus", "mul": "times", "div": "divided by"},
        "solved_one": "You did it! Ask me another one any time.",
    },
    "hi": {
        "start": "चलो, मेरे बोर्ड पर थोड़ा गणित करते हैं!",
        "none": "तुम्हारे पाठों में अभी अभ्यास के लिए सवाल नहीं हैं, तो चलो अपना पाठ आगे पढ़ते हैं।",
        "add": "{a} और {b} मिलाकर कितने होते हैं?",
        "sub": "{a} में से {b} घटाएँ तो कितने बचते हैं?",
        "mul": "{a} गुणा {b} कितना होता है?",
        "div": "{a} को {b} से भाग दें तो कितना होता है?",
        "solve": "चलो, इसे मेरे बोर्ड पर हल करते हैं!",
        "your_turn": "अपना जवाब मेरे बोर्ड पर लिखो!",
        "hint_mul": "{b} के {a} समूह सोचो।",
        "hint_div": "{a} में {b} कितनी बार आता है?",
        "solved_one": "शाबाश! कभी भी मुझसे और सवाल पूछो।",
        "correct": ["शाबाश! सही जवाब {c} है।", "बहुत बढ़िया! {c} बिल्कुल सही है!"],
        "wrong": "थोड़ा और सोचो। चलो साथ में गिनते हैं।",
        "wrong_big": "थोड़ा और सोचो। एक बार फिर कोशिश करो।",
        "solution": "सही जवाब {c} है। चलो अगला करते हैं।",
        "mirrored": "बहुत पास! तुम्हारा {d} उल्टी तरफ़ है। मेरे जैसा लिखो।",
        "confirm": "क्या तुमने {n} लिखा?",
        "unreadable": "मैं पढ़ नहीं पाई। फिर से बड़ा करके लिखो।",
        "hint_add": "सारे बिंदु गिनो: नीले और नारंगी दोनों।",
        "hint_sub": "जो बिंदु कटे नहीं हैं, उन्हें गिनो।",
        "hint_big": "{a} से शुरू करो और {b} गिनो।",
        "done": "तुमने {n} में से {k} सही किए! {cheer}",
        "cheer_good": "बहुत बढ़िया!", "cheer_ok": "अच्छा अभ्यास! हम और बेहतर करेंगे।",
        "stop": "ठीक है, गणित बाद में करेंगे!",
        "explain_count": "चलो, बिंदुओं को एक-एक करके साथ में गिनते हैं।",
        "explain_add": "इसे तोड़ते हैं। {a} में {t} जोड़ो तो {p}। अब {u} और जोड़ो।",
        "explain_sub": "इसे तोड़ते हैं। {a} में से {t} घटाओ तो {p}। अब {u} और घटाओ।",
        "explain_mul": "{b} के {a} समूह: {b}, {b2}, ऐसे ही {a} बार।",
        "explain_div": "{b}-{b} करके {a} तक गिनो। कितनी बार गिना?",
        "together": "चलो, इसे साथ में हल करते हैं।",
    },
    "ml": {
        "start": "വാ, എന്റെ ബോർഡിൽ കുറച്ച് കണക്ക് ചെയ്യാം!",
        "none": "നിന്റെ പാഠങ്ങളിൽ ഇപ്പോൾ പരിശീലിക്കാൻ കണക്കുകൾ ഇല്ല, അതുകൊണ്ട് നമുക്ക് പാഠം തുടരാം.",
        "add": "{a} ഉം {b} ഉം കൂട്ടിയാൽ എത്ര?",
        "sub": "{a} ൽ നിന്ന് {b} കുറച്ചാൽ എത്ര?",
        "mul": "{a} നെ {b} കൊണ്ട് ഗുണിച്ചാൽ എത്ര?",
        "div": "{a} നെ {b} കൊണ്ട് ഹരിച്ചാൽ എത്ര?",
        "solve": "വാ, നമുക്ക് ഇത് എന്റെ ബോർഡിൽ ചെയ്യാം!",
        "your_turn": "ഉത്തരം എന്റെ ബോർഡിൽ എഴുതൂ!",
        "hint_mul": "{b} വീതമുള്ള {a} കൂട്ടങ്ങൾ ഓർക്കൂ.",
        "hint_div": "{a} ൽ {b} എത്ര തവണ ഉണ്ട്?",
        "solved_one": "മിടുക്ക്! ഇനിയും ചോദ്യങ്ങൾ ചോദിക്കൂ.",
        "correct": ["കൊള്ളാം! ശരിയുത്തരം {c} ആണ്.", "അടിപൊളി! {c} തന്നെ!"],
        "wrong": "ശരിയായില്ല. നമുക്ക് ഒരുമിച്ച് എണ്ണാം.",
        "wrong_big": "ശരിയായില്ല. ഒന്നുകൂടി നോക്കൂ.",
        "solution": "ഉത്തരം {c} ആണ്. അടുത്തത് നോക്കാം.",
        "mirrored": "ഏകദേശം ശരി! നിന്റെ {d} തിരിഞ്ഞുപോയി. എന്റേത് പോലെ എഴുതൂ.",
        "confirm": "നീ എഴുതിയത് {n} ആണോ?",
        "unreadable": "എനിക്ക് വായിക്കാൻ പറ്റിയില്ല. ഒന്നുകൂടി വലുതായി എഴുതൂ.",
        "hint_add": "എല്ലാ കുത്തുകളും എണ്ണൂ: നീലയും ഓറഞ്ചും.",
        "hint_sub": "വെട്ടാത്ത കുത്തുകൾ എണ്ണൂ.",
        "hint_big": "{a} ൽ നിന്ന് തുടങ്ങി {b} എണ്ണൂ.",
        "done": "{n} ൽ {k} ശരി! {cheer}",
        "cheer_good": "അടിപൊളി!", "cheer_ok": "നല്ല പരിശീലനം! നമ്മൾ ഇനിയും മെച്ചപ്പെടും.",
        "stop": "ശരി, കണക്ക് പിന്നെ ചെയ്യാം!",
        "explain_count": "നമുക്ക് കുത്തുകൾ ഓരോന്നായി ഒരുമിച്ച് എണ്ണാം.",
        "explain_add": "നമുക്ക് ഇത് പിരിക്കാം. {a} കൂട്ടം {t} = {p}. ഇനി {u} കൂടി കൂട്ടൂ.",
        "explain_sub": "നമുക്ക് ഇത് പിരിക്കാം. {a} ൽ നിന്ന് {t} കുറച്ചാൽ {p}. ഇനി {u} കൂടി കുറയ്ക്കൂ.",
        "explain_mul": "{b} വീതമുള്ള {a} കൂട്ടങ്ങൾ: {b}, {b2}, അങ്ങനെ {a} തവണ.",
        "explain_div": "{b} വീതം എണ്ണി {a} വരെ എത്തൂ. എത്ര തവണ എണ്ണി?",
        "together": "നമുക്ക് ഇത് ഒരുമിച്ച് ചെയ്യാം.",
    },
    "ta": {
        "start": "வா, என் பலகையில் கொஞ்சம் கணக்கு போடலாம்!",
        "none": "உன் பாடங்களில் இப்போது பயிற்சிக்கு கணக்குகள் இல்லை, அதனால் உன் பாடத்தைத் தொடரலாம்.",
        "add": "{a} உடன் {b} கூட்டினால் எவ்வளவு?",
        "sub": "{a} இலிருந்து {b} கழித்தால் எவ்வளவு?",
        "mul": "{a} பெருக்கல் {b} எவ்வளவு?",
        "div": "{a} ஐ {b} ஆல் வகுத்தால் எவ்வளவு?",
        "solve": "வா, இதை என் பலகையில் தீர்க்கலாம்!",
        "your_turn": "உன் விடையை என் பலகையில் எழுது!",
        "hint_mul": "{b} கொண்ட {a} குழுக்களை நினைத்துப் பார்.",
        "hint_div": "{a} இல் {b} எத்தனை முறை வரும்?",
        "solved_one": "சூப்பர்! எப்போது வேண்டுமானாலும் இன்னொரு கேள்வி கேள்.",
        "correct": ["சபாஷ்! சரியான விடை {c}.", "அருமை! {c} தான் சரி!"],
        "wrong": "கொஞ்சம் தவறு. சேர்ந்து எண்ணலாம்.",
        "wrong_big": "கொஞ்சம் தவறு. இன்னொரு முறை முயற்சி செய்.",
        "solution": "விடை {c}. அடுத்ததைப் பார்க்கலாம்.",
        "mirrored": "கிட்டத்தட்ட சரி! உன் {d} திரும்பி இருக்கிறது. என்னைப் போல எழுது.",
        "confirm": "நீ {n} என்று எழுதினாயா?",
        "unreadable": "என்னால் படிக்க முடியவில்லை. மீண்டும் பெரிதாக எழுது.",
        "hint_add": "எல்லா புள்ளிகளையும் எண்ணு: நீலமும் ஆரஞ்சும்.",
        "hint_sub": "அடிக்கப்படாத புள்ளிகளை எண்ணு.",
        "hint_big": "{a} இலிருந்து தொடங்கி {b} எண்ணு.",
        "done": "{n} இல் {k} சரி! {cheer}",
        "cheer_good": "அருமையான வேலை!", "cheer_ok": "நல்ல பயிற்சி! இன்னும் நன்றாகச் செய்வோம்.",
        "stop": "சரி, கணக்கு அப்புறம் போடலாம்!",
        "explain_count": "புள்ளிகளை ஒவ்வொன்றாகச் சேர்ந்து எண்ணலாம்.",
        "explain_add": "இதைப் பிரிக்கலாம். {a} உடன் {t} கூட்டினால் {p}. இப்போது இன்னும் {u} கூட்டு.",
        "explain_sub": "இதைப் பிரிக்கலாம். {a} இல் {t} கழித்தால் {p}. இப்போது இன்னும் {u} கழி.",
        "explain_mul": "{b} கொண்ட {a} குழுக்கள்: {b}, {b2}, இப்படி {a} முறை.",
        "explain_div": "{b} {b} ஆக {a} வரை எண்ணு. எத்தனை முறை எண்ணினாய்?",
        "together": "இதைச் சேர்ந்து தீர்க்கலாம்.",
    },
    "kn": {
        "start": "ಬಾ, ನನ್ನ ಬೋರ್ಡ್ ಮೇಲೆ ಸ್ವಲ್ಪ ಲೆಕ್ಕ ಮಾಡೋಣ!",
        "none": "ನಿನ್ನ ಪಾಠಗಳಲ್ಲಿ ಈಗ ಅಭ್ಯಾಸಕ್ಕೆ ಲೆಕ್ಕಗಳಿಲ್ಲ, ಹಾಗಾಗಿ ನಿನ್ನ ಪಾಠವನ್ನು ಮುಂದುವರಿಸೋಣ.",
        "add": "{a} ಮತ್ತು {b} ಕೂಡಿಸಿದರೆ ಎಷ್ಟು?",
        "sub": "{a} ರಿಂದ {b} ಕಳೆದರೆ ಎಷ್ಟು?",
        "mul": "{a} ಗುಣಿಸು {b} ಎಷ್ಟು?",
        "div": "{a} ಅನ್ನು {b} ಇಂದ ಭಾಗಿಸಿದರೆ ಎಷ್ಟು?",
        "solve": "ಬಾ, ಇದನ್ನು ನನ್ನ ಬೋರ್ಡ್ ಮೇಲೆ ಬಿಡಿಸೋಣ!",
        "your_turn": "ನಿನ್ನ ಉತ್ತರವನ್ನು ನನ್ನ ಬೋರ್ಡ್ ಮೇಲೆ ಬರೆ!",
        "hint_mul": "{b} ಇರುವ {a} ಗುಂಪುಗಳನ್ನು ಯೋಚಿಸು.",
        "hint_div": "{a} ಅಲ್ಲಿ {b} ಎಷ್ಟು ಸಲ ಬರುತ್ತದೆ?",
        "solved_one": "ಶಭಾಷ್! ಯಾವಾಗ ಬೇಕಾದರೂ ಇನ್ನೊಂದು ಪ್ರಶ್ನೆ ಕೇಳು.",
        "correct": ["ಶಭಾಷ್! ಸರಿಯಾದ ಉತ್ತರ {c}.", "ಅದ್ಭುತ! {c} ಸರಿ!"],
        "wrong": "ಸ್ವಲ್ಪ ತಪ್ಪಾಯಿತು. ಒಟ್ಟಿಗೆ ಎಣಿಸೋಣ.",
        "wrong_big": "ಸ್ವಲ್ಪ ತಪ್ಪಾಯಿತು. ಇನ್ನೊಮ್ಮೆ ಪ್ರಯತ್ನಿಸು.",
        "solution": "ಉತ್ತರ {c}. ಮುಂದಿನದನ್ನು ನೋಡೋಣ.",
        "mirrored": "ಬಹುತೇಕ ಸರಿ! ನಿನ್ನ {d} ತಿರುಗಿದೆ. ನನ್ನ ಹಾಗೆ ಬರೆ.",
        "confirm": "ನೀನು {n} ಎಂದು ಬರೆದೆಯಾ?",
        "unreadable": "ನನಗೆ ಓದಲು ಆಗಲಿಲ್ಲ. ಇನ್ನೊಮ್ಮೆ ದೊಡ್ಡದಾಗಿ ಬರೆ.",
        "hint_add": "ಎಲ್ಲಾ ಚುಕ್ಕೆಗಳನ್ನು ಎಣಿಸು: ನೀಲಿ ಮತ್ತು ಕಿತ್ತಳೆ.",
        "hint_sub": "ಹೊಡೆದು ಹಾಕದ ಚುಕ್ಕೆಗಳನ್ನು ಎಣಿಸು.",
        "hint_big": "{a} ಇಂದ ಶುರು ಮಾಡಿ {b} ಎಣಿಸು.",
        "done": "{n} ರಲ್ಲಿ {k} ಸರಿ! {cheer}",
        "cheer_good": "ಅದ್ಭುತ ಕೆಲಸ!", "cheer_ok": "ಒಳ್ಳೆಯ ಅಭ್ಯಾಸ! ಇನ್ನೂ ಚೆನ್ನಾಗಿ ಮಾಡೋಣ.",
        "stop": "ಸರಿ, ಲೆಕ್ಕ ಆಮೇಲೆ ಮಾಡೋಣ!",
        "explain_count": "ಚುಕ್ಕೆಗಳನ್ನು ಒಂದೊಂದಾಗಿ ಜೊತೆಯಾಗಿ ಎಣಿಸೋಣ.",
        "explain_add": "ಇದನ್ನು ಒಡೆಯೋಣ. {a} ಗೆ {t} ಸೇರಿಸಿದರೆ {p}. ಈಗ ಇನ್ನೂ {u} ಸೇರಿಸು.",
        "explain_sub": "ಇದನ್ನು ಒಡೆಯೋಣ. {a} ರಿಂದ {t} ಕಳೆದರೆ {p}. ಈಗ ಇನ್ನೂ {u} ಕಳೆ.",
        "explain_mul": "{b} ಇರುವ {a} ಗುಂಪುಗಳು: {b}, {b2}, ಹೀಗೆ {a} ಸಲ.",
        "explain_div": "{b} {b} ಆಗಿ {a} ವರೆಗೆ ಎಣಿಸು. ಎಷ್ಟು ಸಲ ಎಣಿಸಿದೆ?",
        "together": "ಇದನ್ನು ಜೊತೆಯಾಗಿ ಬಿಡಿಸೋಣ.",
    },
    "te": {
        "start": "రా, నా బోర్డు మీద కొంచెం లెక్కలు చేద్దాం!",
        "none": "నీ పాఠాల్లో ఇప్పుడు సాధనకు లెక్కలు లేవు, కాబట్టి నీ పాఠం కొనసాగిద్దాం.",
        "add": "{a} కి {b} కలిపితే ఎంత?",
        "sub": "{a} లో నుంచి {b} తీసేస్తే ఎంత?",
        "mul": "{a} ని {b} తో గుణిస్తే ఎంత?",
        "div": "{a} ని {b} తో భాగిస్తే ఎంత?",
        "solve": "రా, దీన్ని నా బోర్డు మీద చేద్దాం!",
        "your_turn": "నీ జవాబు నా బోర్డు మీద రాయి!",
        "hint_mul": "{b} చొప్పున {a} గుంపులు అనుకో.",
        "hint_div": "{a} లో {b} ఎన్ని సార్లు వస్తుంది?",
        "solved_one": "శభాష్! ఎప్పుడైనా ఇంకో ప్రశ్న అడుగు.",
        "correct": ["శభాష్! సరైన జవాబు {c}.", "అద్భుతం! {c} సరిగ్గా ఉంది!"],
        "wrong": "కొంచెం తప్పు. కలిసి లెక్కపెడదాం.",
        "wrong_big": "కొంచెం తప్పు. ఇంకోసారి ప్రయత్నించు.",
        "solution": "జవాబు {c}. తర్వాతది చూద్దాం.",
        "mirrored": "దాదాపు సరి! నీ {d} తిరగబడింది. నాలాగా రాయి.",
        "confirm": "నువ్వు {n} అని రాశావా?",
        "unreadable": "నేను చదవలేకపోయాను. మళ్ళీ పెద్దగా రాయి.",
        "hint_add": "అన్ని చుక్కలు లెక్కపెట్టు: నీలం, నారింజ రెండూ.",
        "hint_sub": "కొట్టేయని చుక్కలు లెక్కపెట్టు.",
        "hint_big": "{a} నుంచి మొదలుపెట్టి {b} లెక్కపెట్టు.",
        "done": "{n} లో {k} సరి! {cheer}",
        "cheer_good": "అద్భుతమైన పని!", "cheer_ok": "మంచి సాధన! ఇంకా బాగా చేద్దాం.",
        "stop": "సరే, లెక్కలు తర్వాత చేద్దాం!",
        "explain_count": "చుక్కలను ఒక్కొక్కటిగా కలిసి లెక్కపెడదాం.",
        "explain_add": "దీన్ని విడగొడదాం. {a} కి {t} కలిపితే {p}. ఇప్పుడు ఇంకా {u} కలుపు.",
        "explain_sub": "దీన్ని విడగొడదాం. {a} నుండి {t} తీసివేస్తే {p}. ఇప్పుడు ఇంకా {u} తీసివేయి.",
        "explain_mul": "{b} ఉన్న {a} గుంపులు: {b}, {b2}, ఇలా {a} సార్లు.",
        "explain_div": "{b} {b} గా {a} వరకు లెక్కపెట్టు. ఎన్ని సార్లు లెక్కపెట్టావు?",
        "together": "దీన్ని కలిసి చేద్దాం.",
    },
}

# "let's do maths", "teach me addition", "കണക്ക്", "गणित", "கணக்கு", "ಗಣಿತ", "లెక్కలు"
_ASK = re.compile(r"\b(let'?s|lets|practi[cs]e|play|do|start|teach|learn|want|show|solve|give me|try|quiz|test me|please)\b", re.I)
_MATH = re.compile(r"\b(maths?|sums|addition|adding|subtraction|subtracting|multiplication|multiplying|division|"
                   r"dividing|times tables?|arithmetic|counting|numbers|problems?)\b", re.I)
_MATH_INDIC = ("കണക്ക്", "गणित", "கணக்கு", "ಗಣಿತ", "ಲೆಕ್ಕ", "లెక్కలు", "గణితం")
_STOP = re.compile(r"\b(stop|enough|no more|i'?m done|finish|bye|close the board)\b", re.I)
_WORDS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen".split())}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}


def wants_math(text):
    t = (text or "").strip()
    return any(w in t for w in _MATH_INDIC) or bool(_ASK.search(t) and _MATH.search(t))


_YES = re.compile(r"\b(yes|yeah|yep|yup|right|correct)\b", re.I)
_NO = re.compile(r"\b(no|nope|not|wrong)\b", re.I)
_YES_INDIC = ("हाँ", "हां", "जी", "അതെ", "ശരി", "ആ ", "ஆமாம்", "ஆம்", "ಹೌದು", "అవును")
_NO_INDIC = ("नहीं", "ഇല്ല", "അല്ല", "இல்லை", "ಇಲ್ಲ", "ಅಲ್ಲ", "కాదు", "లేదు")


def yes_no(text):
    """True for yes, False for no, None when it is neither (in any launch language)."""
    t = f"{text or ''} "
    if _NO.search(t) or any(w in t for w in _NO_INDIC):
        return False
    if _YES.search(t) or any(w in t for w in _YES_INDIC):
        return True
    return None


def wants_stop(text):
    return bool(_STOP.search(text or ""))


SYMBOL = {"add": "+", "sub": "-", "mul": "×", "div": "÷"}
_NUM_ALT = "|".join(sorted(list(_WORDS) + list(_TENS), key=len, reverse=True))
_NUM_SEQ = re.compile(rf"\b(?:{_NUM_ALT})(?:[\s-]+(?:{_NUM_ALT}))*\b")


def _word_numbers(t):
    """English number words to digits: "twenty-one plus four" -> "21 plus 4" (up to 99)."""
    def repl(m):
        ws, out, i = m.group().replace("-", " ").split(), [], 0
        while i < len(ws):
            v = _TENS.get(ws[i])
            if v is not None and i + 1 < len(ws) and 0 < _WORDS.get(ws[i + 1], 0) < 10:
                v, i = v + _WORDS[ws[i + 1]], i + 1
            out.append(str(v if v is not None else _WORDS[ws[i]]))
            i += 1
        return " ".join(out)
    return _NUM_SEQ.sub(repl, t)


def _normalize(text):
    """Lower case, every script's digits as 0-9, English number words as digits."""
    t = "".join(str(unicodedata.decimal(c)) if c.isdecimal() and not c.isascii() else c for c in (text or "").lower())
    return _word_numbers(t)


def spoken_number(text):
    """The answer in a spoken or typed reply: "3", "३", "it's three", "twenty one" -> int, else None.
    The last number counts: children count on ("five, six, seven") or correct themselves ("8, no, 7")."""
    nums = re.findall(r"\d+", _normalize(text))
    return int(nums[-1]) if nums else None


_OP_WORDS = (
    (r"\bmultiplied by\b|\btimes\b|गुणा|ഗുണം|×|✕|✖|\*", " * "),
    (r"\bdivided by\b|\bdivide by\b|÷", " / "),
    (r"\bplus\b|प्लस|जमा|പ്ലസ്|\+", " + "),
    (r"\bminus\b|\btake away\b|माइनस|घटा|മൈനസ്|−|–", " - "),
)
_EXPR = re.compile(r"(?<![\d.])(\d{1,3})\s*([-+*/])\s*(\d{1,3})(?![\d.])")


def _with_ops(text):
    """Normalized text with operator words as + - * /."""
    t = _normalize(text)
    t = re.sub(r"\badd\s+(\d+)\s+(?:and|to)\s+(\d+)", r"\1 + \2", t)
    t = re.sub(r"\b(?:subtract|take(?: away)?)\s+(\d+)\s+from\s+(\d+)", r"\2 - \1", t)
    for pat, sym in _OP_WORDS:
        t = re.sub(pat, sym, t)
    return re.sub(r"(?<=\d)\s*x\s*(?=\d)", " * ", t)


def _check(op, a, b):
    if (op == "sub" and b > a) or (op == "div" and (b == 0 or a % b)) or \
            (op == "add" and a + b > 999) or (op == "mul" and a * b > 999):
        return None
    return op, a, b


def _one_expression(t):
    """The single a <op> b in t (no longer chains such as 3 + 4 + 5), else None."""
    found = list(_EXPR.finditer(t))
    if len(found) != 1:
        return None
    m = found[0]
    if re.match(r"\s*[-+*/]\s*\d", t[m.end():]) or re.search(r"\d\s*[-+*/]\s*$", t[:m.start()]):
        return None
    return m


def parse_problem(text):
    """An arithmetic problem in what the child (or the teacher) said or typed:
    "7 + 5", "what is twelve minus four?", "3 x 4", "add 2 and 6", "subtract 3 from 9", "८ + २ कितना?"
    -> (op, a, b) with op in add/sub/mul/div, or None. Only one operation; whole-number answers up to 999."""
    t = _with_ops(text)
    m = _one_expression(t)
    if not m or re.match(r"\s*(?:=|is|equals|makes)\s*\d", t[m.end():]):
        return None  # "3 + 4 = 7" states an answer, it does not ask
    op = {"+": "add", "-": "sub", "*": "mul", "/": "div"}[m.group(2)]
    return _check(op, int(m.group(1)), int(m.group(3)))


def read_reply(text):
    """What the child said while a problem is open: {"problem": (op, a, b) or None, "answer": int or None}.
    "4 plus 3" is reading the problem aloud (no answer yet); "4 plus 3 is 7" and "= 7" answer 7;
    "five, six, seven" and "8, no, 7" answer the last number."""
    t = _with_ops(text)
    m = _one_expression(t)
    if not m:
        nums = re.findall(r"\d+", t)
        return {"problem": None, "answer": int(nums[-1]) if nums else None}
    op = {"+": "add", "-": "sub", "*": "mul", "/": "div"}[m.group(2)]
    after = re.findall(r"\d+", t[m.end():])
    return {"problem": (op, int(m.group(1)), int(m.group(3))), "answer": int(after[-1]) if after else None}


def _item_text(item):
    if isinstance(item, dict):
        return str(item.get("question") or item.get("text") or item.get("example") or "")
    return str(item or "")


def curriculum_problems(nodes):
    """The sums in curriculum nodes (in order): questions such as "What is 7 + 5?" and worked examples such as
    "3 + 4 = 7" (the stated answer is dropped; it is worked out here). No duplicates."""
    out = []
    for n in nodes:
        for item in list(getattr(n, "questions", None) or []) + list(getattr(n, "examples", None) or []):
            text = re.sub(r"=\s*\d+.*$", "", _item_text(item))       # "2 + 3 = 5": the sum, not its answer
            text = re.sub(r"(\d)\.(?=\s|$)", r"\1", text)                # "Find 9 - 3." ends a sentence
            p = parse_problem(text)
            if p and p not in out:
                out.append(p)
    return out


def asked_problem(text):
    """The sum in the teacher's last question ("Great! Now, what is 5 + 2?") -> (op, a, b), else None."""
    questions = [q for q in re.findall(r"[^.!?।]*\?", text or "") if q.strip()]
    return parse_problem(questions[-1]) if questions else None


def stated_answer(text):
    """The number after "=" in "3 + 4 = 7", else None."""
    m = re.search(r"=\s*(\d+)", _normalize(text))
    return int(m.group(1)) if m else None


def level_for(student):
    """1: add within 5 (with dots) · 2: add/subtract within 10 · 3: within 20 · 4: two-digit numbers."""
    m = re.search(r"\d+", str(getattr(student, "grade", "") or ""))
    if m:
        g = int(m.group())
    elif getattr(student, "age", None):
        g = max(0, int(student.age) - 5)
    else:
        g = 1
    return 1 if g <= 1 else min(4, g)


def make_problem(level, rng):
    if level <= 1:
        a = rng.randint(1, 4)
        return "add", a, rng.randint(1, 5 - a)
    top = {2: 10, 3: 20}.get(level, 99)
    op = "add" if rng.random() < (0.7 if level == 2 else 0.55) else "sub"
    lo = 10 if level >= 4 else 1
    if op == "add":
        a = rng.randint(lo, top - 1)
        return op, a, rng.randint(1, max(1, top - a))
    a = rng.randint(max(2, lo), top)
    return op, a, rng.randint(1, a - 1)


def _say(lang, key, **kw):
    if key not in PHRASES["en"]:  # the rough sheet and "take your time" (conversation/phrases.py, every language)
        from ..conversation import phrases
        return phrases.text(lang, key, **kw)
    table = PHRASES.get(languages.base(lang) or "en", PHRASES["en"])
    val = table.get(key, PHRASES["en"][key])
    if isinstance(val, list):
        val = random.choice(val)
    if key == "correct" and "{op}" in val:
        kw["op"] = PHRASES["en"]["op"][kw.get("op_name", "add")]
    if key == "hint_big" and "{more}" in val:
        kw["more"] = PHRASES["en"]["more"][kw.get("op_name", "add")]
    return val.format(**kw)


def _dots(n, x, y, color, per_row=5, r=11, gap=34):
    return [{"op": "dot", "x": x + (i % per_row) * gap, "y": y + (i // per_row) * gap, "r": r, "color": color}
            for i in range(n)]


def _stroke(points, color=INK, width=9):
    return {"op": "stroke", "points": points, "width": width, "color": color}


class Problem:
    def __init__(self, op, a, b, level, item, total):
        self.op, self.a, self.b, self.level, self.item, self.total = op, a, b, level, item, total
        self.answer = {"add": a + b, "sub": a - b, "mul": a * b, "div": a // b if b else 0}[op]
        self.id = f"brd_{uuid.uuid4().hex[:8]}"
        self.attempts = 0
        self.hinted = False
        self.pending_confirm = None
        self.solved = False  # finished: answered correctly, or worked out together after every help
        self.help_i = 0      # the next help in MathPractice.HELP
        self.walk = None     # working it out together step by step: {"steps", "i", "miss", "shown"}

    @property
    def expected(self):
        """The number the child should say or write now: this step's while working it out together."""
        if self.walk:
            return self.walk["steps"][self.walk["i"]]["want"]
        return self.answer

    @property
    def tokens(self):
        return [str(self.a), SYMBOL[self.op], str(self.b), "="]

    @property
    def expression(self):
        return f"{self.a} {SYMBOL[self.op]} {self.b} = ?"

    def _layout(self):
        x, y, w, h = EXPR_AREA
        height = min(110, w / glyphs.tokens_width(self.tokens))
        strokes, boxes = glyphs.write(self.tokens, x, y + (h - height) / 2 - 30, height)
        return strokes, boxes, height

    def steps(self):
        strokes, boxes, _ = self._layout()
        out = [_stroke(s) for s in strokes]
        if self.level <= 1 and self.countable:  # first level: counting dots from the start
            out += self.counting_dots(boxes)
        return out

    @property
    def countable(self):
        """Small enough to count on dots."""
        return self.op in ("add", "sub") and self.a <= 10 and self.b <= 10

    def counting_dots(self, boxes=None):
        if not self.countable:
            return []
        if boxes is None:
            boxes = self._layout()[1]
        ya = EXPR_AREA[1] + EXPR_AREA[3] - 40
        if self.op == "add":
            return _dots(self.a, boxes[0][1], ya, DOT_A) + _dots(self.b, boxes[2][1], ya, DOT_B)
        dots = _dots(self.a, boxes[0][1], ya, DOT_A)
        crosses = []
        for d in dots[self.a - self.b:]:  # cross out the ones taken away
            cx, cy, r = d["x"], d["y"], d["r"]  # the cross stays inside its own dot's space
            crosses += [_stroke([[cx - r, cy - r], [cx + r, cy + r]], DOT_B, 4),
                        _stroke([[cx + r, cy - r], [cx - r, cy + r]], DOT_B, 4)]
        return dots + crosses

    def solution_steps(self):
        x, y, w, h = ANSWER_BOX
        digits = str(self.answer)
        height = min(150, (w - 40) / glyphs.tokens_width([digits]))
        width = glyphs.tokens_width([digits]) * height
        strokes, _ = glyphs.write([digits], x + (w - width) / 2, y + (h - height) / 2, height)
        return [_stroke(s, GOOD, 10) for s in strokes]

    def model_digit_steps(self, d):
        """A correctly written digit in green, beside the answer box, to copy."""
        strokes, _ = glyphs.write([str(d)], 448, 262, 100)
        return [_stroke(s, GOOD, 10) for s in strokes]

    def show(self):
        return {"type": "board_show", "board_id": self.id, "activity": "math", "item": self.item, "total": self.total,
                "level": self.level, "op": self.op, "expression": self.expression, "size": [BOARD_W, BOARD_H],
                "answer_box": ANSWER_BOX, "max_digits": len(str(self.answer)) + 1, "steps": self.steps()}


class MathPractice:
    """One practice round for one teaching connection (kept in memory)."""

    def __init__(self, student, language="en", level=None, total=ROUND, seed=None, problems=None):
        self.language = languages.base(language) or "en"
        self.level = level or level_for(student)
        self.problems = list(problems or [])  # (op, a, b) from the curriculum, in order; empty: made up by level
        self.examples = list(self.problems)   # the curriculum's sums, for rough sheet examples (never made up)
        self.total = min(total, len(self.problems)) if self.problems else total
        self.rng = random.Random(seed)
        self.correct = 0
        self.done = 0
        self.streak = 0
        self.misses = 0
        self.seen = set()
        self.problem = None
        self.single = False  # one problem the child (or the teacher) asked, not a practice round

    def say(self, key, **kw):
        return _say(self.language, key, **kw)

    def next_problem(self):
        fresh = [p for p in self.problems if p not in self.seen]
        if self.problems:
            op, a, b = fresh[0] if fresh else self.problems[self.done % len(self.problems)]
        else:
            for _ in range(50):
                op, a, b = make_problem(self.level, self.rng)
                if (op, a, b) not in self.seen:
                    break
        self.seen.add((op, a, b))
        self.problem = Problem(op, a, b, self.level, self.done + 1, self.total)
        return self.problem

    def set_problem(self, op, a, b):
        """Put a given problem on the board (one the child or the teacher asked)."""
        self.single = True
        self.total = self.done + 1
        self.problem = Problem(op, a, b, self.level, self.done + 1, self.total)
        return self.problem

    def question_text(self):
        p = self.problem
        return self.say(p.op, a=p.a, b=p.b)

    # -------------------------------------------------------------- answers
    def judge_strokes(self, strokes):
        """Handwriting -> (status, reading). status: correct | wrong | confirm | unreadable | mirrored."""
        p = self.problem
        reading = handwriting.read_number(strokes, max_digits=len(str(p.expected)) + 1)
        if reading["text"] is None:
            return "unreadable", reading
        expected = str(p.expected)
        if handwriting.prob_of(reading, expected) >= 0.5:
            return "correct", reading
        if handwriting.mirrored(reading, expected):
            return "mirrored", reading
        if reading["confidence"] >= SURE:
            return "wrong", reading
        if reading["confidence"] >= UNSURE:
            return "confirm", reading
        return "unreadable", reading

    def judge_value(self, value):
        return "correct" if value == self.problem.expected else "wrong"

    def outcome(self, status, read=None, reading=None, dont_know=False):
        """Board messages + what Mab Cat says for one answer. Updates the score. dont_know: the child said "I
        don't know" (counts as a miss; Mab Cat goes straight to her paper, no hint first)."""
        p = self.problem
        base = {"type": "board_result", "board_id": p.id, "status": status, "read": read,
                "confidence": round(reading["confidence"], 3) if reading else None, "attempt": p.attempts + 1}
        if status == "confirm":
            p.pending_confirm = read
            return [base | {"clear": False}], self.say("confirm", n=read), "thinking"
        if status == "unreadable":
            return [base | {"clear": True}], self.say("unreadable"), "concerned"
        if p.walk and status in ("correct", "wrong"):
            return self._walk_answer(p, base, status == "correct")
        p.attempts += 1
        if status == "correct":
            p.solved = True
            self._finish(True)
            return ([base | {"correct": True, "next": True, "steps": []}],
                    self.say("correct", a=p.a, b=p.b, c=p.answer, op_name=p.op), "happy")
        if status == "mirrored":
            d = handwriting.mirrored(reading, str(p.expected))[0]
            return [base | {"correct": False, "clear": True, "mirrored": d, "steps": p.model_digit_steps(d)}], \
                self.say("mirrored", d=d), "concerned"
        kind, ex = self.next_help(p, dont_know)
        lead = self.say("dont_know") if dont_know else ""
        if kind == "walk":
            return self._walk_start(p, base, lead)
        if kind == "hint":  # first miss: a hint, then try again (taking their time)
            p.hinted = True
            small = p.countable
            hint = p.counting_dots() if small and p.level > 1 else []
            if p.op in ("mul", "div"):
                text = self.say("wrong_big") + " " + self.say("hint_" + p.op, a=p.a, b=p.b)
            elif small:
                text = self.say("wrong") + " " + self.say("hint_" + p.op)
            else:
                text = self.say("wrong_big") + " " + self.say("hint_big", a=p.a, b=p.b, op_name=p.op)
            return [base | {"correct": False, "clear": True, "support": "hint"},
                    {"type": "board_hint", "board_id": p.id, "steps": hint}], text + " " + self.say("take_time"), "concerned"
        if kind == "rough":  # a smaller sum from the curriculum, worked step by step on the rough sheet
            return [base | {"correct": False, "clear": True, "support": "rough"},
                    {"type": "board_rough", "board_id": p.id, "title": self.say("rough_title"), "lines": ex["lines"],
                     "your_turn": ex["your_turn"], "note": self.say("rough_your_turn"), "example": list(ex["example"])}], \
                f"{lead} {ex['say']}".strip(), "encouraging"
        if kind == "explain":  # the child's own sum, split into a step they can do (no answer yet)
            text, dots = self.explain(p)
            return [base | {"correct": False, "clear": True, "support": "explain"},
                    {"type": "board_hint", "board_id": p.id, "steps": dots}], text, "concerned"
        p.solved = True  # every help tried: solved together, the answer in green, then the next one
        self._finish(False)
        return [base | {"correct": False, "next": True, "steps": p.solution_steps(), "expected": p.answer,
                        "support": "together"}], \
            self.say("together") + " " + self.say("solution", c=p.answer), "neutral"

    HELP = ("hint", "rough", "walk", "explain", "together")

    def next_help(self, p, dont_know=False):
        """(kind, rough sheet): one help per miss, in HELP order. "I don't know" skips the hint: straight to the
        paper. No rough sheet when the curriculum has no other sum of this kind (made-up sums never become
        examples); then (and after it) the child's own sum, worked out together step by step ("walk"). explain
        only when that would take too many steps."""
        from ..teaching import rough
        while p.help_i < len(self.HELP):
            kind = self.HELP[p.help_i]
            p.help_i += 1
            if kind == "hint" and dont_know:
                continue
            if kind == "walk":
                w = rough.walk(p.op, p.a, p.b, self.language)
                if w:
                    p.walk = {"steps": w["steps"], "done": w["done"], "intro": w["intro"], "i": 0, "miss": 0, "shown": []}
                    p.help_i = self.HELP.index("together")  # after working it out together: only "together" is left
                    return kind, None
                continue
            if kind == "explain" and p.walk is not None:
                continue
            if kind == "rough":
                ex = rough.math_example((p.op, p.a, p.b), self.examples, self.language)
                if ex:
                    return kind, ex
                continue
            return kind, None
        return "together", None

    # -------------------------------------------------------------- working it out together, step by step
    def _paper(self, p, lines, turn=None):
        """board_rough with the walk's paper: lines already shown stay, new ones are written in."""
        shown = p.walk["shown"]
        new_from = next((i for i, (x, y) in enumerate(zip(lines, shown)) if x != y), min(len(lines), len(shown)))
        p.walk["shown"] = list(lines)
        msg = {"type": "board_rough", "board_id": p.id, "title": self.say("walk_title"), "lines": list(lines),
               "walk": True, "new_from": new_from}
        if turn:
            msg["your_turn"] = turn
        return msg

    def _walk_start(self, p, base, lead=""):
        step = p.walk["steps"][0]
        text = " ".join(x for x in (lead, p.walk["intro"], step["q"]) if x)
        return [base | {"correct": False, "clear": True, "support": "walk"},
                self._paper(p, step["lines"], step["turn"])], text, "encouraging"

    def _walk_answer(self, p, base, right):
        """One answer while working it out together: right -> the next small step; wrong -> think again; wrong
        twice -> Mab Cat writes that step and asks the next. The whole sum (the last step) is the child's."""
        w = p.walk
        step = w["steps"][w["i"]]
        last = w["i"] == len(w["steps"]) - 1
        if right:
            if last:  # the child said the answer: worked out with help (shown as practised, not mastered)
                p.solved = True
                p.attempts += 1
                self._finish(False)
                msgs = [base | {"correct": True, "next": True, "steps": [], "support": "walk"},
                        self._paper(p, w["done"])]
                return msgs, f"{self.say('walk_yes', n=step['want'])} {self.say('walk_done')}", "happy"
            lead = self.say("walk_yes", n=step["want"])
        else:
            w["miss"] += 1
            if w["miss"] < 2:  # think again: the same small step
                return [base | {"correct": False, "clear": True, "support": "walk"}], \
                    f"{self.say('walk_try')} {step['q']}", "encouraging"
            if last:  # every small step done and still stuck: say it together
                p.walk = None
                p.attempts += 1
                p.solved = True
                self._finish(False)
                return [base | {"correct": False, "next": True, "steps": p.solution_steps(), "expected": p.answer,
                                "support": "together"}], \
                    self.say("together") + " " + self.say("solution", c=p.answer), "neutral"
            lead = self.say("walk_tell", n=step["want"])
        w["i"] += 1
        w["miss"] = 0
        nxt = w["steps"][w["i"]]
        return [base | {"correct": right, "clear": True, "support": "walk"}, self._paper(p, nxt["lines"], nxt["turn"])], \
            f"{lead} {nxt['q']}", "happy" if right else "encouraging"

    def explain(self, p):
        """(what to say, dots for the board) for the second try: count the dots, or split the sum into a
        tens step the child can do (the partial result only, never the answer)."""
        if p.countable:
            return self.say("explain_count"), p.counting_dots()
        if p.op in ("add", "sub") and p.b >= 10 and p.b % 10:
            t, u = p.b - p.b % 10, p.b % 10
            return self.say("explain_" + p.op, a=p.a, t=t, u=u, p=p.a + t if p.op == "add" else p.a - t), []
        if p.op == "mul":
            return self.say("explain_mul", a=p.a, b=p.b, b2=2 * p.b), []
        if p.op == "div":
            return self.say("explain_div", a=p.a, b=p.b), []
        return self.say("hint_big", a=p.a, b=p.b, op_name=p.op), []

    def _finish(self, ok):
        self.done += 1
        if ok:
            self.correct += 1
            self.streak, self.misses = self.streak + 1, 0
            if self.streak >= 3 and self.level < 4:
                self.level, self.streak = self.level + 1, 0
        else:
            self.streak, self.misses = 0, self.misses + 1
            if self.misses >= 2 and self.level > 1:
                self.level, self.misses = self.level - 1, 0

    @property
    def finished(self):
        return self.done >= self.total

    def summary_text(self):
        if self.single:
            return self.say("solved_one") if self.correct else ""
        good = self.correct >= max(1, self.total - 1)
        return self.say("done", k=self.correct, n=self.total, cheer=self.say("cheer_good" if good else "cheer_ok"))
