"""Text-to-speech latency benchmark: how soon Mab Cat starts talking, per engine and language.

    python -m mabixai.backend.speech.tts.latency                       # every engine that works here
    python -m mabixai.backend.speech.tts.latency --engines parler --languages ml --runs 5

For each reply it measures, on this machine and with the real models:
  first_audio_ms   time until the first piece of audio is ready, sentence by sentence as the robot gets it
  first_clause_ms  the same with the first long sentence split at its first comma (what the server does)
  total_ms         the whole reply, sentence by sentence
  audio_s          length of the speech; rtf = total_ms / 1000 / audio_s (below 1: faster than real time)
The first run of each engine (model loading) is reported apart as warmup_ms and left out of the averages.
Writes <DATA_DIR>/benchmarks/tts_latency.json and .md.
"""
import argparse
import json
import os
import statistics
import time

from ...config import settings
from . import engines

REPLIES = {
    "en": ["Of course! Last time we learned addition, and today we can learn subtraction. Shall we start?",
           "Good try! Here's a small hint: think about what plants need from the sun. Take your time.",
           "Last time we learned how plants make their food from sunlight, and today we will see how leaves "
           "breathe through tiny holes. Are you ready?"],
    "ml": ["തീർച്ചയായും! കഴിഞ്ഞ തവണ നമ്മൾ സങ്കലനം പഠിച്ചു, ഇന്ന് വ്യവകലനം പഠിക്കാം. തുടങ്ങാമോ?",
           "നല്ല ശ്രമം! ഒരു ചെറിയ സൂചന തരാം: ചെടികൾക്ക് സൂര്യനിൽ നിന്ന് എന്താണ് വേണ്ടത് എന്ന് ആലോചിക്കൂ.",
           "കഴിഞ്ഞ തവണ ചെടികൾ സൂര്യപ്രകാശത്തിൽ നിന്ന് ഭക്ഷണം ഉണ്ടാക്കുന്നത് നമ്മൾ പഠിച്ചു, ഇന്ന് ഇലകൾ ചെറിയ "
           "സുഷിരങ്ങളിലൂടെ ശ്വസിക്കുന്നത് നോക്കാം. തയ്യാറാണോ?"],
    "hi": ["ज़रूर! पिछली बार हमने जोड़ सीखा था, और आज हम घटाना सीख सकते हैं। शुरू करें?",
           "अच्छी कोशिश! एक छोटा संकेत: सोचो, पौधों को सूरज से क्या चाहिए।",
           "पिछली बार हमने सीखा कि पौधे धूप से अपना खाना कैसे बनाते हैं, और आज हम देखेंगे कि पत्तियाँ छोटे "
           "छेदों से साँस कैसे लेती हैं। तैयार हो?"],
    "ta": ["நிச்சயமாக! கடந்த முறை நாம் கூட்டல் கற்றோம், இன்று கழித்தல் கற்கலாம். தொடங்கலாமா?",
           "நல்ல முயற்சி! ஒரு சிறிய குறிப்பு: செடிகளுக்கு சூரியனிடமிருந்து என்ன தேவை என்று யோசி."],
    "kn": ["ಖಂಡಿತ! ಕಳೆದ ಸಲ ನಾವು ಕೂಡುವುದನ್ನು ಕಲಿತೆವು, ಇಂದು ಕಳೆಯುವುದನ್ನು ಕಲಿಯೋಣ. ಶುರು ಮಾಡೋಣವೇ?",
           "ಒಳ್ಳೆಯ ಪ್ರಯತ್ನ! ಒಂದು ಸಣ್ಣ ಸುಳಿವು: ಸಸ್ಯಗಳಿಗೆ ಸೂರ್ಯನಿಂದ ಏನು ಬೇಕು ಎಂದು ಯೋಚಿಸು."],
    "te": ["తప్పకుండా! పోయిన సారి మనం కూడిక నేర్చుకున్నాం, ఈ రోజు తీసివేత నేర్చుకుందాం. మొదలుపెడదామా?",
           "మంచి ప్రయత్నం! ఒక చిన్న సూచన: మొక్కలకు సూర్యుడి నుండి ఏమి కావాలో ఆలోచించు."],
}


