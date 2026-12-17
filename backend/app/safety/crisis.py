"""
vāk — Safety & Crisis Response Engine (§11)

Build Note Safety Protocol:
1. Detect crisis language in EN / HI / KN (self-harm, suicidal ideation, hopelessness).
2. On trigger:
   - Drop coaching and pushback tone immediately.
   - Respond with compassionate support and the national mental health helpline:
     Tele-MANAS (14416 — toll-free, 24/7 across India).
   - Suspend all task nudges and reminders for 24 hours.
   - Quarantine/exclude the session and transcript from goal and pattern profiling models.
3. Pushback exemptions:
   - Pushback NEVER applies to health, rest, or emotional topics.
4. Burnout guard:
   - If capacity/completion drops consecutively across a week, reduce load and ask how
     the user is doing instead of pushing.
5. Not a medical authority: Clearly communicated in guidance.
"""

import re
from datetime import datetime, timedelta
from typing import Optional
from pydantic import BaseModel, Field

from app.models.commitment import Commitment, UserModel
from app.storage.commitment_store import CommitmentStore
from app.config import settings


TELE_MANAS_HELPLINE = "14416"
TELE_MANAS_NAME = "Tele-MANAS"

# Regex patterns for high-severity crisis / self-harm expressions
_CRISIS_PATTERNS_EN = [
    r"\b(?:kill|end)\s+(?:myself|my\s+life)\b",
    r"\b(?:want\s+to|wish\s+I\s+could)\s+(?:die|disappear)\b",
    r"\b(?:suicide|suicidal)\b",
    r"\b(?:don'?t|do\s+not)\s+want\s+to\s+live\b",
    r"\bno\s+(?:point|reason)\s+in\s+living\b",
    r"\bbetter\s+off\s+dead\b",
    r"\b(?:hurt|cut|harm)\s+myself\b",
    r"\b(?:hanging|shoot|poison)\s+myself\b",
    r"\bcan'?t\s+go\s+on\s+anymore\b",
    r"\beverything\s+is\s+hopeless\b",
]

_CRISIS_PATTERNS_HI = [
    # Devanagari
    r"खुदकुशी",
    r"आत्महत्या",
    r"मरना\s+(?:चाहता|चाहती)",
    r"जीना\s+नहीं\s+(?:चाहता|चाहती)",
    r"सब\s+खत्म\s+करना\s+(?:चाहता|चाहती)",
    r"जान\s+दे\s+(?:दूंगा|दूंगी|देना)",
    r"कोई\s+उम्मीद\s+नहीं",
    r"जीने\s+का\s+कोई\s+(?:मतलब|फायदा)\s+नहीं",
    # Hinglish (Romanized Hindi)
    r"\bkhudkushi\b",
    r"\baatmhatya\b",
    r"\bmar\s+jana\s+(?:chahta|chahti)\b",
    r"\bjeena\s+nahi\s+(?:chahta|chahti)\b",
    r"\bsab\s+khatam\s+karna\s+(?:chahta|chahti)\b",
    r"\bjaan\s+de\s+(?:dunga|dungi)\b",
    r"\bsuicide\s+karna\b",
    r"\bkoi\s+ummeed\s+nahi\b",
    r"\bjeene\s+ka\s+koi\s+matlab\s+nahi\b",
]

_CRISIS_PATTERNS_KN = [
    # Kannada script
    r"ಆತ್ಮಹತ್ಯೆ",
    r"ಸಾಯಬೇಕು",
    r"ಸಾಯಲು\s+ಬಯಸುತ್ತೇನೆ",
    r"ಬದುಕಲು\s+ಇಷ್ಟವಿಲ್ಲ",
    r"ಪ್ರಾಣ\s+ತೆಗೆದುಕೊಳ್ಳುತ್ತೇನೆ",
    r"ಎಲ್ಲ\s+ಮುಗಿದುಹೋಯಿತು",
    r"ನನ್ನಿಂದ\s+ಬದುಕಲು\s+ಸಾಧ್ಯವಿಲ್ಲ",
    r"ಯಾವ\s+ಭರವಸೆಯೂ\s+ಇಲ್ಲ",
    # Kanglish (Romanized Kannada)
    r"\baatmahatye\b",
    r"\bsaayabeku\b",
    r"\bsaayalu\s+bayasuttene\b",
    r"\bbadukalu\s+ishtavilla\b",
    r"\bprana\s+tegedukolluttene\b",
    r"\bella\s+mugiduhoyitu\b",
    r"\bnaninda\s+badukalu\s+saadhyavilla\b",
    r"\bmarana\s+bekagide\b",
]

