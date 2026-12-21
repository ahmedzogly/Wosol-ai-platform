"""
backend/rag/arabic_normalize.py  ·  Agent 03
============================================
تطبيع عربي "مُحافِظ" (conservative) للفهرسة والبحث — لا يُفسد الأرقام ولا مواد القانون.

القاعدة الحاكمة:
  • نُطبّع **للبحث فقط** (content_norm) ونُبقي النص الأصلي (content) كما هو للعرض/الاستشهاد.
  • الأرقام: تُوحَّد الأرقام العربية-الهندية (٠١٢) والفارسية (۰۱۲) إلى ASCII **دائماً**
    لأن الرقم القومي والمبالغ تُقارن حرفياً.
  • التواريخ الهجرية/الميلادية والعملات لا تُمس.
  • لا حذف لأي حرف يمكن أن يغيّر معنى مادة قانونية.

التطبيع يشمل:
  1) إزالة التشكيل والتطويل (tatweel)
  2) توحيد الألف: أ إ آ ٱ → ا
  3) توحيد الياء: ى → ي   |   توحيد التاء المربوطة في نهاية الكلمة: ة → ه (بحثاً فقط)
  4) توحيد الهمزة على الواو/الياء المستقلة: ؤ → و ، ئ → ي
  5) إزالة علامات الترقيم المتكررة والمسافات الزائدة
  6) عزل الاتجاه (bidi isolation) للجداول المختلطة بدل قلب الأرقام
"""
from __future__ import annotations

import re
import unicodedata

# ---------------------------------------------------------------- خرائط
_DIACRITICS = re.compile(r"[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED\u0640]")
_ARABIC_INDIC = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
_PERSIAN = str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789")
_ALEF = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ٲ": "ا", "ٳ": "ا"})
_HAMZA = str.maketrans({"ؤ": "و", "ئ": "ي", "ء": ""})
_YA = str.maketrans({"ى": "ي", "ی": "ي"})
_COMBINING = re.compile(r"[\u064B-\u0652\u0670]")
_TATWEEL = "\u0640"

# إشارات حدود كلمات عربية تُستخدم في البحث بدون تجزئة خاطئة
_AR_LETTER = r"\u0621-\u063A\u0641-\u064A"
_WORD = re.compile(rf"[{_AR_LETTER}0-9A-Za-z]+")
_MULTI_SPACE = re.compile(r"[ \t\u00A0]+")
_PUNCT_RUN = re.compile(r"([،؛:,.!?؟])\1+")
# محارف التحكم غير الطباعية (0x00-0x08, 0x0B, 0x0C, 0x0E-0x1F, 0x7F-0x9F) مع الإبقاء على \t و\n و\r.
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")

# أرقام المواد القانونية: "المادة 12" / "مادة (12)" / "البند 3/4"
ARTICLE_RE = re.compile(
    r"(المادة|مادة|البند|الفقرة)\s*[\(\[]?\s*([0-9\u0660-\u0669\u06F0-\u06F9]{1,4}(?:\s*[/\-]\s*[0-9\u0660-\u0669\u06F0-\u06F9]{1,4})?)"
)

# كلمات وقف عربية (تُستخدم في البحث النصي/BM25)
ARABIC_STOPWORDS = frozenset(
    """من في على إلى عن مع هذا هذه ذلك تلك التي الذي الذين اللاتي هو هي هم هن أنا نحن
    كان كانت يكون تكون قد لقد ثم أو و لكن بل إن أن لا لم لن ما ماذا كيف متى أين هل
    كما بين بعد قبل كل بعض غير حيث إذا حتى عند لدى نحو دون سوى""".split()
)


def to_ascii_digits(text: str) -> str:
    """توحيد كل الأرقام إلى ASCII — إلزامي للمقارنة المالية والقانونية."""
    return text.translate(_ARABIC_INDIC).translate(_PERSIAN)


def strip_control_chars(text: str) -> str:
    """يحذف محارف التحكم غير الطباعية (بما فيها 0x00 و0x7F) مع الحفاظ على \\n و\\t."""
    if not text:
        return ""
    return _CONTROL_CHARS_RE.sub("", text)


def embedding_text(text: str) -> str:
    """تنظيف خفيف للنص قبل التضمين العصبي متعدد اللغات دون تجذير يفسد المعنى.

    التجذير الخفيف (index_text) مخصّص لفهرسة tsvector/BM25 فقط.
    """
    if not text:
        return ""
    return _MULTI_SPACE.sub(" ", strip_control_chars(text)).strip()


def strip_diacritics(text: str) -> str:
    return _DIACRITICS.sub("", text).replace(_TATWEEL, "")


