"""
HTML to PDF, for payslips, letters and mail attachments.

``html_to_pdf(html)`` gives the bytes of an A4 document with page numbers. The page is
laid out by MuPDF, which runs no scripts and opens nothing by itself: no web address, no
file of the server, no style sheet of another site. A picture is therefore put into the
page here, and only from three places: the page itself (``data:``), the static files of
the application, and the media files that are open to everybody (logos, profile
pictures). A letter is read by somebody else than the person who makes it, so the rights
of the person signed in do not count.

Styles are simple CSS: text, colours, borders, tables. There is no flexbox and no grid,
so a template for a PDF uses tables for its layout.
"""

import base64
import io
import logging
import re
import threading
from urllib.parse import unquote, urlsplit

import pymupdf
from bs4 import BeautifulSoup
from django.conf import settings
from django.contrib.staticfiles import finders
from django.core.files.storage import default_storage
from PIL import Image

logger = logging.getLogger(__name__)

# A4 in CSS pixels. The engine counts a pixel as a point, so the page is laid out in
# pixels and scaled to paper size.
PAGE_WIDTH, PAGE_HEIGHT = 794, 1123
PAPER = pymupdf.paper_rect("a4")
PIXELS = {"pt": 96 / 72, "mm": 96 / 25.4, "cm": 96 / 2.54, "in": 96}

MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_IMAGE_PIXELS = 25_000_000
MAX_IMAGE_SIDE = 1600
MAX_IMAGES = 50
MAX_DEPTH = 40
MAX_QUOTES = 6
LONG_WORD = re.compile(r"\S{60,}")
MAX_SPAN = 50
RULE = re.compile(r"([^{}]+)\{([^{}]*)\}")
OWN_WIDTH = re.compile(r"(?<![\w-])width\s*:[^;]*;?", re.IGNORECASE)
PER_CENT = re.compile(r"(?<![\w-])width\s*:\s*([\d.]+)%", re.IGNORECASE)
IMAGE_FORMATS = ("PNG", "JPEG", "GIF", "WEBP", "BMP")

BASE_CSS = """
@page { margin: 38px 38px 57px; }
body { font-family: Helvetica, Arial, sans-serif; font-size: 16px; line-height: 1.4; }
table { border-collapse: collapse; }
td, th { padding: 4px 6px; vertical-align: top; }
th { text-align: left; }
table[border="1"] td, table[border="1"] th { border: 1px solid #000; }
.table { width: 100%; }
.table td, .table th { border-bottom: 1px solid #dee2e6; }
.table-bordered td, .table-bordered th { border: 1px solid #dee2e6; }
.text-center { text-align: center; }
.text-end, .text-right { text-align: right; }
.fw-bold { font-weight: bold; }
"""

# Parts of a page that have no meaning on paper.
DROPPED_TAGS = (
    "script",
    "noscript",
    "link",
    "base",
    "meta",
    "iframe",
    "frame",
    "frameset",
    "object",
    "embed",
    "applet",
    "video",
    "audio",
    "form",
    "input",
    "button",
)
FONT_SIZES = {"1": 10, "2": 13, "3": 16, "4": 18, "5": 24, "6": 32, "7": 48}

# The engine is not made for several threads at once, and mails are sent from threads.
_one_at_a_time = threading.Lock()


class PDFError(Exception):
    """The document could not be made."""


def html_to_pdf(html, *, page_numbers=True):
    """The bytes of the PDF."""
    try:
        markup, has_text = _prepared(html)
        with _one_at_a_time:
            return _laid_out(markup, has_text, page_numbers)
    except Exception as error:
        logger.exception("The PDF could not be made")
        raise PDFError(str(error)) from error


def image_source(file, fallback=""):
    """
    A picture as text for the ``src`` of an ``<img>``: of a file field, or else of the
    static file ``fallback``. Works in the browser and in a PDF.
    """
    content = None
    if file:
        try:
            with file.open("rb") as handle:
                content = handle.read(MAX_IMAGE_BYTES + 1)
        except Exception:
            logger.warning("The picture %s could not be read", file)
    return _as_data(content) or _as_data(_static_file(fallback)) or ""


