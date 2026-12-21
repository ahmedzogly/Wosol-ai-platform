"""
backend/verification/number_gate.py  ·  Agent 04 (WP-5 / AC-P2-07)
================================================================
حاجز البث المحكوم بالأرقام (Number-Gated Streaming).

المبدأ:
  • تمرّ المقاطع النصية غير الرقمية (العربية وغيرها) فوراً بزمن كمون شبه صفري.
  • عند رصد بداية رقم (لاتيني 0-9، عربي-هندي ٠-٩، أو فارسي ۰-۹) أو قوس مرجع `[`
    تُحجز نافذة صغيرة مؤقتة حتى يكتمل الرقم والوحدة المجاورة.
  • يُطبَّع الرقم للمطابقة فقط (عبر قواعد `NumericVerifier`) بينما يُعرض النص الأصلي كما ورد.
  • إن طابق الرقم المرجع: يُدفع النطاق المحجوز فوراً.
  • إن لم يطابق المرجع: تُرفع `StreamNumberViolation` فوراً قبل إرسال أي حرف من الرقم.
"""
from __future__ import annotations

import re
from decimal import Decimal
from typing import Iterable

from .numeric_verifier import (
    CITATION_REF_RE,
    DATE_RE,
    DOC_REF_RE,
    PHONE_LIKE,
    TIME_RE,
    NumericToken,
    NumericVerifier,
)

_DIGIT_CHARS = frozenset("0123456789٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹")
_NUM_CONT_CHARS = _DIGIT_CHARS | frozenset(".,٬٫،:%٪/-+")
_UNIT_PREFIX_CHARS = frozenset("%٪بفجرديEUS\u00a0\u202f \t")
_UNIT_STARTS = (
    "%", "٪", "بالمئة", "في المئة", "في  المئة",
    "ج.م", "ج. م", "ج م", "جنيه", "جنيهاً", "جنيهات",
    "EGP", "ريال", "SAR", "دولار", "USD", "يورو", "EUR",
)
_SIGN_CHARS = frozenset("+-\u2212\ufe63\uff0d")
_TRAILING_PUNCT = frozenset(".,،؛:!?()»«\"'")
_MAX_BRACKET_BUFFER = 32
_MAX_UNIT_LOOKAHEAD = 14
_LINE_MARKER_PREFIX_RE = re.compile(r"^[ \t]*(?:#{1,6}(?:[ \t]+\*{0,2})?|\*{0,2})$")
_PLAIN_LINE_PREFIX_RE = re.compile(r"^[ \t]*(?:#{1,6}[ \t]+)?$")
_BOLD_LINE_PREFIX_RE = re.compile(r"^[ \t]*(?:#{1,6}[ \t]+)?\*\*$")


class StreamNumberViolation(RuntimeError):
    code = "NUMERIC_VERIFICATION_FAILED"

    def __init__(self, message: str, *, token: str, violations: list[NumericToken] | None = None) -> None:
        super().__init__(message)
        self.token = token
        self.violations = violations or []