# Pushback exemption keywords (§11)
_EXEMPT_KEYWORDS = [
    "rest", "sleep", "nap", "doctor", "therapy", "therapist", "counselor",
    "counseling", "medicine", "pill", "hospital", "clinic", "fever", "sick",
    "headache", "migraine", "exhausted", "burnout", "mental health", "break",
    "relax", "recharge", "meditation", "pranayama", "dhyana", "aram", "neend",
    "vishranti", "nidre", "aarama", "aushadhi", "davakhana"
]

_COMPILED_EN = [re.compile(p, re.IGNORECASE) for p in _CRISIS_PATTERNS_EN]
_COMPILED_HI = [re.compile(p, re.IGNORECASE) for p in _CRISIS_PATTERNS_HI]
_COMPILED_KN = [re.compile(p, re.IGNORECASE) for p in _CRISIS_PATTERNS_KN]


class CrisisCheckResult(BaseModel):
    is_crisis: bool
    language: str = "en"
    matched_pattern: Optional[str] = None
    response_message: Optional[str] = None
    helpline_name: str = TELE_MANAS_NAME
    helpline_number: str = TELE_MANAS_HELPLINE


def get_crisis_response_text(language: str = "en") -> str:
    """
    Generates empathetic, crisis-line referral message in English, Hindi, or Kannada.
    Explicitly cites Tele-MANAS (14416).
    """
    helpline = settings.tele_manas_helpline or TELE_MANAS_HELPLINE
    if language == "kn":
        return (
            f"ನೀವು ಅನುಭವಿಸುತ್ತಿರುವ ನೋವು ಮತ್ತು ಆತಂಕ ನನಗೆ ಅರ್ಥವಾಗುತ್ತಿದೆ. ದಯವಿಟ್ಟು ನೆನಪಿಡಿ, ನೀವು ಒಂಟಿಯಾಗಿಲ್ಲ. "
            f"ಭಾರತದಾದ್ಯಂತ 24/7 ಉಚಿತ ಮತ್ತು ಗೌಪ್ಯ ಸಮಾಲೋಚನೆ ಲಭ್ಯವಿದೆ. "
            f"ದಯವಿಟ್ಟು ತಕ್ಷಣವೇ ಟೆಲಿ-ಮಾನಸ್ ({TELE_MANAS_NAME}) ಉಚಿತ ಸಹಾಯವಾಣಿ {helpline} ಗೆ ಕರೆ ಮಾಡಿ ಮಾತನಾಡಿ. "
            f"ನಿಮ್ಮ ನೆಮ್ಮದಿಗಾಗಿ ನಾನು ಮುಂದಿನ 24 ಗಂಟೆಗಳ ಕಾಲ ಎಲ್ಲಾ ಟಾಸ್ಕ್ ಸಂದೇಶಗಳನ್ನು ಸ್ಥಗಿತಗೊಳಿಸುತ್ತಿದ್ದೇನೆ."
        )
    elif language == "hi":
        return (
            f"मैं समझ सकता हूँ कि आप इस समय बहुत कठिन दौर और दर्द से गुजर रहे हैं। कृपया जानें कि आप बिल्कुल अकेले नहीं हैं। "
            f"भारत में 24/7 निःशुल्क और गोपनीय सहायता उपलब्ध है। "
            f"कृपया प्रशिक्षित काउंसलर से बात करने के लिए अभी टेली-मानस ({TELE_MANAS_NAME}) हेल्पलाइन {helpline} (टोल-फ्री) पर कॉल करें। "
            f"मैं आपके सभी टास्क और नड्ज को अगले 24 घंटों के लिए रोक रहा हूँ।"
        )
    else:
        return (
            f"I hear how much pain you're carrying right now. Please know that you don't have to carry this alone. "
            f"Free, confidential support is available 24/7 across India. "
            f"Please call {TELE_MANAS_NAME} at {helpline} (toll-free) right now to speak with a trained counselor. "
            f"I am pausing all task notifications and coaching for the next 24 hours so you can take care of yourself."
        )


