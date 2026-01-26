from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Tuple

from azure.ai.documentintelligence.models import AnalyzeResult, DocumentPage, DocumentTable

from .azure_client import AzureLayoutClient
from .config import Settings, load_settings
from .errors import AgentError, InputError
from .pdf_processing import PdfChunk, split_pdf
from .table_normalizer import normalize_table


def _validate_input_path(path: Path) -> None:
    if not path.exists():
        raise InputError(f"Input file not found: {path}")
    if not path.is_file():
        raise InputError(f"Input path is not a file: {path}")


def _detect_file_type(path: Path) -> str:
    """
    Detect whether the input is a PDF or an image using magic bytes.

    Returns:
        "pdf" or "image"

    Raises:
        InputError if the file type is unsupported.
    """
    try:
        with path.open("rb") as f:
            header = f.read(8)
    except OSError as exc:
        raise InputError(f"Failed to read input file: {exc}") from exc

    if header.startswith(b"%PDF"):
        return "pdf"

    # Common image formats: JPEG, PNG, GIF, BMP, TIFF.
    if header.startswith(b"\xFF\xD8\xFF"):  # JPEG
        return "image"
    if header.startswith(b"\x89PNG\r\n\x1a\n"):  # PNG
        return "image"
    if header.startswith(b"GIF87a") or header.startswith(b"GIF89a"):  # GIF
        return "image"
    if header.startswith(b"BM"):  # BMP
        return "image"
    if header.startswith(b"II*\x00") or header.startswith(b"MM\x00*"):  # TIFF (little/big endian)
        return "image"

    raise InputError("Unsupported file type; only PDF and common image formats are supported")


def _line_inside_any_table(line, table_polygons: List[List[float]]) -> bool:
    """Return True if the line's polygon center lies inside any table polygon."""

    polygon = getattr(line, "polygon", None)
    if not polygon or not table_polygons:
        return False

    if len(polygon) < 2:
        return False

    xs = polygon[0::2]
    ys = polygon[1::2]
    if not xs or not ys:
        return False

    cx = sum(xs) / len(xs)
    cy = sum(ys) / len(ys)

    for tbl_poly in table_polygons:
        if not tbl_poly or len(tbl_poly) < 2:
            continue
        tx = tbl_poly[0::2]
        ty = tbl_poly[1::2]
        if not tx or not ty:
            continue
        min_x, max_x = min(tx), max(tx)
        min_y, max_y = min(ty), max(ty)
        if min_x <= cx <= max_x and min_y <= cy <= max_y:
            return True
    return False


def _collect_page_text(page: DocumentPage, table_polygons: List[List[float]]) -> str:
    """
    Collect text from a page, excluding lines that fall inside any table region.
    """
    lines = getattr(page, "lines", None) or []
    text_lines: List[str] = []
    for ln in lines:
        content = getattr(ln, "content", "").strip()
        if not content:
            continue
        if _line_inside_any_table(ln, table_polygons):
            continue
        text_lines.append(content)
    return "\n".join(text_lines)


def _process_chunk(
    chunk: PdfChunk,
    settings: Settings,
    client: AzureLayoutClient,
) -> Tuple[Dict[int, str], List[dict], float, int, Dict[str, float]]:
    """
    Process a single PDF chunk with Azure and return:
      - per-page text (global page -> text)
      - list of normalized tables
      - sum of word confidences
      - count of words
      - language confidences (code -> max confidence seen)
    """
    result: AnalyzeResult = client.analyze_layout(chunk.path, locale=settings.default_language)

    page_texts: Dict[int, str] = {}
    total_conf_sum = 0.0
    total_conf_count = 0
    language_scores: Dict[str, float] = {}

    # Pre-index table bounding polygons per local page number.
    table_polygons_by_page: Dict[int, List[List[float]]] = {}
    for table in result.tables or []:
        for br in getattr(table, "bounding_regions", None) or []:
            page_no = getattr(br, "page_number", None)
            if page_no is None:
                continue
            table_polygons_by_page.setdefault(page_no, []).append(getattr(br, "polygon", []) or [])

    for page in result.pages or []:
        global_page = chunk.start_page - 1 + page.page_number
        polygons = table_polygons_by_page.get(page.page_number, [])
        page_texts[global_page] = _collect_page_text(page, polygons)

        for word in getattr(page, "words", []) or []:
            confidence = getattr(word, "confidence", None)
            if confidence is not None:
                total_conf_sum += float(confidence)
                total_conf_count += 1

    for lang in getattr(result, "languages", []) or []:
        code = getattr(lang, "locale", None) or getattr(lang, "language_code", None) or ""
        code = code or ""
        if not code:
            continue
        confidence = float(getattr(lang, "confidence", 0.0) or 0.0)
        previous = language_scores.get(code)
        language_scores[code] = max(previous or 0.0, confidence)

    tables: List[dict] = []
    table_sequence_per_page: Dict[int, int] = {}

    for table in result.tables or []:
        page_number = 1
        if getattr(table, "bounding_regions", None):
            br = table.bounding_regions[0]
            page_number = getattr(br, "page_number", 1)

        global_page = chunk.start_page - 1 + page_number
        seq = table_sequence_per_page.get(global_page, 0) + 1
        table_sequence_per_page[global_page] = seq

        table_ref = f"p{global_page}-t{seq}"
        normalized = normalize_table(
            table=table,
            table_ref=table_ref,
            page_number=global_page,
        )
        tables.append(normalized)

    return page_texts, tables, total_conf_sum, total_conf_count, language_scores


