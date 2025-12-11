"""
High-level entrypoints for the PDF → JSON agent.

The main function intended for service/API use is `process_pdf`.
"""

from .pipeline import process_pdf, process_pdf_safe

__all__ = ["process_pdf", "process_pdf_safe"]

