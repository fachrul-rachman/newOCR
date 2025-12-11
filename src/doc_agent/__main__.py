"""
CLI entrypoint.

Usage:
    python -m doc_agent input.pdf > output.json
"""

import argparse
import json
import sys
from pathlib import Path

from .pipeline import process_pdf_safe


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Process a PDF with Azure Document Intelligence prebuilt-layout "
        "and emit normalized JSON for RAG."
    )
    parser.add_argument("pdf_path", type=str, help="Path to the input PDF file.")
    args = parser.parse_args(argv)

    pdf_path = Path(args.pdf_path)

    try:
        result = process_pdf_safe(pdf_path)
    except Exception as exc:  # noqa: BLE001
        # Absolute last-resort safety: never output malformed JSON.
        print(f"Fatal error: {exc}", file=sys.stderr)
        fallback = {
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
        json.dump(fallback, sys.stdout, ensure_ascii=False)
        sys.stdout.write("\n")
        return 1

    json.dump(result, sys.stdout, ensure_ascii=False)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

