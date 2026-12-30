"""
Limits for what a request may bring along or ask for: the size of a file, the
pixels of a picture, the pages of a PDF, the rows and columns of a sheet and
the length of a period.

A small file can need a lot of memory once it is opened. The functions here
look at the size and at the header first, and refuse with `UploadRefused`
before anything is decoded. The message of the refusal is meant for the person
who sent the file.

Every number is a setting with an environment variable of the same name, see
`DEFAULTS`. A test changes them with `override_settings`.
"""

import csv
import io
import os
import re
import zipfile
from functools import lru_cache
from xml.parsers import expat

from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

MB = 1024 * 1024

DEFAULTS = {
    # Any file that is attached to a record.
    "HORILLA_MAX_UPLOAD_MB": 50,
    # Profile photos and other pictures.
    "HORILLA_MAX_IMAGE_MB": 10,
    "HORILLA_MAX_IMAGE_PIXELS": 60_000_000,
    # Photos for face recognition: these are decoded completely.
    "HORILLA_MAX_FACE_PIXELS": 25_000_000,
    "HORILLA_MAX_RESUME_MB": 20,
    "HORILLA_MAX_RESUME_PAGES": 100,
    # Sheets that are imported.
    "HORILLA_MAX_SHEET_MB": 20,
    "HORILLA_MAX_SHEET_ROWS": 200_000,
    "HORILLA_MAX_SHEET_COLUMNS": 1_000,
    "HORILLA_MAX_SHEET_CELLS": 10_000_000,
    # What an .xlsx file, which is a zip archive, may unpack to.
    "HORILLA_MAX_SHEET_UNPACKED_MB": 300,
    # The longest period a chart is worked out for.
    "HORILLA_MAX_PERIOD_DAYS": 3_660,
}

# The picture types a browser shows and Pillow reads. No SVG: that is a document.
PHOTO_FORMATS = ("JPEG", "PNG", "GIF", "WEBP", "BMP", "TIFF")
PHOTO_EXTENSIONS = (
    "", ".jpg", ".jpeg", ".jfif", ".mpo", ".png", ".gif", ".webp", ".bmp", ".tif", ".tiff",
)  # fmt: skip

SHEET_UNREADABLE = _(
    "The file could not be read. Please upload a valid .xlsx or .csv file."
)
SHEET_ONLY_CHART = _(
    "The file has a sheet that only holds a chart. Delete that sheet, or save the "
    "sheet with the data as a file of its own, and try again."
)


class UploadRefused(ValidationError):
    """A file that is not accepted. `str()` is the text to show."""

    def __str__(self):
        return str(self.messages[0])


def upload_refusal(error):
    """The `UploadRefused` in a validation error, which may be about several fields."""
    if not isinstance(error, ValidationError):
        return None
    return next(
        (e for e in _single_errors(error) if isinstance(e, UploadRefused)), None
    )


def _single_errors(error):
    if hasattr(error, "error_dict"):
        return [e for errors in error.error_dict.values() for e in errors]
    return error.error_list


def limit(name):
    return getattr(settings, name, DEFAULTS[name])


# --- size -----------------------------------------------------------------


def _size(file):
    if isinstance(file, (bytes, bytearray)):
        return len(file)
    return file.size


def check_size(file, name="HORILLA_MAX_UPLOAD_MB"):
    """Refuse a file above the size limit `name`."""
    most = limit(name)
    if _size(file) > most * MB:
        raise UploadRefused(
            _("The file is too large. The limit is %(size)s MB."),
            params={"size": most},
        )


def sized_files(files, name):
    """
    All files a request sends under one name, each within the size limit. Checked before
    the first one is stored or read, so nothing is left half done.
    """
    found = files.getlist(name)
    for file in found:
        check_size(file)
    return found


def say_refused_files(request, form):
    """
    A message for every error of the file fields of a form. For a page that does not
    show these errors next to the field.
    """
    from django.contrib import messages
    from django.forms import FileField

    for name, errors in form.errors.items():
        if isinstance(form.fields.get(name), FileField):
            for error in errors:
                messages.error(request, error)


def is_new_file(file):
    """Whether a value of a file field is an upload that is not stored yet."""
    return bool(file) and not getattr(file, "_committed", True)