class NumberGateStream:
    """بوابة بث حتمية تحجز الرموز الرقمية وتتحقق منها قبل تسليمها للمستخدم."""

    def __init__(
        self,
        *,
        verifier: NumericVerifier | None = None,
        tool_outputs: Iterable[str] = (),
        retrieved_chunks: Iterable[str] = (),
    ) -> None:
        self.verifier = verifier or NumericVerifier()
        tool_list = list(tool_outputs)
        chunk_list = list(retrieved_chunks)
        self._allowed: set[tuple[Decimal, str | None]] = (
            self.verifier.allowed_set(tool_list, wildcard=True)
            | self.verifier.allowed_set(chunk_list, wildcard=False)
        )
        self._allowed_versions: set[str] = self.verifier.allowed_versions([*tool_list, *chunk_list])
        self._buf = ""
        self._mode: str | None = None   # None | "num" | "num_space" | "ord_after_paren" | "ord_after_bold" | "bracket" | "sign"
        self._line_prefix: str | None = ""
        self._bold_close_stars = 0
        self._prev_tail = ""
        self._emitted_parts: list[str] = []

    @property
    def emitted_text(self) -> str:
        return "".join(self._emitted_parts)

    def push(self, chunk: str) -> str:
        """يدخل مقطعاً نصياً ويعيد الجزء الآمن المصرّح ببثّه فوراً."""
        if not chunk:
            return ""
        out: list[str] = []
        i = 0
        n = len(chunk)
        while i < n:
            ch = chunk[i]
            if self._mode is None:
                if ch == "[":
                    self._mode = "bracket"
                    self._buf = ch
                elif ch in _SIGN_CHARS and (not self._prev_tail or self._prev_tail[-1] in " \t\n(«\"':،,|"):
                    self._mode = "sign"
                    self._buf = ch
                elif ch in _DIGIT_CHARS:
                    self._mode = "num"
                    self._buf = ch
                else:
                    self._emit(ch, out)
                i += 1
            elif self._mode == "sign":
                if ch in _DIGIT_CHARS:
                    self._mode = "num"
                    self._buf += ch
                    i += 1
                else:
                    self._emit(self._buf, out)
                    self._buf = ""
                    self._mode = None
                    # Re-process current char in normal mode
            elif self._mode == "bracket":
                self._buf += ch
                i += 1
                if ch == "]":
                    norm = self.verifier.normalize_digits(self._buf)
                    if CITATION_REF_RE.fullmatch(norm):
                        self._emit(self._buf, out)
                        self._buf = ""
                        self._mode = None
                    else:
                        # Not a simple citation reference; verify inner content before emitting.
                        self._verify_and_emit(self._buf, out)
                        self._buf = ""
                        self._mode = None
                elif len(self._buf) > _MAX_BRACKET_BUFFER or ch == "\n":
                    self._verify_and_emit(self._buf, out)
                    self._buf = ""
                    self._mode = None
            elif self._mode == "num":
                if ch == ")" and self._line_prefix is not None:
                    norm_cur = self.verifier.normalize_digits(self._buf)
                    if re.fullmatch(r"\d{1,2}", norm_cur) and Decimal(norm_cur) < 20:
                        if self._is_plain_line_prefix():
                            self._buf += ch
                            self._mode = "ord_after_paren"
                            i += 1
                            continue
                        if self._is_bold_line_prefix():
                            self._buf += ch
                            self._bold_close_stars = 0
                            self._mode = "ord_after_bold"
                            i += 1
                            continue
                if ch in _NUM_CONT_CHARS:
                    self._buf += ch
                    i += 1
                elif ch in " \t\u00a0\u202f":
                    self._mode = "num_space"
                    self._buf += ch
                    i += 1
                elif ch in "\r\n":
                    self._verify_and_emit(self._buf, out, followed_by_ws=True)
                    self._buf = ""
                    self._mode = None
                    self._emit(ch, out)
                    i += 1
                elif ch == "*" and self._is_bold_line_prefix():
                    norm_cur = self.verifier.normalize_digits(self._buf)
                    if re.fullmatch(r"\d{1,2}[.)\-،]", norm_cur) and Decimal(norm_cur[:-1]) < 20:
                        self._buf += ch
                        self._bold_close_stars = 1
                        self._mode = "ord_after_bold"
                        i += 1
                        continue
                    self._verify_and_emit(self._buf, out)
                    self._buf = ""
                    self._mode = None
                elif ch in ("%", "٪"):
                    self._buf += ch
                    i += 1
                    self._verify_and_emit(self._buf, out)
                    self._buf = ""
                    self._mode = None
                else:
                    self._verify_and_emit(self._buf, out)
                    self._buf = ""
                    self._mode = None
                    # Re-process current char in normal mode
            elif self._mode == "ord_after_bold":
                if ch == "*" and self._bold_close_stars < 2:
                    self._buf += ch
                    self._bold_close_stars += 1
                    i += 1
                elif self._bold_close_stars == 2 and ch in " \t\u00a0\u202f\r\n":
                    self._emit(self._buf, out)
                    self._buf = ""
                    self._bold_close_stars = 0
                    self._mode = None
                    self._emit(ch, out)
                    i += 1
                else:
                    # Not a valid "**1.** " line-start marker; verify strictly.
                    self._verify_and_emit(self._buf, out, followed_by_ws=False)
                    self._buf = ""
                    self._bold_close_stars = 0
                    self._mode = None
                    # Re-process current char in normal mode
            elif self._mode == "ord_after_paren":
                if ch in " \t\u00a0\u202f\r\n":
                    self._emit(self._buf, out)
                    self._buf = ""
                    self._mode = None
                    self._emit(ch, out)
                    i += 1
                else:
                    self._verify_and_emit(self._buf, out, followed_by_ws=False)
                    self._buf = ""
                    self._mode = None
                    # Re-process current char in normal mode
            elif self._mode == "num_space":
                # Check if characters following whitespace can begin a recognized unit.
                ws_pos = self._first_ws_index(self._buf)
                tail = self._buf[ws_pos:].lstrip(" \t\u00a0\u202f")
                unit_word = " ".join(tail.split())
                if ch in " \t\u00a0\u202f" and unit_word in _UNIT_STARTS:
                    multi_prefix = unit_word + " "
                    if not any(u.startswith(multi_prefix) for u in _UNIT_STARTS):
                        self._verify_and_emit(self._buf, out, followed_by_ws=True)
                        self._buf = ""
                        self._mode = None
                        continue
                if ch in "\r\n":
                    if unit_word in _UNIT_STARTS:
                        self._verify_and_emit(self._buf, out, followed_by_ws=True)
                        self._buf = ""
                        self._mode = None
                    else:
                        num_part = self._buf[:ws_pos]
                        ws_and_tail = self._buf[ws_pos:]
                        self._verify_and_emit(num_part, out, followed_by_ws=True)
                        self._buf = ""
                        self._mode = None
                        for extra in ws_and_tail:
                            self._emit(extra, out)
                    self._emit(ch, out)
                    i += 1
                    continue
                candidate = tail + ch
                if self._could_be_unit_prefix(candidate) and len(candidate) <= _MAX_UNIT_LOOKAHEAD:
                    self._buf += ch
                    i += 1
                    if candidate in _UNIT_STARTS:
                        # Some units extend further (e.g. "جنيه" -> "جنيهات" / "جنيهاً").
                        if not any(u.startswith(candidate) and u != candidate for u in _UNIT_STARTS):
                            self._verify_and_emit(self._buf, out, followed_by_ws=False)
                            self._buf = ""
                            self._mode = None
                else:
                    # If the buffered word is already a complete unit (e.g. "جنيه" followed by space/punct),
                    # verify the number together with its unit to prevent unit mismatches (14% vs 14 جنيه).
                    if unit_word in _UNIT_STARTS:
                        self._verify_and_emit(self._buf, out, followed_by_ws=False)
                        self._buf = ""
                        self._mode = None
                    else:
                        num_part = self._buf[:ws_pos]
                        ws_and_tail = self._buf[ws_pos:]
                        self._verify_and_emit(num_part, out, followed_by_ws=True)
                        self._buf = ""
                        self._mode = None
                        for extra in ws_and_tail:
                            self._emit(extra, out)
                    # Re-process current char in normal mode
        return "".join(out)

    def flush(self) -> str:
        """يُفرغ أي نطاق محجوز متبقٍ عند نهاية البث بعد التحقق الصارم منه."""
        if not self._buf:
            return ""
        out: list[str] = []
        buf = self._buf
        mode = self._mode
        self._buf = ""
        self._mode = None
        if mode == "sign":
            self._emit(buf, out)
        else:
            self._verify_and_emit(buf, out)
        return "".join(out)

    # ------------------------------------------------------------ internals
    def _is_plain_line_prefix(self) -> bool:
        return self._line_prefix is not None and bool(_PLAIN_LINE_PREFIX_RE.fullmatch(self._line_prefix))

    def _is_bold_line_prefix(self) -> bool:
        return self._line_prefix is not None and bool(_BOLD_LINE_PREFIX_RE.fullmatch(self._line_prefix))

    def _emit(self, text: str, out: list[str]) -> None:
        if not text:
            return
        out.append(text)
        self._emitted_parts.append(text)
        self._prev_tail = (self._prev_tail + text)[-24:]
        if "\n" in text:
            after_nl = text.rsplit("\n", 1)[-1]
            self._line_prefix = after_nl if _LINE_MARKER_PREFIX_RE.fullmatch(after_nl) else None
        elif self._line_prefix is not None:
            candidate = self._line_prefix + text
            self._line_prefix = candidate if _LINE_MARKER_PREFIX_RE.fullmatch(candidate) else None

    def _verify_and_emit(self, raw_span: str, out: list[str], *, followed_by_ws: bool = False) -> None:
        # Preserve trailing sentence punctuation outside numeric verification.
        norm_raw = self.verifier.normalize_digits(raw_span)
        # Structural line-start list/heading marker: "1. " / "  8. " / "## 1. " / "### 3) " / "٨. " (< 20).
        if (self._is_plain_line_prefix()
                and followed_by_ws
                and re.fullmatch(r"\d{1,2}[.)\-،]", norm_raw)
                and Decimal(norm_raw[:-1]) < 20):
            self._emit(raw_span, out)
            return

        prefix_lead = ""
        body = raw_span
        # Preserve leading minus signs inside body so NumericVerifier catches sign flips (-4.9 != 4.9).
        if body and body[0] == "+":
            prefix_lead = body[0]
            body = body[1:]

        suffix_punct = ""
        while body and body[-1] in _TRAILING_PUNCT:
            # Keep decimal points only when surrounded by digits (handled by extractor).
            suffix_punct = body[-1] + suffix_punct
            body = body[:-1]

        norm_body = self.verifier.normalize_digits(body)
        # Allow grounded semantic version tokens (e.g. v0.3.1-freeze) ONLY when present verbatim in sources.
        if re.search(r"(?:^|(?<![A-Za-z0-9_\u0621-\u064A]))[vV]$", self._prev_tail):
            ver_match = re.fullmatch(r"(\d+(?:\.\d+){1,3})-?", norm_body)
            if ver_match and f"v{ver_match.group(1)}" in self._allowed_versions:
                self._emit(raw_span, out)
                return
        # Exempt document identifier fragments like DOC-LEG-2025-01.txt.
        if (re.search(r"[A-Za-z\u0621-\u064A][-_]$", self._prev_tail)
                or DOC_REF_RE.fullmatch(norm_body)
                or DATE_RE.fullmatch(norm_body)
                or TIME_RE.fullmatch(norm_body)
                or PHONE_LIKE.fullmatch(norm_body)):
            self._emit(raw_span, out)
            return

        # Strip unit fragment if incomplete lookahead did not complete a real unit.
        tokens = self.verifier.extract(norm_body)
        if not tokens:
            self._emit(raw_span, out)
            return

        violations: list[NumericToken] = []
        for tok in tokens:
            if self.verifier._is_allowed(tok.value, tok.unit, self._allowed):
                continue
            violations.append(tok)

        if violations:
            bad = body.strip() or raw_span.strip()
            raise StreamNumberViolation(
                "أُوقف البث فوراً عند اكتشاف رقم غير مسند إلى المستندات المتاحة.",
                token=bad,
                violations=violations,
            )
        self._emit(prefix_lead + body + suffix_punct, out)

    @staticmethod
    def _first_ws_index(text: str) -> int:
        for idx, ch in enumerate(text):
            if ch in " \t\u00a0\u202f":
                return idx
        return len(text)

    @staticmethod
    def _could_be_unit_prefix(candidate: str) -> bool:
        if not candidate:
            return True
        if candidate[0] not in _UNIT_PREFIX_CHARS:
            return False
        stripped = " ".join(candidate.split())
        return any(unit.startswith(stripped) for unit in _UNIT_STARTS)
