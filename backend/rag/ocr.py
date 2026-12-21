"""
backend/rag/ocr.py  ·  WP-6 / v1.2.0
=====================================
منفذ OCR عربي/إنجليزي قابل للتبديل (Pluggable):
  1) `LocalHttpOCRBackend`: خدمة GPU محلية (PaddleOCR / Falcon-OCR) عبر `OCR_LOCAL_URL`.
  2) `GatewayVisionOCRBackend`: مسار `vision_ocr` عبر `SovereignModelGateway` (مع سيادة Fail-Closed).
  3) `LocalTesseractOCRBackend`: محرك CPU محلي سيادي 100% (`tesseract-ocr` `ara+eng`)
     يعمل أوفلاين بالكامل داخل الحاوية (مناسب لوضع `sovereign-lite` بلا GPU).
  4) `CompositeOCRBackend`: يجرّب HTTP المحلي إن كان مهيّأً، ثم `vision_ocr` إن كان له مسار مفعّل،
     ثم `LocalTesseractOCRBackend` المحلي، وإلا يرفع `OCRUnavailable` (Fail-Closed).
"""
from __future__ import annotations

import base64
import io
import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

DEFAULT_MIN_CONFIDENCE = float(os.getenv("OCR_MIN_CONFIDENCE", "0.75"))
DEFAULT_OCR_MAX_PAGES = 20
DEFAULT_OCR_PAGE_TIMEOUT_S = 30.0
DEFAULT_PDF_RASTER_DPI = 220
_MAX_IMAGE_PIXELS = 40_000_000
_MAX_PREPROC_SIDE = 2600
_UPSCALE_MIN_HEIGHT = 180
_UPSCALE_MAX_WIDTH = 1400


def ocr_max_pages() -> int:
    try:
        val = int(os.getenv("OCR_MAX_PAGES", str(DEFAULT_OCR_MAX_PAGES)))
    except ValueError:
        val = DEFAULT_OCR_MAX_PAGES
    return max(1, min(val, 200))


def ocr_page_timeout_s() -> float:
    try:
        val = float(os.getenv("OCR_PAGE_TIMEOUT_S", str(DEFAULT_OCR_PAGE_TIMEOUT_S)))
    except ValueError:
        val = DEFAULT_OCR_PAGE_TIMEOUT_S
    return max(1.0, min(val, 120.0))


def ocr_min_confidence() -> float:
    try:
        val = float(os.getenv("OCR_MIN_CONFIDENCE", str(DEFAULT_MIN_CONFIDENCE)))
    except ValueError:
        val = DEFAULT_MIN_CONFIDENCE
    return max(0.0, min(val, 1.0))


def detect_image_mime(image_bytes: bytes, filename: str = "") -> str:
    head = image_bytes[:16]
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"GIF87a") or head.startswith(b"GIF89a"):
        return "image/gif"
    if head.startswith(b"BM"):
        return "image/bmp"
    if head.startswith((b"II*\x00", b"MM\x00*")):
        return "image/tiff"
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return "image/webp"
    ext = os.path.splitext(filename)[1].lower()
    return {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
        ".tif": "image/tiff",
        ".tiff": "image/tiff",
        ".gif": "image/gif",
        ".bmp": "image/bmp",
    }.get(ext, "image/png")


def is_substantive_image(
    image_bytes: bytes,
    *,
    min_area: int = 4096,
    min_side: int = 28,
    min_box_dim: int = 80,
) -> bool:
    """تصفية الأيقونات الزخرفية الصغيرة والصور الفارغة/أحادية اللون قبل تمريرها للـ OCR."""
    if not image_bytes:
        return False
    try:
        from PIL import Image, ImageStat

        Image.MAX_IMAGE_PIXELS = _MAX_IMAGE_PIXELS
        with Image.open(io.BytesIO(image_bytes)) as img:
            w, h = img.size
            if w < min_side or h < min_side:
                return False
            if w < min_box_dim and h < min_box_dim:
                return False
            if w * h < min_area:
                return False
            # Skip solid/blank images (no contrast => no text).
            sample = img.convert("L")
            if max(sample.size) > 256:
                sample.thumbnail((256, 256))
            extrema = ImageStat.Stat(sample).extrema
            if not extrema or (extrema[0][1] - extrema[0][0]) < 8:
                return False
            return True
    except Exception:  # noqa: BLE001
        return False


