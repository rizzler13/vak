"""
vāk — Deterministic Temporal Resolver

Build Note Principle:
"LLM does language and judgment. Code does time math, scheduling, counting and state changes.
Never let the LLM compute clock times, sum durations, or mutate state directly."

This module parses raw time expressions in English, Hindi (Devanagari/Latin), and Kannada (Kannada/Latin)
and deterministically computes ISO timestamps against the user's reference now and timezone.
"""

import re
from datetime import datetime, timedelta, time
from typing import Optional, Tuple
from zoneinfo import ZoneInfo
import logging

logger = logging.getLogger("vak.temporal")

# Regex & token dictionaries for multilingual expressions
TODAY_TOKENS = {
    "today", "tonight", "this morning", "this afternoon", "this evening", "right now",
    "aaj", "aaj shaam", "aaj subah", "aaj dopahar", "aaj raat",
    "आज", "आज सुबह", "आज दोपहर", "आज शाम", "आज रात",
    "ivattu", "ee dina", "ivathu", "ee belagge", "ee sanje",
    "ಇವತ್ತು", "ಈ ದಿನ", "ಈ ಸಂಜೆ", "ಈ ಬೆಳಿಗ್ಗೆ", "ಈ ರಾತ್ರಿ"
}

TOMORROW_TOKENS = {
    "tomorrow", "tomorrow morning", "tomorrow afternoon", "tomorrow evening", "tomorrow night",
    "naale", "naale belagge", "naale sanje", "naale rathri", "nale",
    "ನಾಳೆ", "ನಾಳೆ ಬೆಳಿಗ್ಗೆ", "ನಾಳೆ ಸಂಜೆ", "ನಾಳೆ ರಾತ್ರಿ"
}

YESTERDAY_TOKENS = {
    "yesterday", "yesterday morning", "yesterday evening", "yesterday night",
    "kal raat", "kal shaam", "kal subah", "kal dopahar",
    "ninne", "ninne belagge", "ninne sanje", "ninne rathri",
    "ನಿನ್ನೆ", "ನಿನ್ನೆ ಬೆಳಿಗ್ಗೆ", "ನಿನ್ನೆ ಸಂಜೆ"
}

DAY_AFTER_TOMORROW_TOKENS = {"day after tomorrow", "naadiddu", "naadidu", "ನಾಡಿದ್ದು", "parson", "परसों"}

# Weekday names -> Python weekday (Mon=0). English, Hindi (Latin/Devanagari), Kannada (Latin/script)
WEEKDAY_TOKENS = {
    0: ["monday", "somvar", "somwar", "somavara", "सोमवार", "ಸೋಮವಾರ"],
    1: ["tuesday", "mangalvar", "mangalwar", "mangalavara", "मंगलवार", "ಮಂಗಳವಾರ"],
    2: ["wednesday", "budhvar", "budhwar", "budhavara", "बुधवार", "ಬುಧವಾರ"],
    3: ["thursday", "guruvar", "guruwar", "guruvara", "brihaspativar", "गुरुवार", "ಗುರುವಾರ"],
    4: ["friday", "shukravar", "shukrawar", "shukravara", "शुक्रवार", "ಶುಕ್ರವಾರ"],
    5: ["saturday", "shanivar", "shaniwar", "shanivara", "शनिवार", "ಶನಿವಾರ"],
    6: ["sunday", "ravivar", "raviwar", "ravivara", "bhanuvara", "रविवार", "ಭಾನುವಾರ"],
}


def _relative_day_offset(text: str, reference_now: datetime) -> Optional[int]:
    """Day offsets the today/tomorrow tokens can't express: day after tomorrow, in N days, weekdays."""
    if any(t in text for t in DAY_AFTER_TOMORROW_TOKENS):
        return 2

    m = re.search(r"\bin (\d{1,2}) days?\b", text)
    if m:
        return int(m.group(1))

    for weekday, names in WEEKDAY_TOKENS.items():
        if any(re.search(rf"(?<!\w){re.escape(n)}(?!\w)", text) for n in names):
            offset = (weekday - reference_now.weekday()) % 7
            if offset == 0 and re.search(r"\bnext\b", text):
                offset = 7
            return offset
    return None


# Hindi "kal" disambiguation helpers
HINDI_PAST_MARKERS = [
    r"\btha\b", r"\bthi\b", r"\bthe\b", r"\bkiya\b", r"\bgaya\b", r"\bgayi\b",
    r"\bdiya\b", r"\bliya\b", r"\bdekha\b", r"\bsuna\b", r"\bho chuka\b",
    r"था", r"थी", r"थे", r"किया", r"गया", r"गई", r"दिया", r"लिया", r"देखा"
]

