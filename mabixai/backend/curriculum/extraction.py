"""Text extraction from curriculum documents.

Returns a list of pages: {"page": n, "text": str, "method": "text"|"ocr"}.
Headings are preserved as markdown markers ("# ", "## ") where the source
format exposes them (DOCX heading styles, PPTX slide titles, JSON keys).

Scanned PDF pages are read by OCR: the page is rendered (pypdfium2) and read
whole, so scans that are not a separate embedded image are read too; without
pypdfium2 only the page's embedded images are OCR'd. OCR languages: every
language pack tesseract has among eng, mal, hin, tam, kan, tel (or
MABCAT_OCR_LANGS).
"""
import io
import json
import logging
import os
import re

from ..config import settings

log = logging.getLogger("mabcat.extract")
MIN_TEXT_CHARS = 40  # a PDF page with less text than this is treated as scanned


class ExtractionError(Exception):
    pass


OCR_WANTED = ("eng", "mal", "hin", "tam", "kan", "tel")
_ocr_langs = None


def ocr_langs():
    """The tesseract languages to read with: MABCAT_OCR_LANGS when set, else every installed pack of the
    platform's languages (so Malayalam scans are read wherever tesseract-ocr-mal is installed)."""
    global _ocr_langs
    if os.environ.get("MABCAT_OCR_LANGS"):
        return settings.OCR_LANGS
    if _ocr_langs is None:
        try:
            import pytesseract
            have = set(pytesseract.get_languages(config=""))
            _ocr_langs = "+".join(l for l in OCR_WANTED if l in have) or "eng"
        except Exception:  # no tesseract: the OCR call says so
            _ocr_langs = "eng"
    return _ocr_langs


def _ocr_image(img):
    try:
        import pytesseract
    except ImportError as exc:
        raise ExtractionError("OCR needs pytesseract + tesseract-ocr installed") from exc
    from PIL import ImageOps
    img = ImageOps.grayscale(img)
    if img.width < 1200:  # upscale small scans — tesseract prefers ~300 dpi
        scale = 1200 / img.width
        img = img.resize((int(img.width * scale), int(img.height * scale)))
    try:
        return pytesseract.image_to_string(img, lang=ocr_langs())
    except pytesseract.TesseractNotFoundError as exc:
        raise ExtractionError("tesseract-ocr binary not found on the server") from exc


def _render_pdf_page(path, index, scale=200 / 72):
    """The page as an image (about 200 dpi), or None without pypdfium2."""
    try:
        import pypdfium2 as pdfium
    except ImportError:
        return None
    doc = pdfium.PdfDocument(path)
    try:
        return doc[index].render(scale=scale).to_pil().convert("RGB")
    finally:
        doc.close()


def extract_pdf(path):
    from pypdf import PdfReader
    from PIL import Image
    reader = PdfReader(path)
    if reader.is_encrypted:
        try:
            reader.decrypt("")
        except Exception as exc:
            raise ExtractionError("PDF is password protected") from exc
    pages = []
    for i, page in enumerate(reader.pages, start=1):
        text = page.extract_text() or ""
        method = "text"
        if len(text.strip()) < MIN_TEXT_CHARS:
            ocr = ""
            try:
                img = _render_pdf_page(path, i - 1)
            except Exception as exc:  # a page pdfium cannot draw: try its embedded images
                log.warning("page %s could not be rendered: %s", i, exc)
                img = None
            if img is not None:
                ocr = _ocr_image(img)
            else:
                parts = []
                for im in getattr(page, "images", []) or []:
                    try:
                        parts.append(_ocr_image(Image.open(io.BytesIO(im.data))))
                    except ExtractionError:
                        raise
                    except Exception as exc:  # unreadable embedded image
                        log.warning("page %s image skipped: %s", i, exc)
                ocr = "\n".join(parts)
            if len(ocr.strip()) > len(text.strip()):
                text, method = ocr, "ocr"
        pages.append({"page": i, "text": text, "method": method})
    return pages


_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _docx_paragraph(p):
    t = p.text.strip()
    if not t:
        return ""
    style = (p.style.name or "").lower() if p.style is not None else ""
    if style.startswith("heading") or style == "title":
        lvl = 1 if style == "title" else int("".join(c for c in style if c.isdigit()) or 1)
        return "#" * min(lvl, 4) + " " + t
    if "list" in style:
        return "- " + t
    return t


def _page_breaks(el):
    """(breaks before the paragraph's text, breaks after it): explicit page breaks and the ones Word recorded
    when it last laid the document out, by where they sit among the paragraph's words."""
    before = after = 0
    seen_text = False
    for x in el.iter():
        tag = x.tag
        if tag == _W + "t" and (x.text or "").strip():
            seen_text = True
        elif (tag == _W + "br" and x.get(_W + "type") == "page") or tag == _W + "lastRenderedPageBreak":
            if seen_text:
                after += 1
            else:
                before += 1
    return before, after