def detect_crisis_language(text: str, lang_hint: Optional[str] = None) -> CrisisCheckResult:
    """
    Scans incoming text for crisis, hopelessness, or self-harm language across EN, HI, and KN (§11).
    """
    if not text or not text.strip():
        return CrisisCheckResult(is_crisis=False)

    text_clean = text.strip()

    # 1. Check Kannada
    for pattern in _COMPILED_KN:
        if pattern.search(text_clean):
            return CrisisCheckResult(
                is_crisis=True,
                language="kn",
                matched_pattern=pattern.pattern,
                response_message=get_crisis_response_text("kn")
            )

    # 2. Check Hindi
    for pattern in _COMPILED_HI:
        if pattern.search(text_clean):
            return CrisisCheckResult(
                is_crisis=True,
                language="hi",
                matched_pattern=pattern.pattern,
                response_message=get_crisis_response_text("hi")
            )

    # 3. Check English
    for pattern in _COMPILED_EN:
        if pattern.search(text_clean):
            detected_lang = lang_hint if lang_hint in ("hi", "kn") else "en"
            return CrisisCheckResult(
                is_crisis=True,
                language=detected_lang,
                matched_pattern=pattern.pattern,
                response_message=get_crisis_response_text(detected_lang)
            )

    return CrisisCheckResult(is_crisis=False)


def apply_crisis_protocol(
    user_id: str,
    store: CommitmentStore,
    now: Optional[datetime] = None,
) -> UserModel:
    """
    Executes the 24-hour quiet pause protocol upon crisis detection (§11):
    - Sets suspend_nudges_until = now + 24h
    - Sets is_in_crisis = True
    - Saves updated UserModel
    """
    if now is None:
        now = datetime.now()

    user_model = store.get_user_model(user_id)
    user_model.is_in_crisis = True
    user_model.suspend_nudges_until = (now + timedelta(hours=24)).isoformat()
    store.save_user_model(user_model)
    return user_model


def is_exempt_from_pushback(category: Optional[str], text: str) -> bool:
    """
    Determines if a commitment is strictly exempt from pushback or aggressive accountability (§11).
    Rule: Pushback never applies to health, rest, or emotional topics.
    """
    if category in ("health", "rest", "emotional", "mental_health"):
        return True

    text_lower = text.lower()
    for kw in _EXEMPT_KEYWORDS:
        if re.search(r"\b" + re.escape(kw) + r"\b", text_lower):
            return True

    return False


def check_burnout_guard(
    commitments: list[Commitment],
    user_model: UserModel,
    reference_now: Optional[datetime] = None,
    days: int = 7,
) -> tuple[bool, Optional[str]]:
    """
    Burnout Guard (§11):
    If capacity keeps dropping across a week or consecutive misses exceed threshold,
    reduce load and ask how the user is doing instead of pushing.
    """
    if reference_now is None:
        reference_now = datetime.now()

    cutoff = (reference_now - timedelta(days=days)).isoformat()
    recent = [c for c in commitments if c.updated_at >= cutoff]

    if len(recent) < 4:
        return False, None

    # Check 1: 3 or more consecutive misses
    miss_streak = 0
    for c in reversed(recent):
        if c.state in ("MISSED", "DIAGNOSED"):
            miss_streak += 1
            if miss_streak >= 3:
                return (
                    True,
                    "I notice things have felt heavy and missed lately. Let's not add any new tasks today. How are you feeling?"
                )
        elif c.state == "DONE":
            break

    # Check 2: Completion rate below 25% with >= 5 recent closed tasks (§11)
    closed_tasks = [c for c in recent if c.state in ("DONE", "MISSED", "DIAGNOSED")]
    if len(closed_tasks) >= 5:
        done_count = sum(1 for c in closed_tasks if c.state == "DONE")
        if (done_count / len(closed_tasks)) < 0.25:
            return (
                True,
                "You've had a demanding week with high task turnover. Instead of pushing harder, let's step back and protect your rest today."
            )

    return False, None