def new_file_errors(instance, exclude=()):
    """{field name: error} for the new files of a record above the size limit."""
    from django.db.models import FileField, ImageField

    errors = {}
    for field in instance._meta.concrete_fields:
        if not isinstance(field, FileField) or field.name in exclude:
            continue
        # Read from the instance, not through the descriptor: that may load the row.
        file = instance.__dict__.get(field.attname)
        if hasattr(file, "_committed"):
            new = is_new_file(file)
        else:
            # An upload that was just assigned; a name is a stored file.
            new = bool(file) and hasattr(file, "size")
        if new:
            picture = isinstance(field, ImageField)
            try:
                check_size(file, f"HORILLA_MAX_{'IMAGE' if picture else 'UPLOAD'}_MB")
            except UploadRefused as refused:
                errors[field.name] = refused
    return errors


def check_saved_files(sender, instance, raw=False, **kwargs):
    """
    Before any record is saved: the size of its new files. The models of Horilla look at
    it in `clean_fields` as well, a plain Django model only here. `bulk_create` does not
    come by; a caller uses `sized_files`.
    """
    if not raw and (errors := new_file_errors(instance)):
        raise ValidationError(errors)


def _start(file, count):
    """The first bytes of a file; its position stays where it was."""
    if isinstance(file, (bytes, bytearray)):
        return bytes(file[:count])
    position = file.tell()
    file.seek(0)
    try:
        return file.read(count)
    finally:
        file.seek(position)


# --- pictures -------------------------------------------------------------


def image_header(file, formats=PHOTO_FORMATS):
    """(format, width, height) from the header, or None when it is no such picture."""
    from PIL import Image

    if isinstance(file, (bytes, bytearray)):
        file = io.BytesIO(file)
    position = file.tell()
    file.seek(0)
    try:
        # `open` reads the header only. Pillow refuses very large pictures itself.
        with Image.open(file, formats=formats) as image:
            return image.format, image.width, image.height
    except Image.DecompressionBombError:
        return "", 1_000_000, 1_000_000
    except Exception:  # noqa: BLE001 - Pillow has many ways to say "not a picture"
        return None
    finally:
        file.seek(position)


def check_pixels(width, height, name="HORILLA_MAX_IMAGE_PIXELS"):
    most = limit(name)
    if width * height > most:
        raise UploadRefused(
            _("The picture is too large. The limit is %(pixels)s megapixels."),
            params={"pixels": round(most / 1_000_000, 1)},
        )


def check_photo(file):
    """Refuse a photo that is too large or is not a picture of a usual type."""
    check_size(file, "HORILLA_MAX_IMAGE_MB")
    header = image_header(file)
    extension = os.path.splitext(getattr(file, "name", "") or "")[1].lower()
    if header is None or extension not in PHOTO_EXTENSIONS:
        raise UploadRefused(
            _("Upload a photo as a JPG, PNG, GIF, WEBP, BMP or TIFF file.")
        )
    check_pixels(header[1], header[2])


# --- PDF ------------------------------------------------------------------


def check_pdf(file, name="HORILLA_MAX_RESUME_MB"):
    """Refuse a file that is too large or does not start like a PDF."""
    check_size(file, name)
    # The marker may follow a few other bytes; readers look at the first 1024.
    if b"%PDF-" not in _start(file, 1024):
        raise UploadRefused(_("File must be a PDF."))


def check_pages(count, name="HORILLA_MAX_RESUME_PAGES"):
    most = limit(name)
    if count > most:
        raise UploadRefused(
            _("The PDF has too many pages. The limit is %(pages)s pages."),
            params={"pages": most},
        )


# --- sheets ---------------------------------------------------------------

# The last row and column of a worksheet in the .xlsx format.
LAST_ROW, LAST_COLUMN = 1_048_576, 16_384
# Empty cells, which only carry a format, are counted more generously.
BLANK_FACTOR = 4
# Commas in one row of a CSV file, those inside quoted texts included.
COMMAS_PER_COLUMN = 20
# Elements of a part, on top of those its cells may need.
MORE_ELEMENTS = 100_000
# Elements in the workbook, its relationships and its list of parts.
MOST_ENTRIES = 100_000
# Worksheets in one workbook.
MOST_SHEETS = 300

_CONTENT_TYPES = "[Content_Types].xml"
# With the separator of the parser: an element is called "namespace name".
_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main "
_ROW = _MAIN + "row"
_VALUES = {_MAIN + "v", _MAIN + "is", _MAIN + "f"}
_REFERENCE = re.compile(r"([A-Za-z]{1,3})([0-9]{1,7})")


