"""
The process that reads the text of one resume, started by ``resume_pdf.read_resume``
with a plain Python: no Django, no settings, no environment, no database connection.

The order is one line of JSON, then the PDF. A small file can hold a page that unpacks to
a very large one, so the time and the memory are limited before it is opened.
"""

import json
import os
import sys


def _limits():
    """horilla/process_limits.py, by its path: this process has no project to import."""
    from importlib.machinery import SourceFileLoader
    from types import ModuleType

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(root, "horilla", "process_limits.py")
    module = ModuleType("process_limits")
    SourceFileLoader("process_limits", path).exec_module(module)
    return module


def _spans(pages, flags, most):
    """[text, font size] of each piece of text, up to ``most`` characters."""
    found = []
    length = 0
    for page in pages:
        # Without the pictures of the page: only its text is used.
        for block in page.get_text("dict", flags=flags)["blocks"]:
            for line in block.get("lines", ()):
                for span in line["spans"]:
                    length += len(span["text"])
                    if length > most:
                        return found
                    if span["text"]:
                        found.append([span["text"], span["size"]])
    return found


def _text(pages, most):
    chunks = []
    length = 0
    for page in pages:
        chunks.append(page.get_text())
        length += len(chunks[-1])
        if length > most:
            break
    return "\n".join(chunks)[:most]


def _answer(pymupdf, content, order):
    try:
        document = pymupdf.open(stream=content, filetype="pdf")
    except MemoryError:
        raise
    except Exception:  # noqa: BLE001 - the many ways a PDF is damaged
        return {"unreadable": True}
    if document.needs_pass:
        return {"password": True}
    answer = {"pages": len(document)}
    if len(document) <= order["most_pages"]:
        if order["fonts"]:
            answer["spans"] = _spans(
                document, pymupdf.TEXTFLAGS_TEXT, order["most_text"]
            )
        else:
            answer["text"] = _text(document, order["most_text"])
    return answer


def _warm_up(pymupdf):
    """Load what reading a page loads, while this process may still open files."""
    page = pymupdf.open().new_page()
    page.insert_text((72, 72), "a")
    page.get_text()
    page.get_text("dict")


def main():
    order = json.loads(sys.stdin.buffer.readline())
    content = sys.stdin.buffer.read()
    # The one package that is needed, after the standard library.
    sys.path.append(order["packages"])
    import pymupdf

    _warm_up(pymupdf)
    limits = _limits()
    limits.start_timer(order["seconds"])
    limits.limit_process(order["memory_mb"], order["seconds"])
    try:
        answer = _answer(pymupdf, content, order)
    except Exception:  # noqa: BLE001 - whatever a damaged page causes
        answer = {"unreadable": True}
    sys.stdout.write(json.dumps(answer))
    sys.stdout.flush()


if __name__ == "__main__":
    main()