def extract_docx(path):
    """Paragraphs and tables in document order; a new page at each page break, so chunks keep page numbers
    when the file has them."""
    import docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph
    d = docx.Document(path)
    pages, lines, page = [], [], 1
    for el in d.element.body.iterchildren():
        tag = el.tag.rsplit("}", 1)[-1]
        if tag == "p":
            before, after = _page_breaks(el)
            for n in (before, None, after):
                if n is None:
                    lines.append(_docx_paragraph(Paragraph(el, d)))
                elif n:
                    if any(x.strip() for x in lines):
                        pages.append({"page": page, "text": "\n".join(lines), "method": "text"})
                        lines = []
                    page += n
        elif tag == "tbl":
            for row in Table(el, d).rows:
                cells = [c.text.strip() for c in row.cells]
                if any(cells):
                    lines.append(" | ".join(dict.fromkeys(cells)))  # merged cells repeat their text
    if any(x.strip() for x in lines) or not pages:
        pages.append({"page": page, "text": "\n".join(lines), "method": "text"})
    return pages


def extract_pptx(path):
    from pptx import Presentation
    prs = Presentation(path)
    pages = []
    for i, slide in enumerate(prs.slides, start=1):
        title = slide.shapes.title.text.strip() if slide.shapes.title is not None and slide.shapes.title.has_text_frame else ""
        body = []
        for shape in slide.shapes:
            if shape == slide.shapes.title or not getattr(shape, "has_text_frame", False):
                continue
            for para in shape.text_frame.paragraphs:
                t = "".join(r.text for r in para.runs).strip()
                if t:
                    body.append(("- " if para.level else "") + t)
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None:
            notes = slide.notes_slide.notes_text_frame.text.strip()
            if notes:
                body.append(notes)
        text = (f"## {title}\n" if title else "") + "\n".join(body)
        pages.append({"page": i, "text": text, "method": "text"})
    return pages


def extract_text_file(path):
    with open(path, "rb") as fh:
        raw = fh.read()
    for enc in ("utf-8-sig", "utf-16", "latin-1"):
        try:
            return [{"page": 1, "text": raw.decode(enc), "method": "text"}]
        except UnicodeDecodeError:
            continue
    raise ExtractionError("Unreadable text encoding")


# ---------------------------------------------------------------- JSON
_LIST_KEYS = {"chapters": "chapter", "units": "chapter", "lessons": "topic", "topics": "topic", "sections": "topic",
              "subtopics": "subtopic"}
_TITLE_KEYS = ("title", "name", "heading", "chapter", "topic")
_TEXT_KEYS = ("content", "text", "body", "explanation", "description", "summary", "notes")
MAX_JSON_DEPTH = 12


def _json_lines(obj, depth, out, level=1):
    """A curriculum in JSON as the same marked-up text the other formats give: # chapters, ## topics,
    "Learning Objectives", "Exercises" with "Answer:" lines, "Key words"… so one structurer reads them all."""
    if depth > MAX_JSON_DEPTH:
        return
    if isinstance(obj, list):
        for item in obj:
            _json_lines(item, depth + 1, out, level)
        return
    if not isinstance(obj, dict):
        if obj is not None and str(obj).strip():
            out.append(str(obj).strip())
        return
    title = next((str(obj[k]).strip() for k in _TITLE_KEYS if isinstance(obj.get(k), (str, int)) and str(obj[k]).strip()), "")
    if title:
        out.append("#" * min(level, 3) + " " + title)
    for k in _TEXT_KEYS:
        v = obj.get(k)
        if isinstance(v, str) and v.strip():
            out.extend(x for x in v.splitlines())
        elif isinstance(v, list):
            out.extend(str(x).strip() for x in v if isinstance(x, (str, int, float)) and str(x).strip())
    objs = obj.get("objectives") or obj.get("learning_objectives") or obj.get("outcomes")
    if isinstance(objs, list) and objs:
        out.append("Learning Objectives")
        out.extend("- " + str(o).strip() for o in objs if str(o).strip())
    defs = obj.get("definitions") or obj.get("key_terms") or obj.get("glossary")
    if isinstance(defs, dict):
        defs = [{"term": t, "meaning": m} for t, m in defs.items()]
    if isinstance(defs, list) and defs:
        out.append("Key Words")
        for d in defs:
            if isinstance(d, dict) and (d.get("term") or d.get("word")) and (d.get("meaning") or d.get("definition")):
                out.append(f"{d.get('term') or d.get('word')}: {d.get('meaning') or d.get('definition')}")
    exs = obj.get("examples")
    if isinstance(exs, list) and exs:
        for e in exs:
            if isinstance(e, dict):
                body = " ".join(str(e.get(k, "")).strip() for k in ("problem", "question", "text", "solution", "answer")
                                if str(e.get(k, "")).strip())
            else:
                body = str(e).strip()
            if body:
                out.append("Example: " + body)
    acts = obj.get("activities")
    if isinstance(acts, list) and acts:
        out.append("Activity")
        for a in acts:
            t = (a.get("text") or a.get("title") or "") if isinstance(a, dict) else str(a)
            if str(t).strip():
                out.append("- " + str(t).strip())
    qs = obj.get("questions") or obj.get("exercises")
    if isinstance(qs, list) and qs:
        out.append("Exercises")
        for q in qs:
            if isinstance(q, dict):
                text = str(q.get("question") or q.get("q") or "").strip()
                if text:
                    out.append(text if text.endswith("?") else text + "?")
                    ans = q.get("answer") or q.get("expected_answer") or q.get("a")
                    if ans:
                        out.append(f"Answer: {ans}")
            elif str(q).strip():
                out.append(str(q).strip())
    known = set(_TITLE_KEYS) | set(_TEXT_KEYS) | {"objectives", "learning_objectives", "outcomes", "definitions",
                                                  "key_terms", "glossary", "examples", "activities", "questions",
                                                  "exercises", "page", "id", "grade", "subject", "board", "language"}
    for k, v in obj.items():
        if k in _LIST_KEYS and isinstance(v, list):
            for item in v:
                _json_lines(item, depth + 1, out, level + 1 if title else level)
        elif k not in known and isinstance(v, (dict, list)):
            _json_lines(v, depth + 1, out, level + 1 if title else level)


