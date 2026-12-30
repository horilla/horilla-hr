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
import zipfile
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


class _NotAWorksheet(Exception):
    pass


class _WorksheetMeter:
    """
    Walks the XML of one worksheet and stops as soon as it is too large. What
    counts is the last row and column that hold a value: a reader fills the
    table up to there. Empty cells, which only carry a format, are counted
    more generously.
    """

    BLANK_FACTOR = 10

    def __init__(self):
        self.row = self.column = 0
        self.last_row = self.last_column = 0
        self.passed = 0  # cells a reader walks over, empty ones included
        self.root_seen = False
        self.most = limit("HORILLA_MAX_SHEET_CELLS") * self.BLANK_FACTOR

    def _check_passed(self):
        if self.passed + self.column > self.most:
            raise _sheet_too_large()

    @staticmethod
    def _column_number(reference):
        number = 0
        for letter in reference:
            if not "A" <= letter <= "Z":
                break
            number = number * 26 + ord(letter) - 64
        return number

    def start(self, tag, attributes):
        tag = tag.rpartition(":")[2]
        if not self.root_seen:
            if tag != "worksheet":
                raise _NotAWorksheet
            self.root_seen = True
        elif tag == "row":
            given = attributes.get("r", "")
            row = int(given) if given.isdigit() else self.row + 1
            # Rows that are left out are walked over as well.
            self.passed += self.column + max(row - self.row, 1)
            self.row, self.column = row, 0
            self._check_passed()
        elif tag == "c":
            given = self._column_number(attributes.get("r", "").upper())
            self.column = given or self.column + 1
            self._check_passed()
        elif tag in ("v", "is", "f"):
            if self.row > self.last_row or self.column > self.last_column:
                self.last_row = max(self.last_row, self.row)
                self.last_column = max(self.last_column, self.column)
                _check_table(self.last_row, self.last_column)


def _check_workbook(content):
    """Refuse an .xlsx file that unpacks to more than a sheet may have."""
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            members = archive.infolist()
            # The archive reader never gives more than the size named here.
            if sum(member.file_size for member in members) > (
                limit("HORILLA_MAX_SHEET_UNPACKED_MB") * MB
            ):
                raise _sheet_too_large()
            for member in members:
                parser = expat.ParserCreate()
                parser.StartElementHandler = _WorksheetMeter().start
                try:
                    with archive.open(member) as part:
                        while chunk := part.read(MB):
                            parser.Parse(chunk)
                except (_NotAWorksheet, expat.ExpatError):
                    continue  # another part of the workbook, or not XML
    except UploadRefused:
        raise
    except Exception as error:  # noqa: BLE001 - a damaged archive
        raise UploadRefused(SHEET_UNREADABLE) from error


def _csv_shape(content):
    """(lines, columns) of a CSV file, without making a table of it."""
    most = limit("HORILLA_MAX_SHEET_COLUMNS")
    columns = 1
    for line in io.BytesIO(content):
        commas = line.count(b",")
        if commas < columns:
            continue
        if most <= commas < 20 * most:
            # Commas inside a quoted text are not columns.
            try:
                commas = len(next(csv.reader([line.decode("latin-1")]))) - 1
            except (csv.Error, StopIteration):
                pass
        columns = max(columns, commas + 1)
        if columns > most:
            break
    return content.count(b"\n") + 1, columns


def csv_content(file):
    """The bytes of an uploaded CSV file, checked, for a reader of its own."""
    check_size(file, "HORILLA_MAX_SHEET_MB")
    file.seek(0)
    content = file.read()
    _check_table(*_csv_shape(content))
    return content


def sheet_content(file):
    """
    The bytes of an uploaded .xlsx file, checked. For a reader of its own, which
    should open them with `read_only=True` and call `reset_dimensions()`: the
    size a sheet says about itself is not checked.
    """
    check_size(file, "HORILLA_MAX_SHEET_MB")
    file.seek(0)
    content = file.read()
    if content[:2] == b"PK":
        _check_workbook(content)
    return content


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
        check_size(file, "HORILLA_MAX_SHEET_MB")
        file.seek(0)
        content = file.read()
        lines, columns = _csv_shape(content)
        # A text in quotes may go over several lines, so the rows are counted later.
        rows = limit("HORILLA_MAX_SHEET_ROWS") + 1
        _check_table(min(lines, rows), columns)
        reader, options = pd.read_csv, {"nrows": rows, **options}
    else:
        content = sheet_content(file)
        reader = pd.read_excel
        if content[:2] == b"PK":
            options = {"engine": "openpyxl", **options}
    try:
        table = reader(io.BytesIO(content), **options)
    except Exception as error:  # noqa: BLE001 - whatever pandas says about the file
        raise UploadRefused(SHEET_UNREADABLE) from error
    if len(table) > limit("HORILLA_MAX_SHEET_ROWS"):
        raise _sheet_too_large()
    return table