def _synth(engine, text, lang):
    t0 = time.perf_counter()
    part = engines.synth(text, lang, prefer=engine, out_rate=16000)
    return (time.perf_counter() - t0) * 1000, part


def measure(engine, lang, runs=3):
    """dict of timings for one engine and language, or {"error": ...}."""
    rows, warm = [], None
    for r in range(runs + 1):
        for reply in REPLIES[lang]:
            whole = engines.sentences(reply)
            split = engines.first_clause(whole, min_len=40)
            try:
                ms_first, part = _synth(engine, whole[0], lang)
                if part["engine"] != engine:
                    return {"error": f"{engine} not used (fell back to {part['engine']})"}
                ms_clause, _ = _synth(engine, split[0], lang)
                total, audio = ms_first, len(part["pcm"]) / 2 / 16000
                for s in whole[1:]:
                    ms, p = _synth(engine, s, lang)
                    total, audio = total + ms, audio + len(p["pcm"]) / 2 / 16000
            except engines.TTSUnavailable as exc:
                return {"error": str(exc)}
            if r == 0 and warm is None:
                warm = ms_first
                continue
            rows.append({"first_audio_ms": ms_first, "first_clause_ms": ms_clause, "total_ms": total, "audio_s": audio})
    avg = {k: round(statistics.mean(x[k] for x in rows), 1 if k == "audio_s" else 0) for k in rows[0]}
    avg["rtf"] = round(avg["total_ms"] / 1000 / avg["audio_s"], 2) if avg["audio_s"] else None
    avg["p90_first_clause_ms"] = round(sorted(x["first_clause_ms"] for x in rows)[int(len(rows) * 0.9) - 1])
    return {"engine": engine, "language": lang, "runs": len(rows), "warmup_ms": round(warm or 0), **avg}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--engines", default="kokoro,parler,espeak")
    ap.add_argument("--languages", default=",".join(REPLIES))
    ap.add_argument("--runs", type=int, default=3)
    a = ap.parse_args(argv)
    status = engines.status()
    results = []
    for name in a.engines.split(","):
        ok = status.get(name, {}).get("available") if isinstance(status.get(name), dict) else None
        for lang in a.languages.split(","):
            if name == "kokoro" and lang != "en" and lang != "hi":
                continue  # Kokoro has no Malayalam/Tamil/Kannada/Telugu voice (only an approximation)
            res = measure(name, lang, a.runs) if ok is not False else {"error": "engine not available here"}
            res.setdefault("engine", name)
            res.setdefault("language", lang)
            results.append(res)
            print(json.dumps(res, ensure_ascii=False))
    out = os.path.join(settings.DATA_DIR, "benchmarks")
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "tts_latency.json"), "w") as f:
        json.dump({"cpu": os.cpu_count(), "results": results}, f, indent=1, ensure_ascii=False)
    lines = ["| engine | language | first sentence (ms) | first clause (ms) | p90 first clause | whole reply (ms) | audio (s) | RTF |",
             "|---|---|---|---|---|---|---|---|"]
    for r in results:
        if "error" in r:
            lines.append(f"| {r['engine']} | {r['language']} | {r['error']} | | | | | |")
        else:
            lines.append(f"| {r['engine']} | {r['language']} | {r['first_audio_ms']:.0f} | {r['first_clause_ms']:.0f} | "
                         f"{r['p90_first_clause_ms']} | {r['total_ms']:.0f} | {r['audio_s']} | {r['rtf']} |")
    with open(os.path.join(out, "tts_latency.md"), "w") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines))
    return results


if __name__ == "__main__":
    main()
