"""Exceptions that map to CLI exit codes (SPEC §7)."""

EXIT_OK = 0
EXIT_UNEXPECTED = 1
EXIT_CONFIG = 2
EXIT_API = 3
EXIT_NOT_ACKNOWLEDGED = 4


class CurationSyncError(Exception):
    exit_code = EXIT_UNEXPECTED


class ConfigError(CurationSyncError):
    exit_code = EXIT_CONFIG


class AlationError(CurationSyncError):
    exit_code = EXIT_API


class AlationAuthError(AlationError):
    pass


class AlationNotFoundError(AlationError):
    pass


class OverwriteNotAcknowledged(CurationSyncError):
    exit_code = EXIT_NOT_ACKNOWLEDGED
