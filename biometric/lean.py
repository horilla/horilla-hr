"""
Starts a background worker (live capture, scheduler) without loading what it never uses.

Every app adds its URLs to the project when Django starts, which imports every view of the project, the PDF and
resume libraries with them: about 130 MB a worker never touches. Here those URL files are imported on first use
instead, and the PDF library is left out. Run as ``python -m biometric.lean <command>``.
"""

import os
import sys
import types

# these two define an app_name, which only the real include() can read
EAGER = {"notifications.urls", "horilla_theme.urls"}


def apply():
    """Defers the URL imports and stubs the PDF writer; call before ``django.setup()``."""
    import django.urls
    import django.urls.conf

    real = django.urls.conf.include

    def include(arg, namespace=None):
        if isinstance(arg, str) and arg not in EAGER:
            return (
                arg,
                None,
                namespace,
            )  # the resolver imports the module the first time a URL is looked up
        return real(arg, namespace)

    django.urls.include = django.urls.conf.include = include

    def unavailable(*args, **kwargs):
        raise RuntimeError("PDF output is not available in a background worker")

    pisa = types.ModuleType("xhtml2pdf.pisa")
    pisa.CreatePDF = pisa.pisaDocument = unavailable
    package = types.ModuleType("xhtml2pdf")
    package.pisa = pisa
    sys.modules.setdefault("xhtml2pdf", package)
    sys.modules.setdefault("xhtml2pdf.pisa", pisa)


def main(command):
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "horilla.settings")
    apply()
    from django.core.management import execute_from_command_line

    execute_from_command_line(["manage.py", command])


if __name__ == "__main__":
    main(sys.argv[1])