def _sheet_too_large():
    return UploadRefused(
        _(
            "The sheet is too large. At most %(rows)s rows and %(columns)s columns "
            "can be imported at once. Remove empty columns or split the file."
        ),
        params={
            "rows": limit("HORILLA_MAX_SHEET_ROWS"),
            "columns": limit("HORILLA_MAX_SHEET_COLUMNS"),
        },
    )


def _check_table(rows, columns):
    """`rows` includes the header."""
    if (
        rows > limit("HORILLA_MAX_SHEET_ROWS") + 1
        or columns > limit("HORILLA_MAX_SHEET_COLUMNS")
        or rows * columns > limit("HORILLA_MAX_SHEET_CELLS")
    ):
        raise _sheet_too_large()


def _number(digits, most):
    """A row number: plain digits from 1 to `most`."""
    if not (digits.isascii() and digits.isdigit() and len(digits) <= 7):
        raise UploadRefused(SHEET_UNREADABLE)
    number = int(digits)
    if not 1 <= number <= most:
        raise UploadRefused(SHEET_UNREADABLE)
    return number


@lru_cache(maxsize=2048)
def _column_number(letters):
    number = 0
    for letter in letters.upper():
        number = number * 26 + ord(letter) - 64
    if number > LAST_COLUMN:
        raise UploadRefused(SHEET_UNREADABLE)
    return number


class _ElementMeter:
    """Counts the elements of a part of the workbook that is no worksheet."""

    def __init__(self, most=None):
        self.elements = 0
        self.most = most or (
            limit("HORILLA_MAX_SHEET_CELLS") * BLANK_FACTOR + MORE_ELEMENTS
        )

    def start(self, tag, attributes):
        self.elements += 1
        if self.elements > self.most:
            raise _sheet_too_large()

    def end(self, tag):
        pass


class _WorksheetMeter(_ElementMeter):
    """
    Walks the XML of one worksheet and stops as soon as it is too large. It
    counts rows and cells the way openpyxl does: every element in a row is a
    cell, and a number that is left out is the next one. What counts is the
    last row and column that hold a value: a reader fills the table up to there.
    """

    def __init__(self):
        super().__init__()
        self.depth = self.row_depth = 0
        self.row = self.column = 0
        self.last_row = self.last_column = 0
        self.passed = 0  # cells a reader walks over, empty ones included
        self.most_passed = limit("HORILLA_MAX_SHEET_CELLS") * BLANK_FACTOR

    def start(self, tag, attributes):
        super().start(tag, attributes)
        self.depth += 1
        given = attributes.get("r")
        if tag == _ROW:
            if self.row_depth:
                raise UploadRefused(SHEET_UNREADABLE)  # a row inside a row
            row = self.row + 1 if given is None else _number(given, LAST_ROW)
            # Rows that are left out are walked over as well.
            self.passed += max(row - self.row, 1)
            self.row, self.column, self.row_depth = row, 0, self.depth
        elif self.row_depth and self.depth == self.row_depth + 1:
            before = self.column
            if given:
                reference = _REFERENCE.fullmatch(given)
                if reference is None:
                    raise UploadRefused(SHEET_UNREADABLE)
                _number(reference[2], LAST_ROW)
                self.column = _column_number(reference[1])
            else:
                self.column += 1
            self.passed += max(self.column - before, 1)
        elif self.row_depth and tag in _VALUES:
            if self.row > self.last_row or self.column > self.last_column:
                self.last_row = max(self.last_row, self.row)
                self.last_column = max(self.last_column, self.column)
                _check_table(self.last_row, self.last_column)
            return
        else:
            return
        if self.passed > self.most_passed:
            raise _sheet_too_large()

    def end(self, tag):
        if self.depth == self.row_depth:
            self.row_depth = 0
        self.depth -= 1


def _refuse_document_type(*_arguments):
    raise UploadRefused(SHEET_UNREADABLE)


def _check_encoding(_version, encoding, _standalone):
    if encoding and encoding.lower() not in ("utf-8", "utf-16"):
        raise UploadRefused(SHEET_UNREADABLE)


