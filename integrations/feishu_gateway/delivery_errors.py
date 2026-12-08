"""Allowlisted delivery diagnostics, without SDK messages, URLs or tokens."""


class DeliveryAPIError(RuntimeError):
    def __init__(self, operation, code=None):
        allowed = {"message_create", "message_patch", "file_upload", "file_message_create"}
        self.operation = operation if operation in allowed else "unknown"
        self.code = code if type(code) is int else None
        super().__init__("Feishu delivery API failed")


def diagnostics(error):
    if isinstance(error, DeliveryAPIError):
        return error.operation, error.code
    return None, None