def normalize_arabic(text: str) -> str:
    """التطبيع الكامل للبحث. الناتج ليس للعرض."""
    if not text:
        return ""
    # NFKC يوصل الحروف المركّبة ويوحّد أشكال العرض (Presentations Forms)
    text = unicodedata.normalize("NFKC", text)
    text = strip_diacritics(text)
    text = to_ascii_digits(text)
    text = text.translate(_ALEF).translate(_YA).translate(_HAMZA)
    # التاء المربوطة → هاء في نهاية الكلمة فقط (بيت → بيت، لا نكسر "مادة")
    text = re.sub(r"ة(?=\s|$|[^\u0621-\u064A])", "ه", text)
    text = _PUNCT_RUN.sub(r"\1", text)
    text = _MULTI_SPACE.sub(" ", text).strip()
    return text


def normalize_digits_for_match(text: str) -> str:
    """للمطابقة الرقمية فقط: يحذف فواصل الآلاف (12,500,000 → 12500000) ويوحّد الأرقام.

    ⚠️ لا يُستخدم للعرض ولا يُخزَّن: يُستعمل في تقييم Golden Set ومقارنة المبالغ.
    """
    return re.sub(r"(?<=\d),(?=\d{3}\b)", "", to_ascii_digits(text))


_QUERY_STOPWORDS = ARABIC_STOPWORDS | frozenset(
    """ال كم خلال خالل وفقا بحسب حول الي
    what which who when where why how does did do have has had is are was were
    the and or for with from that this in on at of to by as an be""".split()
)


def normalize_query(query: str) -> str:
    """نفس التطبيع + إزالة كلمات الوقف والاستفهام (للبحث النصي فقط)."""
    norm = normalize_arabic(query)
    tokens: list[str] = []
    for raw_tok in _WORD.findall(norm):
        low = raw_tok.casefold()
        if low in _QUERY_STOPWORDS:
            continue
        stemmed = light_stem(low)
        if stemmed in _QUERY_STOPWORDS:
            continue
        tokens.append(stemmed)
    return " ".join(tokens) if tokens else norm


_PREFIXES = ("وال", "بال", "كال", "فال", "ال")
_SUFFIXES = ("ات", "ون", "ين", "ها", "هم", "نا", "ه", "ي")


def light_stem(token: str) -> str:
    """تجذير خفيف (بلا مطورات): يوحّد "الإجازات/إجازة/إجازةٍ" لتصبح قريبة من "اجاز".

    آمن: لا يُطبَّق إلا على كلمات عربية بطول > 3 حتى لا نكسر الأرقام أو الاختصارات.
    """
    if len(token) <= 3 or not re.fullmatch(r"[\u0621-\u064A]+", token):
        return token
    for pre in _PREFIXES:
        if token.startswith(pre) and len(token) - len(pre) >= 3:
            token = token[len(pre):]
            break
    for suf in _SUFFIXES:
        if token.endswith(suf) and len(token) - len(suf) >= 3:
            token = token[: -len(suf)]
            break
    return token


def index_text(text: str) -> str:
    """الشكل الذي يُفهرَس ويُضمَّن ويُبحَث به (تطبيع + تجذير خفيف)."""
    return " ".join(light_stem(t) for t in _WORD.findall(normalize_arabic(text)))


def tokenize(text: str) -> list[str]:
    """تجزئة بسيطة معقولة للعربية (بلا جذور مُفرطة — نتركها للـ sparse encoder)."""
    return [t for t in (light_stem(w) for w in _WORD.findall(normalize_arabic(text)))
            if t not in ARABIC_STOPWORDS]


def extract_article_refs(text: str) -> list[tuple[str, str]]:
    """يستخرج مراجع المواد: [('المادة','12'), ('البند','3/4')] — تُستخدم للحفاظ على البنية."""
    return [(m.group(1), re.sub(r"\s+", "", to_ascii_digits(m.group(2)))) for m in ARTICLE_RE.finditer(text)]


# ------------------------------------------------------------------ bidi
_LTR_RUN = re.compile(r"([A-Za-z0-9@._%+\-/]{2,}(?:\s+[A-Za-z0-9@._%+\-/]{2,})*)")
_BIDI_ISOLATE_START = "\u2066"   # LRI
_BIDI_ISOLATE_END = "\u2069"     # PDI
_RLM = "\u200F"


def isolate_bidi(text: str) -> str:
    """يُغلّف المقاطع اللاتينية/الأرقام في جُزُر LTR داخل نص عربي.

    الهدف: منع قلب "SAR 12,500" أو "ID 29001011234567" عند العرض بخط RTL،
    **دون** تغيير ترتيب الأرقام نفسها.
    """
    if not text:
        return ""
    return _LTR_RUN.sub(lambda m: f"{_BIDI_ISOLATE_START}{m.group(1)}{_BIDI_ISOLATE_END}", text)


def strip_bidi_isolation(text: str) -> str:
    return text.replace(_BIDI_ISOLATE_START, "").replace(_BIDI_ISOLATE_END, "").replace(_RLM, "")


def display_text(text: str) -> str:
    """للعرض في الواجهة: يعزل الاتجاه ويُبقي كل شيء آخر كما هو."""
    return isolate_bidi(text)