def preprocess_image_for_ocr(image_bytes: bytes) -> bytes:
    """تهيئة الصورة على CPU لرفع دقة Tesseract للعربية والإنجليزية والأرقام."""
    from PIL import Image, ImageOps

    Image.MAX_IMAGE_PIXELS = _MAX_IMAGE_PIXELS
    with Image.open(io.BytesIO(image_bytes)) as raw:
        if raw.mode in ("RGBA", "LA") or (raw.mode == "P" and "transparency" in raw.info):
            rgba = raw.convert("RGBA")
            bg = Image.new("RGB", rgba.size, (255, 255, 255))
            bg.paste(rgba, mask=rgba.split()[3])
            gray = bg.convert("L")
        else:
            gray = raw.convert("L")

        gray = ImageOps.autocontrast(gray, cutoff=1)
        w, h = gray.size
        if h < _UPSCALE_MIN_HEIGHT and w < _UPSCALE_MAX_WIDTH:
            scale = 2
            gray = gray.resize((w * scale, h * scale), Image.Resampling.LANCZOS)
        elif max(w, h) > _MAX_PREPROC_SIDE:
            ratio = _MAX_PREPROC_SIDE / float(max(w, h))
            gray = gray.resize((max(1, int(w * ratio)), max(1, int(h * ratio))), Image.Resampling.LANCZOS)

        buf = io.BytesIO()
        gray.save(buf, format="PNG")
        return buf.getvalue()


