"""The one exception that is meant for the user's eyes."""


class UserError(Exception):
    """Something the user should know. The message is plain English, shown as is.

    Attributes:
        log: Raw output from the tools involved, for people who know Rust.
    """

    def __init__(self, message: str, log: str = "") -> None:
        """Keep the message and the raw output apart."""
        super().__init__(message)
        self.log = log