def _walk(archive, name, start, end=None, strict=True):
    """
    Give each element of a part to `start` and `end`, without keeping it. A
    part that openpyxl reads is `strict`: plain XML in the usual encodings, so
    that its parser cannot see something else in it than this one.
    """
    parser = expat.ParserCreate(namespace_separator=" ")
    parser.StartElementHandler = start
    if end:
        parser.EndElementHandler = end
    if strict:
        parser.StartDoctypeDeclHandler = _refuse_document_type
        parser.XmlDeclHandler = _check_encoding
    with archive.open(name) as part:
        while chunk := part.read(MB):
            parser.Parse(chunk)
        parser.Parse(b"", True)


def _check_entries(archive, name):
    """A small part, which openpyxl reads as a whole to find the worksheets."""
    _walk(archive, name, _ElementMeter(MOST_ENTRIES).start)


def _worksheet_parts(archive, names):
    """
    (worksheets, other parts openpyxl reads, links to other files) of an .xlsx
    file. Which part is a worksheet is written in the workbook and its
    relationships, and openpyxl itself is asked for it: no other reading of
    these parts can be sure to give the same answer. No cell is loaded.
    """
    from openpyxl.packaging.manifest import Manifest
    from openpyxl.packaging.relationship import get_rels_path
    from openpyxl.reader.excel import _find_workbook_part
    from openpyxl.reader.workbook import WorkbookParser
    from openpyxl.xml.constants import ARC_CORE, ARC_CUSTOM, ARC_STYLE, SHARED_STRINGS
    from openpyxl.xml.functions import fromstring

    _check_entries(archive, _CONTENT_TYPES)
    manifest = Manifest.from_tree(fromstring(archive.read(_CONTENT_TYPES)))
    workbook = _find_workbook_part(manifest).PartName[1:]
    _check_entries(archive, workbook)
    _check_entries(archive, get_rels_path(workbook))
    parser = WorkbookParser(archive, workbook, keep_links=False)
    parser.parse()
    relations = [relation for _sheet, relation in parser.find_sheets()]
    # openpyxl loads such a sheet with all its drawings, charts and pictures.
    if any("chartsheet" in relation.Type for relation in relations):
        raise UploadRefused(SHEET_ONLY_CHART)
    targets = [relation.target for relation in relations]
    sheets = set(targets)
    # openpyxl reads a part again for every entry that names it.
    if len(targets) > MOST_SHEETS or len(sheets) < len(targets):
        raise UploadRefused(SHEET_UNREADABLE)
    sheets &= names

    others = {ARC_CORE, ARC_CUSTOM, ARC_STYLE}
    others |= {name for name in names if name.endswith(".rels")}
    links = set()
    for part in manifest.Override:
        if part.ContentType == SHARED_STRINGS:
            others.add(part.PartName[1:])
        elif part.ContentType.endswith(".externalLink+xml"):
            links.add(part.PartName[1:])
    return sheets, (others & names) - sheets, links - sheets


def _check_workbook(content):
    """Refuse an .xlsx file that unpacks to more than a sheet may have."""
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            # The archive reader never gives more than the size named here.
            if sum(member.file_size for member in archive.infolist()) > (
                limit("HORILLA_MAX_SHEET_UNPACKED_MB") * MB
            ):
                raise _sheet_too_large()
            names = set(archive.namelist())
            sheets, others, links = _worksheet_parts(archive, names)
            if not sheets:
                raise UploadRefused(SHEET_UNREADABLE)
            for name in names:
                # A copy of cells of another file is no sheet to import: its rows
                # may be anywhere.
                meter = _ElementMeter() if name in links else _WorksheetMeter()
                strict = name in sheets or name in others
                try:
                    _walk(archive, name, meter.start, meter.end, strict)
                except expat.ExpatError:
                    if strict:
                        raise
                    continue  # a picture or another part that is not XML
    except UploadRefused:
        raise
    except Exception as error:  # noqa: BLE001 - a damaged archive
        raise UploadRefused(SHEET_UNREADABLE) from error


