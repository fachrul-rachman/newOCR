from __future__ import annotations


class AgentError(RuntimeError):
    """Base class for all agent-level errors."""


class InputError(AgentError):
    """Invalid or unreadable input file."""


class PdfProcessingError(AgentError):
    """Errors related to PDF compression, counting, or splitting."""


class AzureError(AgentError):
    """Errors related to Azure Document Intelligence calls."""