def _laid_out(markup, has_text, page_numbers):
    pages = pymupdf.open(
        stream=markup.encode("utf-8", "replace"),
        filetype="html",
        width=PAGE_WIDTH,
        height=PAGE_HEIGHT,
    )
    source = pymupdf.open("pdf", pages.convert_to_pdf())
    if has_text and not any(page.get_text().strip() for page in source):
        # The engine leaves out what it cannot lay out, without an error.
        raise ValueError("nothing of the text could be laid out")
    source.subset_fonts()
    paper = pymupdf.open()
    for number in range(source.page_count):
        page = paper.new_page(width=PAPER.width, height=PAPER.height)
        if source[number].get_contents():
            page.show_pdf_page(page.rect, source, number)
        if page_numbers:
            page.insert_textbox(
                pymupdf.Rect(0, PAPER.height - 24, PAPER.width, PAPER.height - 8),
                f"{number + 1}/{source.page_count}",
                fontsize=8,
                align=pymupdf.TEXT_ALIGN_CENTER,
            )
    return paper.tobytes(garbage=3, deflate=True)


def _prepared(html):
    """
    The page with its pictures inside and without the parts that are not printed, and
    whether it has text.
    """
    soup = BeautifulSoup(html or "", "html.parser")
    for tag in soup.find_all(DROPPED_TAGS):
        if tag.name in ("form", "noscript"):
            tag.unwrap()
        else:
            tag.decompose()
    for number, image in enumerate(soup.find_all("img")):
        source = None
        if number < MAX_IMAGES:
            try:
                source = _picture(image.get("src") or "")
            except Exception:  # an address that cannot be read
                logger.warning("A picture of the document was left out")
        if source:
            image["src"] = source
        else:
            image.decompose()
    for tag in soup.find_all(style=True):
        tag["style"] = _in_pixels(tag["style"])
    for style in soup.find_all("style"):
        style.string = _in_pixels(style.string or "")
    _old_attributes(soup)
    _column_widths(soup)
    _flattened(soup)
    for text in soup.find_all(string=LONG_WORD):
        if text.parent.name not in ("style", "title"):
            text.replace_with(LONG_WORD.sub(_with_breaks, text))
    has_text = bool((soup.body or soup).get_text(strip=True))
    head = soup.head or soup
    base = soup.new_tag("style")
    base.string = BASE_CSS
    head.insert(0, base)
    return str(soup), has_text


def _flattened(soup):
    """
    Take away the wrapping of what is nested too deep. The engine drops it with its text,
    and a long chain of quoted mails leaves no width for the text.
    """
    depths = {id(soup): (0, 0)}
    for tag in soup.find_all(True):
        depth, quotes = depths[id(tag.parent)]
        quote = tag.name == "blockquote"
        if depth >= MAX_DEPTH or (quote and quotes >= MAX_QUOTES):
            depths[id(tag)] = (depth, quotes)
            tag["data-flat"] = ""
        else:
            depths[id(tag)] = (depth + 1, quotes + quote)
    for tag in soup.find_all(attrs={"data-flat": True}):
        del tag["data-flat"]
        if tag.name not in ("img", "br", "hr"):
            tag.unwrap()


def _with_breaks(word):
    """A long word, such as a web address, with places where the line can end."""
    return "\u200b".join(re.findall(r".{1,20}", word[0]))


def _in_pixels(css):
    """Lengths in points and millimetres as pixels; the engine takes them all alike."""
    return re.sub(
        r"(?<![\w.#])(\d+(?:\.\d+)?|\.\d+)(pt|mm|cm|in)\b",
        lambda found: f"{float(found[1]) * PIXELS[found[2].lower()]:.2f}px",
        css,
        flags=re.IGNORECASE,
    )


def _old_attributes(soup):
    """What mail editors still write as attributes: alignment, colours, ``<font>``."""

    def add(tag, rule):
        tag["style"] = f"{rule}; {tag.get('style', '')}"

    for tag in soup.find_all(align=True):
        if tag.name != "img" and tag["align"].lower() in ("left", "right", "center"):
            add(tag, f"text-align: {tag['align'].lower()}")
    for tag in soup.find_all(bgcolor=True):
        if re.fullmatch(r"#?\w+", tag["bgcolor"]):
            add(tag, f"background-color: {tag['bgcolor']}")
    for tag in soup.find_all("font"):
        if re.fullmatch(r"#?\w+", tag.get("color", "")):
            add(tag, f"color: {tag['color']}")
        if tag.get("size") in FONT_SIZES:
            add(tag, f"font-size: {FONT_SIZES[tag['size']]}px")
        tag.name = "span"
    for tag in soup.find_all("center"):
        add(tag, "text-align: center")
        tag.name = "div"