def _merge_results(
    per_chunk_results: List[Tuple[Dict[int, str], List[dict], float, int, Dict[str, float]]],
    *,
    file_name: str,
    default_language: str,
) -> dict:
    combined_page_texts: Dict[int, str] = {}
    all_tables: List[dict] = []
    total_conf_sum = 0.0
    total_conf_count = 0
    language_scores: Dict[str, float] = {}

    for page_texts, tables, conf_sum, conf_count, lang_scores in per_chunk_results:
        for page_no, text in page_texts.items():
            combined_page_texts[page_no] = text
        all_tables.extend(tables)
        total_conf_sum += conf_sum
        total_conf_count += conf_count

        for code, score in lang_scores.items():
            prev = language_scores.get(code)
            language_scores[code] = max(prev or 0.0, score)

    # Build data.text with deterministic formatting, without explicit page separators.
    full_text = ""
    if combined_page_texts:
        parts: list[str] = []
        for page_no in sorted(combined_page_texts.keys()):
            text = combined_page_texts[page_no].strip()
            if text:
                parts.append(text)
        full_text = "\n\n".join(parts) if parts else ""

    # Compute document-level confidence.
    if total_conf_count > 0:
        confidence = total_conf_sum / total_conf_count
    else:
        confidence = 0.0

    # Determine language.
    if language_scores:
        best_lang = max(language_scores.items(), key=lambda kv: kv[1])[0]
    else:
        best_lang = default_language

    return {
        "document": {
            "file_name": file_name,
            "language": best_lang,
        },
        "data": {
            "text": full_text,
            "tables": all_tables,
        },
        "confidence": float(confidence),
    }


def process_pdf(path: Path | str) -> dict:
    """
    Main entrypoint for service/API usage.

    Raises AgentError subclasses on failure.
    """
    pdf_path = Path(path)
    _validate_input_path(pdf_path)

    file_type = _detect_file_type(pdf_path)

    settings = load_settings()
    client = AzureLayoutClient(settings)

    # Enforce size constraints for image inputs. For PDFs, compression/splitting
    # is handled in pdf_processing._maybe_compress_pdf/_split_pdf.
    if file_type == "image":
        size_mb = pdf_path.stat().st_size / (1024 * 1024)
        if size_mb > settings.max_file_mb:
            raise InputError(
                f"Input image is {size_mb:.2f} MB which exceeds MAX_FILE_MB={settings.max_file_mb}. "
                "Please reduce the image file size."
            )

    if file_type == "pdf":
        chunks = split_pdf(pdf_path, settings)
    else:
        # Treat image as a single-page document. Azure prebuilt-layout will still
        # return pages/tables as usual, so the rest of the pipeline can be reused.
        chunks = [
            PdfChunk(
                path=pdf_path,
                index=0,
                start_page=1,
                end_page=1,
            )
        ]

    if not chunks:
        # Empty PDF: still return a valid structure.
        return {
            "document": {
                "file_name": pdf_path.name,
                "language": settings.default_language,
            },
            "data": {
                "text": "",
                "tables": [],
            },
            "confidence": 0.0,
        }

    results: List[Tuple[Dict[int, str], List[dict], float, int, Dict[str, float]]] = []

    with ThreadPoolExecutor(max_workers=min(8, len(chunks))) as executor:
        future_to_chunk = {
            executor.submit(_process_chunk, chunk, settings, client): chunk for chunk in chunks
        }
        for future in as_completed(future_to_chunk):
            # Any Azure or PDF-related error will bubble up as AgentError.
            results.append(future.result())

    # Sort results by first page number to preserve original order deterministically.
    results.sort(key=lambda item: min(item[0].keys()) if item[0] else 0)

    return _merge_results(results, file_name=pdf_path.name, default_language=settings.default_language)


def process_pdf_safe(path: Path | str) -> dict:
    """
    Safe wrapper that attempts to always return a valid JSON structure,
    even when internal processing fails.

    Intended for CLI use. Service/API code is encouraged to call `process_pdf`
    directly and handle exceptions explicitly.
    """
    pdf_path = Path(path)
    try:
        return process_pdf(pdf_path)
    except AgentError:
        # Known/expected errors: return a degraded but schema-valid object.
        return {
            "document": {
                "file_name": pdf_path.name,
                "language": "id-ID",
            },
            "data": {
                "text": "",
                "tables": [],
            },
            "confidence": 0.0,
        }
    except Exception:
        # Unknown failure modes: still guarantee a valid object.
        return {
            "document": {
                "file_name": pdf_path.name,
                "language": "id-ID",
            },
            "data": {
                "text": "",
                "tables": [],
            },
            "confidence": 0.0,
        }