def rasterize_pdf_page(
    pdf_bytes: bytes,
    page_num: int,
    *,
    dpi: int = DEFAULT_PDF_RASTER_DPI,
    timeout_s: float | None = None,
) -> bytes:
    """تصيير صفحة PDF واحدة إلى PNG عبر `pdftoppm` محلياً بلا شبكة."""
    pdftoppm = shutil.which("pdftoppm")
    if not pdftoppm:
        raise OCRUnavailable("أداة تحويل صفحات PDF (pdftoppm) غير متاحة في هذه الصورة.", code="OCR_RASTER_MISSING")
    eff_timeout = ocr_page_timeout_s() if timeout_s is None else float(timeout_s)
    tmp_path = ""
    try:
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
            tf.write(pdf_bytes)
            tmp_path = tf.name
        proc = subprocess.run(
            [pdftoppm, "-png", "-r", str(dpi), "-f", str(page_num), "-l", str(page_num), "-singlefile", tmp_path],
            capture_output=True,
            timeout=eff_timeout,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.startswith(b"\x89PNG\r\n\x1a\n"):
            raise OCRUnavailable(
                f"تعذّر تصيير الصفحة {page_num} إلى صورة ({proc.returncode}).", code="OCR_RASTER_FAILED"
            )
        return proc.stdout
    except subprocess.TimeoutExpired as exc:
        raise OCRUnavailable(
            f"انتهت مهلة تصيير الصفحة {page_num} ({eff_timeout:.0f}ث).", code="OCR_RASTER_TIMEOUT"
        ) from exc
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


class OCRUnavailable(RuntimeError):
    """لا يوجد مزوّد OCR متاح أو مسموح سيادياً — يُحجر المستند (fail-closed)."""

    def __init__(self, message: str, *, code: str = "OCR_UNAVAILABLE") -> None:
        super().__init__(message)
        self.code = code


@dataclass
class OCRResult:
    text: str
    confidence: float
    engine: str
    warnings: list[str] = field(default_factory=list)


class OCRBackend(Protocol):
    name: str

    @property
    def available(self) -> bool: ...

    def image_to_text(
        self,
        image_bytes: bytes,
        *,
        tenant_id: str | None = None,
        filename: str = "",
        mime_type: str = "image/png",
    ) -> OCRResult: ...


def confidence_warning(confidence: float, threshold: float, *, engine: str, page: int | None = None) -> str | None:
    if confidence < threshold:
        prefix = f"صفحة {page}: " if page is not None else ""
        return (
            f"{prefix}تحذير جودة OCR ({engine}): درجة الثقة {confidence:.2f} "
            f"أقل من العتبة المعتمدة {threshold:.2f} — يُنصح بمراجعة النص المستخرج."
        )
    return None


_BIDI_CTRL_RE = re.compile(r"[\u200e\u200f\u202a-\u202e\u2066-\u2069]")
_NUM_CHARS_RE = re.compile(r"^[()~+\-]*[0-9][0-9.,%~:/+\-()]*$")
_PERCENT_SUSPECT_RE = re.compile(
    r"^(?:[()~+\-]*\d+(?:[.,]\d+)?(?:96|90|99|9)|(?:96|90|99)\d+(?:[.,]\d+)?)[()~+\-.,]*$"
)
_LATIN_NOISE_RE = re.compile(r"^[A-Za-z]{1,5}[,;!:.\u060c\u061b]*$")
_UPPER_ACRONYM_RE = re.compile(r"^[A-Z]{3,6}[,;!:.\u060c\u061b]*$")
_SHORT_TECH_ACRONYMS = frozenset({
    "AI", "ML", "BI", "IT", "HR", "FY", "ID", "UI", "UX", "DB", "OS", "IP", "QA", "OK", "EU", "UK", "US",
})
_HAS_ARABIC_RE = re.compile(r"[\u0621-\u064A]")
_HAS_LATIN_RE = re.compile(r"[A-Za-z]")
_MAX_NUMERIC_REPAIRS = 24
_NOISE_LATIN_MAX_CONF = 65.0


def _is_numeric_repair_suspect(word: dict[str, Any]) -> bool:
    """كشف الصناديق الرقمية المبتلعة أو علامات % التي يلتبس بها ara+eng كـ 9/90/96/99."""
    txt = str(word.get("text") or "").strip()
    if not txt:
        return False
    width = int(word.get("width") or 0)
    height = int(word.get("height") or 0)
    if (
        len(txt) <= 2
        and all(ch in "0123456789.,%-+/:" for ch in txt)
        and width >= 40
        and height >= 10
        and (width / max(height, 1)) >= 1.5
    ):
        return True
    if any(ch.isdigit() for ch in txt) and _PERCENT_SUSPECT_RE.match(txt) and height >= 10:
        return True
    return False


def _clean_arabic_ocr_noise_words(line_words: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """إزالة الشوائب اللاتينية المعزولة منخفضة الثقة وسط سطور عربية مع الحفاظ على الاختصارات الحقيقية."""
    if len(line_words) < 3:
        return line_words
    ar_words = sum(1 for w in line_words if _HAS_ARABIC_RE.search(str(w.get("text") or "")))
    ar_chars = sum(len(_HAS_ARABIC_RE.findall(str(w.get("text") or ""))) for w in line_words)
    en_chars = sum(len(_HAS_LATIN_RE.findall(str(w.get("text") or ""))) for w in line_words)
    if ar_words < 2 or ar_chars < en_chars:
        return line_words

    cleaned: list[dict[str, Any]] = []
    n = len(line_words)
    for i, w in enumerate(line_words):
        txt = str(w.get("text") or "").strip()
        bare = txt.rstrip(",;!:.\u060c\u061b")
        conf = float(w.get("conf", 100.0))
        if (
            0.0 <= conf < _NOISE_LATIN_MAX_CONF
            and _LATIN_NOISE_RE.match(txt)
            and not _UPPER_ACRONYM_RE.match(txt)
            and bare not in _SHORT_TECH_ACRONYMS
        ):
            left_txt = str(line_words[i - 1].get("text") or "") if i > 0 else ""
            right_txt = str(line_words[i + 1].get("text") or "") if i + 1 < n else ""
            left_en = bool(_HAS_LATIN_RE.search(left_txt)) and not bool(_HAS_ARABIC_RE.search(left_txt))
            right_en = bool(_HAS_LATIN_RE.search(right_txt)) and not bool(_HAS_ARABIC_RE.search(right_txt))
            if not (left_en and right_en):
                continue
        cleaned.append(w)
    return cleaned


def _strip_bidi_ctrl(text: str) -> str:
    return _BIDI_CTRL_RE.sub("", text)


def _parse_tesseract_tsv(
    tsv_text: str,
) -> tuple[str, float, list[dict[str, Any]]]:
    """تحويل خرج Tesseract TSV إلى نص مرتّب حسب الأسطر وحساب ثقة موزونة حقيقية مع إحداثيات الكلمات."""
    lines_map: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    order: list[tuple[str, str, str]] = []
    words: list[dict[str, Any]] = []
    weighted_conf = 0.0
    total_weight = 0

    for row_idx, line in enumerate(tsv_text.splitlines()):
        if row_idx == 0:
            continue
        parts = line.split("\t")
        if len(parts) < 12:
            continue
        level, _page_num, block_num, par_num, line_num = parts[0], parts[1], parts[2], parts[3], parts[4]
        if level != "5":
            continue
        try:
            left, top, width, height = int(parts[6]), int(parts[7]), int(parts[8]), int(parts[9])
        except ValueError:
            left = top = width = height = 0
        raw_conf = parts[10].strip()
        word = _strip_bidi_ctrl(parts[11]).strip()
        if not word:
            continue
        try:
            conf = float(raw_conf)
        except ValueError:
            conf = -1.0
        item = {
            "text": word,
            "left": left,
            "top": top,
            "width": width,
            "height": height,
            "conf": conf,
        }
        key = (block_num, par_num, line_num)
        if key not in lines_map:
            lines_map[key] = []
            order.append(key)
        lines_map[key].append(item)
        words.append(item)
        if conf >= 0.0:
            w = max(1, len(word))
            weighted_conf += min(100.0, conf) * w
            total_weight += w

    text = "\n".join(" ".join(w["text"] for w in lines_map[k]) for k in order).strip()
    confidence = (weighted_conf / total_weight / 100.0) if total_weight > 0 else 0.0
    return text, max(0.0, min(1.0, round(confidence, 4))), words


def _rebuild_tsv_text(tsv_text: str, words: list[dict[str, Any]]) -> str:
    """إعادة بناء النص من ترتيب أسطر TSV بعد تصحيح الرموز الرقمية وتنظيف الشوائب اللاتينية."""
    lines_map: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    order: list[tuple[str, str, str]] = []
    idx = 0
    for row_idx, line in enumerate(tsv_text.splitlines()):
        if row_idx == 0:
            continue
        parts = line.split("\t")
        if len(parts) < 12 or parts[0] != "5":
            continue
        word = _strip_bidi_ctrl(parts[11]).strip()
        if not word:
            continue
        key = (parts[2], parts[3], parts[4])
        if key not in lines_map:
            lines_map[key] = []
            order.append(key)
        if idx < len(words):
            lines_map[key].append(words[idx])
        else:
            lines_map[key].append({"text": word, "conf": 100.0})
        idx += 1
    out_lines: list[str] = []
    for k in order:
        cleaned = _clean_arabic_ocr_noise_words(lines_map[k])
        if cleaned:
            out_lines.append(" ".join(str(w["text"]) for w in cleaned))
    return "\n".join(out_lines).strip()


class LocalTesseractOCRBackend:
    """محرك OCR محلي على CPU (`tesseract-ocr` `ara+eng`) — سيادة 100% أوفلاين بالكامل."""

    name = "local-tesseract"
    _LANGS_CACHE: frozenset[str] | None = None

    def __init__(
        self,
        *,
        lang: str | None = None,
        min_confidence: float | None = None,
        timeout: float | None = None,
        omp_threads: int = 2,
    ) -> None:
        self.lang = (lang if lang is not None else os.getenv("OCR_LOCAL_LANG", "ara+eng")).strip() or "ara+eng"
        self.min_confidence = ocr_min_confidence() if min_confidence is None else float(min_confidence)
        self.timeout = ocr_page_timeout_s() if timeout is None else float(timeout)
        self.omp_threads = max(1, int(omp_threads))

    @classmethod
    def _installed_langs(cls) -> frozenset[str]:
        if cls._LANGS_CACHE is not None:
            return cls._LANGS_CACHE
        exe = shutil.which("tesseract")
        if not exe:
            return frozenset()
        try:
            proc = subprocess.run([exe, "--list-langs"], capture_output=True, text=True, timeout=5, check=False)
            langs = {
                line.strip()
                for line in (proc.stdout or "").splitlines()[1:]
                if line.strip()
            }
            cls._LANGS_CACHE = frozenset(langs)
            return cls._LANGS_CACHE
        except Exception:  # noqa: BLE001
            return frozenset()

    @property
    def available(self) -> bool:
        if shutil.which("tesseract") is None:
            return False
        installed = self._installed_langs()
        if not installed:
            return False
        required = [part.strip() for part in self.lang.split("+") if part.strip()]
        return all(code in installed for code in required)

    def _repair_swallowed_numbers(
        self,
        png_path: str,
        tsv_text: str,
        words: list[dict[str, Any]],
        *,
        deadline: float | None = None,
    ) -> str | None:
        """يُصحّح الأرقام المبتلعة وعلامات % الملتبسة (9/90/96/99) بإعادة قراءة الصندوق بـ -l eng."""
        if "ara" not in self.lang or "eng" not in self.lang:
            return None
        exe = shutil.which("tesseract")
        if not exe:
            return None
        suspects = [w for w in words if _is_numeric_repair_suspect(w)]
        if not suspects:
            return None
        from PIL import Image

        changed = False
        env = {**os.environ, "OMP_THREAD_LIMIT": "1"}
        with Image.open(png_path) as im:
            iw, ih = im.size
            for w in suspects[:_MAX_NUMERIC_REPAIRS]:
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining < 1.0:
                        break
                else:
                    remaining = min(self.timeout, 6.0)
                pad_x = max(10, w["height"] // 2)
                pad_y = max(8, w["height"] // 3)
                box = (
                    max(0, w["left"] - pad_x),
                    max(0, w["top"] - pad_y),
                    min(iw, w["left"] + w["width"] + pad_x),
                    min(ih, w["top"] + w["height"] + pad_y),
                )
                crop_path = ""
                try:
                    crop = im.crop(box)
                    if w["height"] < 40 and crop.width > 0 and crop.height > 0:
                        crop = crop.resize((crop.width * 2, crop.height * 2), Image.Resampling.LANCZOS)
                    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
                        crop_path = tf.name
                    crop.save(crop_path, format="PNG")
                    proc = subprocess.run(
                        [
                            exe, crop_path, "stdout",
                            "-l", "eng", "--oem", "1", "--psm", "7",
                            "-c", "tessedit_char_whitelist=0123456789.,%~-+/:()",
                            "-c", "load_system_dawg=0",
                        ],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        env=env,
                        timeout=min(remaining, 6.0),
                        check=False,
                    )
                    candidate = _strip_bidi_ctrl(proc.stdout or "").strip()
                    orig = str(w["text"])
                    is_valid = (
                        proc.returncode == 0
                        and bool(candidate)
                        and bool(_NUM_CHARS_RE.match(candidate))
                        and any(ch.isdigit() for ch in candidate)
                    )
                    swallowed_gain = len(orig) <= 2 and len(candidate) > len(orig)
                    percent_gain = "%" in candidate and "%" not in orig
                    if is_valid and (swallowed_gain or percent_gain):
                        # Preserve clean leading sign/paren only if eng dropped it while recovering '%'.
                        if percent_gain and orig.startswith("-") and not candidate.startswith("-") and not candidate.endswith("-"):
                            candidate = "-" + candidate
                        w["text"] = candidate
                        changed = True
                except Exception:  # noqa: BLE001
                    continue
                finally:
                    if crop_path and os.path.exists(crop_path):
                        try:
                            os.unlink(crop_path)
                        except OSError:
                            pass
        return _rebuild_tsv_text(tsv_text, words) if changed else None

    def _run_tesseract(self, png_path: str, *, psm: int) -> tuple[str, float]:
        exe = shutil.which("tesseract")
        if not exe:
            raise OCRUnavailable("محرك Tesseract غير متاح في هذه البيئة.", code="OCR_TESSERACT_MISSING")
        env = {**os.environ, "OMP_THREAD_LIMIT": str(self.omp_threads)}
        started = time.monotonic()
        deadline = started + max(1.0, self.timeout - 1.5)
        try:
            proc = subprocess.run(
                [exe, png_path, "stdout", "-l", self.lang, "--oem", "1", "--psm", str(psm), "tsv"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                timeout=self.timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise OCRUnavailable(
                f"انتهت مهلة OCR المحلي (Tesseract) بعد {self.timeout:.0f} ثانية.", code="OCR_LOCAL_TIMEOUT"
            ) from exc
        if proc.returncode != 0:
            raise OCRUnavailable(
                f"تعذّر تشغيل Tesseract (رمز {proc.returncode}).", code="OCR_LOCAL_FAILED"
            )
        tsv_out = proc.stdout or ""
        text, conf, words = _parse_tesseract_tsv(tsv_out)
        if text:
            self._repair_swallowed_numbers(png_path, tsv_out, words, deadline=deadline)
            text = _rebuild_tsv_text(tsv_out, words)
        return text, conf

    def image_to_text(
        self,
        image_bytes: bytes,
        *,
        tenant_id: str | None = None,
        filename: str = "",
        mime_type: str = "image/png",
    ) -> OCRResult:
        if not self.available:
            raise OCRUnavailable(
                f"محرك Tesseract المحلي أو بيانات اللغة ({self.lang}) غير متاح.", code="OCR_TESSERACT_UNAVAILABLE"
            )
        if not image_bytes:
            raise OCRUnavailable("الصفحة المصوّرة لا تحتوي بيانات صورة قابلة للمعالجة.", code="OCR_EMPTY_IMAGE")

        try:
            pre_png = preprocess_image_for_ocr(image_bytes)
        except Exception as exc:  # noqa: BLE001
            raise OCRUnavailable(
                f"تعذّرت تهيئة الصورة للمعالجة ({type(exc).__name__}).", code="OCR_IMAGE_INVALID"
            ) from exc

        tmp_path = ""
        try:
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
                tf.write(pre_png)
                tmp_path = tf.name
            text, conf = self._run_tesseract(tmp_path, psm=3)
            if not text:
                text, conf = self._run_tesseract(tmp_path, psm=6)
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

        warnings: list[str] = []
        warn = confidence_warning(conf, self.min_confidence, engine=self.name)
        if warn:
            warnings.append(warn)
        return OCRResult(text=text, confidence=conf, engine=self.name, warnings=warnings)


class LocalHttpOCRBackend:
    """عميل HTTP لخدمة OCR عربية محلية (PaddleOCR / Falcon-OCR) داخل شبكة `gpu-local`."""

    def __init__(
        self,
        base_url: str | None = None,
        *,
        engine: str | None = None,
        lang: str = "ar",
        timeout: float = 30.0,
        min_confidence: float | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        self.base_url = (base_url if base_url is not None else os.getenv("OCR_LOCAL_URL", "")).strip().rstrip("/")
        self.engine = (engine or os.getenv("OCR_LOCAL_ENGINE", "paddle")).strip().lower()
        self.lang = lang
        self.timeout = timeout
        self.min_confidence = ocr_min_confidence() if min_confidence is None else float(min_confidence)
        self.name = f"local-{self.engine}"
        self._client = client

    @property
    def available(self) -> bool:
        return bool(self.base_url)

    def _http(self) -> httpx.Client:
        if self._client is not None:
            return self._client
        return httpx.Client(timeout=httpx.Timeout(self.timeout, connect=3.0), follow_redirects=False)

    def image_to_text(
        self,
        image_bytes: bytes,
        *,
        tenant_id: str | None = None,
        filename: str = "",
        mime_type: str = "image/png",
    ) -> OCRResult:
        if not self.available:
            raise OCRUnavailable(
                "خدمة OCR المحلية غير مهيأة (OCR_LOCAL_URL فارغ)؛ فعّل --profile gpu-local أو OCR المحلي أو مزوّد vision_ocr."
            )
        if not image_bytes:
            raise OCRUnavailable("الصفحة المصوّرة لا تحتوي بيانات صورة قابلة للمعالجة.", code="OCR_EMPTY_IMAGE")

        endpoint = self.base_url if self.base_url.endswith("/ocr") else f"{self.base_url}/ocr"
        payload = {
            "image_base64": base64.b64encode(image_bytes).decode("ascii"),
            "mime_type": mime_type,
            "lang": self.lang,
            "engine": self.engine,
            "filename": filename,
        }
        own_client = self._client is None
        client = self._http()
        try:
            resp = client.post(endpoint, json=payload)
            if resp.status_code in (301, 302, 307, 308):
                raise OCRUnavailable("خدمة OCR المحلية حاولت إعادة التوجيه — رُفض الطلب.", code="OCR_REDIRECT_REFUSED")
            resp.raise_for_status()
            body = resp.json() or {}
        except OCRUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001
            raise OCRUnavailable(
                f"تعذّر الاتصال بخدمة OCR المحلية ({type(exc).__name__}).", code="OCR_LOCAL_FAILED"
            ) from exc
        finally:
            if own_client:
                client.close()

        text = str(body.get("text") or "").strip()
        raw_conf = body.get("confidence", 0.0)
        try:
            conf = max(0.0, min(1.0, float(raw_conf)))
        except (TypeError, ValueError):
            conf = 0.0
        warnings: list[str] = []
        warn = confidence_warning(conf, self.min_confidence, engine=self.name)
        if warn:
            warnings.append(warn)
        return OCRResult(text=text, confidence=conf, engine=str(body.get("engine") or self.name), warnings=warnings)


class GatewayVisionOCRBackend:
    """بديل `vision_ocr` عبر `SovereignModelGateway` لوضع `enterprise-full`."""

    name = "gateway-vision_ocr"

    def __init__(
        self,
        gateway: Any,
        *,
        requested_tier: str | None = None,
        min_confidence: float | None = None,
    ) -> None:
        self.gateway = gateway
        self.requested_tier = requested_tier
        self.min_confidence = ocr_min_confidence() if min_confidence is None else float(min_confidence)

    @property
    def available(self) -> bool:
        return self.gateway is not None and hasattr(self.gateway, "vision_ocr")

    def available_for(self, tenant_id: str | None = None) -> bool:
        if not self.available:
            return False
        checker = getattr(self.gateway, "has_enabled_route", None)
        if callable(checker):
            return bool(checker("vision_ocr", tenant_id))
        return True

    def image_to_text(
        self,
        image_bytes: bytes,
        *,
        tenant_id: str | None = None,
        filename: str = "",
        mime_type: str = "image/png",
    ) -> OCRResult:
        if not self.available:
            raise OCRUnavailable("بوابة النماذج لا توفر مسار vision_ocr حالياً.")
        if not image_bytes:
            raise OCRUnavailable("الصفحة المصوّرة لا تحتوي بيانات صورة قابلة للمعالجة.", code="OCR_EMPTY_IMAGE")
        try:
            out = self.gateway.vision_ocr(
                image_bytes=image_bytes,
                mime_type=mime_type,
                requested_tier=self.requested_tier,
                tenant_id=tenant_id,
                filename=filename,
            )
        except Exception as exc:  # noqa: BLE001
            code = str(getattr(exc, "code", "VISION_OCR_FAILED"))
            raise OCRUnavailable(
                f"رُفض أو تعذّر مسار vision_ocr ({code}) — حُجر المستند وفق سياسة Fail-Closed.",
                code=code,
            ) from exc

        text = str(out.get("text") or "").strip()
        raw_conf = out.get("confidence", 0.0)
        try:
            conf = max(0.0, min(1.0, float(raw_conf)))
        except (TypeError, ValueError):
            conf = 0.0
        engine = f"vision_ocr:{out.get('model') or 'gateway'}"
        warnings: list[str] = []
        warn = confidence_warning(conf, self.min_confidence, engine=engine)
        if warn:
            warnings.append(warn)
        return OCRResult(text=text, confidence=conf, engine=engine, warnings=warnings)


class CompositeOCRBackend:
    """يختار OCR المحلي HTTP (`gpu-local`)، ثم `vision_ocr` المفعّل عبر البوابة، ثم Tesseract CPU المحلي."""

    name = "composite-ocr"

    def __init__(
        self,
        *,
        local: LocalHttpOCRBackend | None = None,
        gateway_ocr: GatewayVisionOCRBackend | None = None,
        local_cpu: OCRBackend | None = None,
        min_confidence: float | None = None,
    ) -> None:
        self.local = local
        self.gateway_ocr = gateway_ocr
        self.local_cpu = local_cpu
        self.min_confidence = ocr_min_confidence() if min_confidence is None else float(min_confidence)

    @property
    def available(self) -> bool:
        return bool(
            (self.local and self.local.available)
            or (self.gateway_ocr and self.gateway_ocr.available)
            or (self.local_cpu and self.local_cpu.available)
        )

    def available_for(self, tenant_id: str | None = None) -> bool:
        if self.local and self.local.available:
            return True
        if self.gateway_ocr and self.gateway_ocr.available_for(tenant_id):
            return True
        if self.local_cpu and self.local_cpu.available:
            return True
        return False

    def image_to_text(
        self,
        image_bytes: bytes,
        *,
        tenant_id: str | None = None,
        filename: str = "",
        mime_type: str = "image/png",
    ) -> OCRResult:
        errors: list[str] = []
        if self.local and self.local.available:
            try:
                return self.local.image_to_text(
                    image_bytes, tenant_id=tenant_id, filename=filename, mime_type=mime_type
                )
            except OCRUnavailable as exc:
                errors.append(str(exc))

        if self.gateway_ocr and self.gateway_ocr.available_for(tenant_id):
            return self.gateway_ocr.image_to_text(
                image_bytes, tenant_id=tenant_id, filename=filename, mime_type=mime_type
            )

        if self.local_cpu and self.local_cpu.available:
            return self.local_cpu.image_to_text(
                image_bytes, tenant_id=tenant_id, filename=filename, mime_type=mime_type
            )

        reason = "؛ ".join(errors) if errors else "لا يتوفر OCR محلي (HTTP/CPU) ولا مزوّد vision_ocr مسموح سيادياً."
        raise OCRUnavailable(f"{reason} — حُجر المستند (quarantined).", code="OCR_UNAVAILABLE")

    @classmethod
    def from_env(cls, gateway: Any = None) -> "CompositeOCRBackend":
        engine_mode = os.getenv("OCR_LOCAL_ENGINE", "auto").strip().lower()
        if engine_mode in ("none", "off", "disabled"):
            return cls(local=None, gateway_ocr=None, local_cpu=None)

        cpu_enabled = os.getenv("OCR_LOCAL_CPU_ENABLED", "true").strip().lower() not in ("0", "false", "no", "off")
        cpu_backend: LocalTesseractOCRBackend | None = None
        if cpu_enabled:
            cand = LocalTesseractOCRBackend()
            cpu_backend = cand if cand.available else None

        if engine_mode == "tesseract":
            return cls(local=None, gateway_ocr=None, local_cpu=cpu_backend)

        local_url = os.getenv("OCR_LOCAL_URL", "").strip()
        local = LocalHttpOCRBackend(local_url) if local_url else None
        gateway_ocr = GatewayVisionOCRBackend(gateway) if gateway is not None else None
        return cls(local=local, gateway_ocr=gateway_ocr, local_cpu=cpu_backend)