HINDI_FUTURE_MARKERS = [
    r"\bkarunga\b", r"\bkarungi\b", r"\bjaunga\b", r"\bjaungi\b", r"\bdunga\b",
    r"\bdungi\b", r"\bmilunga\b", r"\bpadhunga\b", r"\bbhejunga\b", r"\bkarenge\b",
    r"\bshuru\b", r"\bstart\b", r"\bhoga\b", r"\bhogi\b",
    r"करूँगा", r"करूँगी", r"जाऊँगा", r"जाऊँगी", r"दूँगा", r"दूँगी", r"मिलूँगा", r"पढ़ूँगा", r"भेजूँगा", r"करेंगे"
]

KANNADA_FUTURE_MARKERS = [
    r"\bhogtini\b", r"\bmaadthini\b", r"\bmaadbeku\b", r"\bbaruthene\b", r"\bstart maadthini\b",
    r"\bmadona\b", r"\bkodtini\b", r"\bmugisbeku\b", r"\bmadbeku\b",
    r"ಮಾಡುತ್ತೇನೆ", r"ಮಾಡಬೇಕು", r"ಹೋಗುತ್ತೇನೆ", r"ಬರುತ್ತೇನೆ", r"ಮುಗಿಸಬೇಕು"
]

KANNADA_PAST_MARKERS = [
    r"\bmaadide\b", r"\bhogidde\b", r"\bbande\b", r"\bkotta\b", r"\bithu\b",
    r"ಮಾಡಿದೆ", r"ಹೋಗಿದ್ದೆ", r"ಬಂದೆ"
]


def disambiguate_hindi_kal(raw_phrase: str, full_sentence: str) -> Tuple[Optional[str], bool]:
    """
    Disambiguates Hindi 'kal' into 'yesterday' or 'tomorrow' using surrounding verb tense.
    Returns (resolved_direction: 'yesterday'|'tomorrow'|None, is_ambiguous: bool).
    """
    sentence_lower = full_sentence.lower()
    raw_lower = raw_phrase.lower()

    # Check for explicit past markers
    for marker in HINDI_PAST_MARKERS:
        if re.search(marker, sentence_lower):
            return "yesterday", False

    # Check for explicit future markers
    for marker in HINDI_FUTURE_MARKERS:
        if re.search(marker, sentence_lower):
            return "tomorrow", False

    # Check if raw itself says 'kal subah' / 'kal shaam' without verb: still slightly ambiguous if tense missing
    if "kal" in raw_lower or "कल" in raw_lower:
        # If no explicit past or future verb found in the entire sentence
        return None, True

    return None, False


def extract_clock_time(raw_text: str) -> Optional[Tuple[int, int]]:
    """
    Extracts explicit hour and minute from strings like:
    '4pm', '4:30 pm', '9 baje', '10am', '7 gantege', '3:30pm', 'सात बजे', 'ಏಳು ಗಂಟೆಗೆ'
    """
    text = raw_text.lower().strip()

    # Standard 12-hour or 24-hour time e.g. "4:30 pm", "4pm", "11am", "16:00"
    m = re.search(r"(\b\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", text)
    if m:
        hr = int(m.group(1))
        minute = int(m.group(2)) if m.group(2) else 0
        ampm = m.group(3)
        if ampm == "pm" and hr < 12:
            hr += 12
        elif ampm == "am" and hr == 12:
            hr = 0
        return hr, minute

    # Hindi/Kannada baje/gante patterns e.g. "9 baje", "7 gantege", "6 baje"
    m_indic = re.search(r"(\b\d{1,2})(?::(\d{2}))?\s*(?:baje|gante|gantege|bje)", text)
    if m_indic:
        hr = int(m_indic.group(1))
        minute = int(m_indic.group(2)) if m_indic.group(2) else 0
        # If shaam/sanje/raat/rathri/dopahar context exists, convert to 24h
        if any(w in text for w in ["shaam", "sanje", "raat", "rathri", "dopahar", "evening", "night"]):
            if hr < 12:
                hr += 12
        return hr, minute

    # Devanagari Hindi numerals or words e.g. 'सात बजे', 'नौ बजे'
    hindi_words = {
        "एक": 1, "दो": 2, "तीन": 3, "चार": 4, "पांच": 5, "छह": 6,
        "सात": 7, "आठ": 8, "नौ": 9, "दस": 10, "ग्यारह": 11, "बारह": 12
    }
    for word, val in hindi_words.items():
        if f"{word} बजे" in text:
            if any(w in text for w in ["शाम", "रात", "दोपहर"]):
                if val < 12:
                    val += 12
            return val, 0

    # Kannada numerals words e.g. 'ಐದು ಗಂಟೆಗೆ' (5), 'ಏಳು ಗಂಟೆಗೆ' (7)
    kn_words = {
        "ಒಂದು": 1, "ಎರಡು": 2, "ಮೂರು": 3, "ನಾಲ್ಕು": 4, "ಐದು": 5,
        "ಆರು": 6, "ಏಳು": 7, "ಎಂಟು": 8, "ಒಂಬತ್ತು": 9, "ಹತ್ತು": 10
    }
    for word, val in kn_words.items():
        if f"{word} ಗಂಟೆ" in text:
            if any(w in text for w in ["ಸಂಜೆ", "ರಾತ್ರಿ", "ಮಧ್ಯಾಹ್ನ"]):
                if val < 12:
                    val += 12
            return val, 0

    return None


