"""
Custom exceptions for IPMG.

All application-specific errors should inherit from IPMGError.
"""


class IPMGError(Exception):
    """Base exception for all IPMG-related errors."""


class DiscoveryError(IPMGError):
    """Raised when IP discovery fails."""


class PingError(IPMGError):
    """Raised when ping execution fails unexpectedly."""


class FileIOError(IPMGError):
    """Raised when input/output file operations fail."""


class ReportError(IPMGError):
    """Raised when report generation or export fails."""


class HistoryError(IPMGError):
    """Raised when scan history cannot be stored, read, or compared."""


class HistorySchemaError(HistoryError):
    """Raised when a history database was written by a newer IPMG than this one."""


class ConfigError(IPMGError):
    """Raised when a configuration file cannot be read or understood."""


class NotifyError(IPMGError):
    """Raised when change notifications are configured incorrectly."""