def _check_csv(text):
    """
    Refuse a CSV text with too many rows, columns or cells. One pass with the
    rules of the readers: a text in quotes may hold commas and line breaks, and
    a line ends with CR, LF or both. No row is kept.
    """
    # The module stops at 131,072 characters in one cell, for the whole process. The size of
    # the file is the limit here. Always the same number, so requests do not disturb another.
    csv.field_size_limit(
        max(csv.field_size_limit(), limit("HORILLA_MAX_SHEET_MB") * MB)
    )
    most = limit("HORILLA_MAX_SHEET_COLUMNS") * COMMAS_PER_COLUMN
    commas = 0  # since the last complete row

    def lines():
        nonlocal commas
        for line in io.TextIOWrapper(
            io.BytesIO(text.encode()), encoding="utf-8", newline=""
        ):
            commas += line.count(",")
            if commas > most:
                raise _sheet_too_large()
            yield line

    rows = columns = last_row = 0
    try:
        for row in csv.reader(lines()):
            commas = 0
            rows += 1
            if len(row) > columns or rows > last_row:
                # Shorter rows are filled up to the widest one.
                columns = max(columns, len(row))
                _check_table(rows, columns)
                last_row = min(
                    limit("HORILLA_MAX_SHEET_ROWS") + 1,
                    limit("HORILLA_MAX_SHEET_CELLS") // max(columns, 1),
                )
    except csv.Error as error:
        raise UploadRefused(SHEET_UNREADABLE) from error


def csv_text(file, errors="ignore"):
    """
    The text of an uploaded CSV file, checked, for a reader of its own. The
    reader takes this text and not the bytes of the file: bytes that are not
    UTF-8 are left out here, which can change where a text in quotes ends.
    """
    check_size(file, "HORILLA_MAX_SHEET_MB")
    file.seek(0)
    try:
        text = file.read().decode("utf-8", errors=errors)
    except UnicodeDecodeError as error:
        raise UploadRefused(SHEET_UNREADABLE) from error
    # A quote right after a byte order mark would not be seen as a quote.
    text = text.lstrip("\ufeff")
    _check_csv(text)
    return text


def sheet_content(file):
    """The bytes of an uploaded .xlsx file, checked."""
    check_size(file, "HORILLA_MAX_SHEET_MB")
    file.seek(0)
    content = file.read()
    if not content.startswith(b"PK\x03\x04"):
        raise UploadRefused(SHEET_UNREADABLE)
    _check_workbook(content)
    return content


def open_workbook(file):
    """
    An uploaded .xlsx file as a workbook of openpyxl, checked. For a page that
    reads the cells itself: it takes the rows of a sheet from `worksheet_rows`.
    """
    from openpyxl import load_workbook

    content = sheet_content(file)
    try:
        # The links to other files are not checked, so they are not read either.
        return load_workbook(
            io.BytesIO(content), read_only=True, data_only=True, keep_links=False
        )
    except Exception as error:  # noqa: BLE001 - whatever openpyxl says about it
        raise UploadRefused(SHEET_UNREADABLE) from error


def worksheet_rows(sheet):
    """
    The rows of a worksheet from `open_workbook`, as tuples of values without
    the empty cells at the end. Empty rows after the last value are left out. Raises `UploadRefused` at the limits of a sheet.
    """
    # The size a sheet says about itself is not checked.
    sheet.reset_dimensions()
    most = limit("HORILLA_MAX_SHEET_CELLS") * BLANK_FACTOR
    passed = blank = widest = 0
    for number, row in enumerate(sheet.iter_rows(values_only=True), start=1):
        passed += len(row) + 1
        if passed > most:
            raise _sheet_too_large()
        width = len(row)
        while width and row[width - 1] is None:
            width -= 1
        if not width:
            blank += 1
            continue
        widest = max(widest, width)
        _check_table(number, widest)
        for _index in range(blank):
            yield ()
        blank = 0
        yield row[:width]


def read_sheet(file, is_csv=None, **options):
    """
    An uploaded .xlsx or .csv file as a pandas table; `options` go to pandas.
    Raises `UploadRefused`, with a text to show, for a file that is too large
    or cannot be read. Without `is_csv` the file name decides.
    """
    import pandas as pd

    if is_csv is None:
        is_csv = os.path.splitext(file.name or "")[1].lower() == ".csv"
    if is_csv:
        content, reader = csv_text(file, errors="strict").encode(), pd.read_csv
    else:
        content, reader = sheet_content(file), pd.read_excel
        options = {"engine": "openpyxl", **options}
    try:
        table = reader(io.BytesIO(content), **options)
    except Exception as error:  # noqa: BLE001 - whatever pandas says about the file
        raise UploadRefused(SHEET_UNREADABLE) from error
    _check_table(len(table) + 1, len(table.columns))
    return table