def resolve_due_date(
    raw_expression: Optional[str],
    sentence_context: str,
    reference_now: datetime
) -> Tuple[Optional[str], bool]:
    """
    Deterministically computes ISO 8601 string and ambiguity flag for a raw due string.
    Does NOT use LLM for arithmetic.
    """
    if not raw_expression or not raw_expression.strip():
        return None, False

    raw_clean = raw_expression.strip().lower()
    sentence_clean = sentence_context.lower()

    # 1. Determine day offset
    day_offset = None
    is_ambiguous = False

    relative = _relative_day_offset(raw_clean, reference_now)
    if relative is not None:
        day_offset = relative

    # Check Hindi "kal" / "कल"
    elif "kal" in raw_clean or "कल" in raw_clean:
        direction, amb = disambiguate_hindi_kal(raw_clean, sentence_clean)
        if direction == "yesterday":
            day_offset = -1
            is_ambiguous = False
        elif direction == "tomorrow":
            day_offset = 1
            is_ambiguous = False
        else:
            is_ambiguous = amb
            # Default to tomorrow if not specified, but keep ambiguous=True
            day_offset = 1

    # Check Kannada "naale" / "ನಾಳೆ"
    elif any(t in raw_clean for t in TOMORROW_TOKENS):
        day_offset = 1
        is_ambiguous = False

    # Check Kannada "ivattu" / "ee dina" / Today
    elif any(t in raw_clean for t in TODAY_TOKENS) or "today" in raw_clean or "tonight" in raw_clean:
        day_offset = 0
        is_ambiguous = False

    # Check Yesterday
    elif any(t in raw_clean for t in YESTERDAY_TOKENS) or "yesterday" in raw_clean:
        day_offset = -1
        is_ambiguous = False

    # If day offset not explicitly stated in raw, check if sentence mentions today/tomorrow
    if day_offset is None:
        relative = _relative_day_offset(sentence_clean, reference_now)
        if relative is not None:
            day_offset = relative
        elif any(t in sentence_clean for t in TOMORROW_TOKENS) or "tomorrow" in sentence_clean:
            day_offset = 1
        elif any(t in sentence_clean for t in TODAY_TOKENS) or "today" in sentence_clean:
            day_offset = 0
        else:
            # Default to same day if only time is given ("at 4pm")
            time_part = extract_clock_time(raw_clean)
            if time_part:
                day_offset = 0
            else:
                is_ambiguous = True

    if day_offset is None:
        return None, is_ambiguous

    # Compute target date
    target_date = (reference_now + timedelta(days=day_offset)).date()

    # 2. Determine time of day
    clock_time = extract_clock_time(raw_clean) or extract_clock_time(sentence_clean)
    if clock_time:
        hr, mn = clock_time
        target_dt = datetime.combine(target_date, time(hour=hr, minute=mn), tzinfo=reference_now.tzinfo)
    else:
        # Default bucket times if approximate
        if any(w in raw_clean or w in sentence_clean for w in ["subah", "belagge", "morning"]):
            target_dt = datetime.combine(target_date, time(hour=9, minute=0), tzinfo=reference_now.tzinfo)
        elif any(w in raw_clean or w in sentence_clean for w in ["shaam", "sanje", "evening"]):
            target_dt = datetime.combine(target_date, time(hour=18, minute=0), tzinfo=reference_now.tzinfo)
        elif any(w in raw_clean or w in sentence_clean for w in ["raat", "rathri", "night"]):
            target_dt = datetime.combine(target_date, time(hour=21, minute=0), tzinfo=reference_now.tzinfo)
        elif any(w in raw_clean or w in sentence_clean for w in ["dopahar", "afternoon", "lunch"]):
            target_dt = datetime.combine(target_date, time(hour=14, minute=0), tzinfo=reference_now.tzinfo)
        else:
            # EOD default for commitments with date but no time
            target_dt = datetime.combine(target_date, time(hour=23, minute=59), tzinfo=reference_now.tzinfo)

    return target_dt.isoformat(), is_ambiguous
