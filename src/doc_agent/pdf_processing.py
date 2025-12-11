from __future__ import annotations

import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from pypdf import PdfReader, PdfWriter

from .config import Settings
from .errors import PdfProcessingError


@dataclass(slots=True)
class PdfChunk:
    """Represents a physically separated PDF chunk."""

    path: Path
    index: int  # 0-based chunk index in original order
    start_page: int  # 1-based inclusive
    end_page: int  # 1-based inclusive
    # Keep a reference to the TemporaryDirectory so that chunk files
    # stay valid for the lifetime of the chunks.
    tmpdir_obj: object | None = None


def _run_ghostscript(
    input_path: Path,
    output_path: Path,
    ghostscript_bin: str,
) -> None:
    cmd = [
        ghostscript_bin,
        "-sDEVICE=pdfwrite",
        "-dCompatibilityLevel=1.4",
        "-dPDFSETTINGS=/ebook",
        "-dNOPAUSE",
        "-dQUIET",
        "-dBATCH",
        f"-sOutputFile={str(output_path)}",
        str(input_path),
    ]
    try:
        completed = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
    except OSError as exc:
        raise PdfProcessingError(f"Failed to invoke Ghostscript: {exc}") from exc

    if completed.returncode != 0:
        raise PdfProcessingError(
            f"Ghostscript failed with code {completed.returncode}: {completed.stderr.decode(errors='ignore')}"
        )

    if not output_path.exists() or output_path.stat().st_size == 0:
        raise PdfProcessingError("Ghostscript produced no output or empty file")


def _maybe_compress_pdf(path: Path, settings: Settings) -> Path:
    size_mb = path.stat().st_size / (1024 * 1024)
    if size_mb <= settings.max_file_mb:
        return path

    if not settings.ghostscript_bin:
        raise PdfProcessingError(
            f"Input file is {size_mb:.2f} MB which exceeds MAX_FILE_MB={settings.max_file_mb}, "
            "but GHOSTSCRIPT_BIN is not configured."
        )

    with tempfile.TemporaryDirectory(prefix="agent_compress_") as tmpdir:
        tmp_out = Path(tmpdir) / "compressed.pdf"
        _run_ghostscript(path, tmp_out, settings.ghostscript_bin)

        # Move compressed file next to original for easier inspection/debugging if needed.
        final_path = path.with_suffix(".compressed.pdf")
        shutil.move(str(tmp_out), final_path)
        return final_path


def count_pages(path: Path) -> int:
    try:
        reader = PdfReader(str(path))
        return len(reader.pages)
    except Exception as exc:  # noqa: BLE001
        raise PdfProcessingError(f"Failed to count pages for {path}: {exc}") from exc


def split_pdf(path: Path, settings: Settings) -> list[PdfChunk]:
    """
    Compress (if needed) and split the PDF into chunks with at most `settings.chunk_page_limit` pages.

    Returns a list of PdfChunk objects in original page order.
    """
    compressed_path = _maybe_compress_pdf(path, settings)

    try:
        reader = PdfReader(str(compressed_path))
    except Exception as exc:  # noqa: BLE001
        raise PdfProcessingError(f"Failed to read PDF: {exc}") from exc

    total_pages = len(reader.pages)
    if total_pages == 0:
        # We still return a single empty chunk to keep downstream logic simple.
        return []

    chunks: list[PdfChunk] = []
    tmpdir_obj = tempfile.TemporaryDirectory(prefix="agent_chunks_")
    tmpdir = Path(tmpdir_obj.name)

    page_limit = settings.chunk_page_limit
    index = 0
    for start in range(0, total_pages, page_limit):
        end = min(start + page_limit, total_pages)
        writer = PdfWriter()
        for page_idx in range(start, end):
            writer.add_page(reader.pages[page_idx])

        chunk_path = tmpdir / f"chunk_{index:04d}.pdf"
        with chunk_path.open("wb") as f:
            writer.write(f)

        chunks.append(
            PdfChunk(
                path=chunk_path,
                index=index,
                start_page=start + 1,
                end_page=end,
            )
        )
        index += 1

    # Attach the TemporaryDirectory object to the first chunk so it is kept alive
    # for the lifetime of the chunks list. The caller is not expected to rely on
    # these files persisting beyond the process lifetime.
    if chunks:
        chunks[0].tmpdir_obj = tmpdir_obj

    return chunks
