"""SAGE Windows Desktop Automation Subsystem -- Errors."""

from __future__ import annotations


from typing import Optional


class DesktopAutomationError(Exception):
    """Base exception for desktop automation errors."""


class DesktopSecurityError(DesktopAutomationError):
    """Raised when an operation violates security boundaries or policy constraints."""

    def __init__(self, message: str, reason_code: Optional[str] = None) -> None:
        super().__init__(message)
        self.reason_code = reason_code


class DesktopTimeoutError(DesktopAutomationError):
    """Raised when an MCP operation or process startup times out."""


class DesktopProcessError(DesktopAutomationError):
    """Raised when the external MCP server process crashes, fails to start, or exits unexpectedly."""


class ToolManifestValidationError(DesktopAutomationError):
    """Raised when the server advertises forbidden or unexpected tools."""
