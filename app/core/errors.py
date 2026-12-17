class Phase0Error(Exception):
    code = "phase0_error"


class CredentialMissing(Phase0Error):
    code = "credential_missing"


class ProviderError(Phase0Error):
    def __init__(self, code: str, message: str, *, retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.retryable = retryable


class DataValidationError(Phase0Error):
    code = "data_validation_error"


class AdjustmentBlocked(DataValidationError):
    code = "adjustment_needs_review"


class StorageIntegrityError(Phase0Error):
    code = "storage_integrity_error"