def _column_widths(soup):
    """
    Give every cell a width when a column has one in per cent, as a browser shares out
    the rest. The engine puts the text of the columns on top of each other otherwise.
    """
    of_sheets = {}
    for style in soup.find_all("style"):
        for names, rule in RULE.findall(style.string or ""):
            share = PER_CENT.search(rule)
            if not share:
                continue
            try:
                cells = soup.select(names.strip())
            except Exception:  # a selector for browsers only
                continue
            of_sheets.update({id(cell): share[1] for cell in cells})

    def share_of(cell):
        own = PER_CENT.search(cell.get("style", ""))
        attribute = re.fullmatch(r"\s*([\d.]+)%\s*", cell.get("width", ""))
        found = own or attribute
        try:
            return float(found[1] if found else of_sheets.get(id(cell)) or 0)
        except ValueError:
            return 0

    for table in soup.find_all("table"):
        rows, shares, count = [], {}, 0
        for row in table.find_all("tr"):
            if row.find_parent("table") is not table:
                continue
            column, cells = 0, []
            for cell in row.find_all(["td", "th"], recursive=False):
                span = str(cell.get("colspan", ""))
                span = min(int(span), MAX_SPAN) if span.isdecimal() and int(span) else 1
                if span == 1 and share_of(cell):
                    shares.setdefault(column, share_of(cell))
                cells.append((cell, column, span))
                column += span
            count = max(count, column)
            rows += cells
        if not shares:
            continue
        if not OWN_WIDTH.search(table.get("style", "")):
            size = re.fullmatch(r"\s*(\d+)(%?)\s*", table.get("width", ""))
            size = f"{size[1]}{size[2] or 'px'}" if size else "100%"
            table["style"] = f"width: {size}; {table.get('style', '')}".strip()
        others = count - len(shares)
        rest = max(100 - sum(shares.values()), 10 * others) / (others or 1)
        for cell, column, span in rows:
            width = sum(shares.get(column + i, rest) for i in range(span))
            style = OWN_WIDTH.sub("", cell.get("style", ""))
            cell["style"] = f"width: {min(width, 100):.1f}%; {style}".strip()
            del cell["width"]


def _picture(source):
    """The picture behind ``source`` as ``data:`` text, or None."""
    source = source.strip()
    if source.startswith("data:"):
        found = re.match(r"data:image/[\w.+-]+;base64,(.+)", source, re.DOTALL)
        if not found:
            return None
        try:
            return _as_data(base64.b64decode(found[1]))
        except ValueError:
            return None
    name = _media_name(source)
    if name:
        return _as_data(_media_file(name))
    if source.startswith(settings.STATIC_URL):
        return _as_data(_static_file(source[len(settings.STATIC_URL) :]))
    path = urlsplit(source).path if _is_own_address(source) else ""
    if path.startswith(settings.STATIC_URL):
        return _as_data(_static_file(path[len(settings.STATIC_URL) :]))
    return None


def _is_own_address(source):
    """A link to this site; the host of another site is not looked up."""
    parts = urlsplit(source)
    if not parts.netloc:
        return not parts.scheme
    from horilla.horilla_middlewares import _thread_locals

    request = getattr(_thread_locals, "request", None)
    try:
        return request is not None and parts.netloc == request.get_host()
    except Exception:  # a host that is not allowed
        return False


def _media_name(source):
    """The name in the media storage that ``source`` links to, or None."""
    if settings.MEDIA_URL and source.startswith(settings.MEDIA_URL):
        rest = source[len(settings.MEDIA_URL) :]
    elif _is_own_address(source) and urlsplit(source).path.startswith("/media/"):
        rest = urlsplit(source).path[len("/media/") :]
    else:
        return None
    name = unquote(re.split(r"[?#]", rest, maxsplit=1)[0])
    if not name or name.startswith("/") or ".." in name.split("/") or "\\" in name:
        return None
    return name


def _media_file(name):
    from base.media_access import is_open_media

    if not is_open_media(name):
        return None
    try:
        with default_storage.open(name, "rb") as handle:
            return handle.read(MAX_IMAGE_BYTES + 1)
    except Exception:
        logger.warning("The picture %s could not be read", name)
        return None


def _static_file(name):
    try:
        path = finders.find(
            unquote(re.split(r"[?#]", name or "", maxsplit=1)[0]) or "-"
        )
        if not path:
            return None
        with open(path, "rb") as handle:
            return handle.read(MAX_IMAGE_BYTES + 1)
    except Exception:  # a folder, or a name outside the static files
        logger.warning("The picture %s could not be read", name)
        return None


def _as_data(content):
    """A picture of one of ``IMAGE_FORMATS`` as PNG; None for something else."""
    if not content or len(content) > MAX_IMAGE_BYTES:
        return None
    try:
        with Image.open(io.BytesIO(content), formats=IMAGE_FORMATS) as image:
            if image.width * image.height > MAX_IMAGE_PIXELS:
                return None
            image.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE))
            picture = image.convert("RGBA")
        buffer = io.BytesIO()
        picture.save(buffer, "PNG")
    except Exception:
        return None
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()