def extract_json(path):
    """A curriculum as JSON: {"title", "chapters": [{"title", "topics": [{"title", "content", "objectives",
    "definitions", "examples", "questions": [{"question", "answer"}]}]}]}, or any nested object (titles become
    headings, text becomes text). One page per chapter, or the item's own "page" when it has one."""
    with open(path, "rb") as fh:
        raw = fh.read()
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ExtractionError(f"Not valid JSON: {exc}") from exc
    meta = data if isinstance(data, dict) else {}
    chapters = None
    for k in ("chapters", "units"):
        if isinstance(meta.get(k), list):
            chapters = meta[k]
    pages = []
    head = []
    for k in ("title", "subject", "grade", "board"):
        if isinstance(meta.get(k), (str, int)) and str(meta[k]).strip():
            head.append(f"{k.title()} {meta[k]}" if k in ("grade",) else str(meta[k]))
    if chapters is not None:
        for i, ch in enumerate(chapters, start=1):
            out = []
            _json_lines(ch, 0, out, level=1)
            page = ch.get("page") if isinstance(ch, dict) and isinstance(ch.get("page"), int) else i
            if i == 1 and head:  # grade/subject in the text, so they are found; after the chapter's heading
                extra = head[1:] if meta.get("title") else head
                at = 1 if out and out[0].startswith("#") else 0
                out = out[:at] + extra + out[at:]
            text = "\n".join(out)
            pages.append({"page": page, "text": text, "method": "text"})
    else:
        out = []
        _json_lines(data, 0, out, level=1)
        pages.append({"page": 1, "text": "\n".join(out), "method": "text"})
    return pages


def extract_image(path):
    from PIL import Image
    with Image.open(path) as img:
        return [{"page": 1, "text": _ocr_image(img.convert("RGB")), "method": "ocr"}]


EXTRACTORS = {"pdf": extract_pdf, "docx": extract_docx, "pptx": extract_pptx, "txt": extract_text_file, "json": extract_json,
              "md": extract_text_file, "png": extract_image, "jpg": extract_image, "jpeg": extract_image,
              "webp": extract_image, "tif": extract_image, "tiff": extract_image}


def extract(path):
    ext = os.path.splitext(path)[1].lower().lstrip(".")
    fn = EXTRACTORS.get(ext)
    if not fn:
        raise ExtractionError(f"Unsupported document type .{ext}")
    try:
        pages = fn(path)
    except ExtractionError:
        raise
    except Exception as exc:
        raise ExtractionError(f"Could not read {os.path.basename(path)}: {exc}") from exc
    if not any(p["text"].strip() for p in pages):
        raise ExtractionError("No text could be extracted (empty document, or scanned without OCR support)")
    return pages


def validate_magic(path, ext):
    """Reject files whose content does not match the extension."""
    with open(path, "rb") as fh:
        head = fh.read(8)
    sig = {"pdf": [b"%PDF"], "docx": [b"PK"], "pptx": [b"PK"], "png": [b"\x89PNG"], "jpg": [b"\xff\xd8"],
           "jpeg": [b"\xff\xd8"], "webp": [b"RIFF"], "tif": [b"II*\x00", b"MM\x00*"], "tiff": [b"II*\x00", b"MM\x00*"]}
    if ext in sig and not any(head.startswith(s) for s in sig[ext]):
        raise ExtractionError(f"File content does not look like a .{ext} file")
    if ext == "json":
        with open(path, "rb") as fh:
            start = fh.read(64).lstrip(b"\xef\xbb\xbf \t\r\n")
        if not start[:1] in (b"{", b"["):
            raise ExtractionError("File content does not look like a .json file")
