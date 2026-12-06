from __future__ import annotations

import shutil
import subprocess


def pdf_to_text(path: str, backend: str | None = None) -> str:
    """Text of a PDF, pages separated by form feed. Prefers poppler's pdftotext
    (-layout); falls back to pypdf. `backend` forces one for testing."""
    if backend in (None, "pdftotext") and shutil.which("pdftotext"):
        r = subprocess.run(["pdftotext", "-layout", path, "-"], capture_output=True, text=True, check=True)
        return r.stdout
    try:
        from pypdf import PdfReader
    except ImportError as e:  # pragma: no cover
        raise RuntimeError("Reading PDFs needs either `pdftotext` (poppler) or `pip install pypdf`") from e
    pages = []
    for p in PdfReader(path).pages:
        try:
            pages.append(p.extract_text(extraction_mode="layout"))
        except TypeError:  # older pypdf
            pages.append(p.extract_text())
    return "\f".join(pages)
