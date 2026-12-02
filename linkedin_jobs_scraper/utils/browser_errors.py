import asyncio

from .browser import Error

# What a call to the browser raises when the browser is what failed or did not answer:
# Patchright's Error, its own TimeoutError included, and the timeout of a bounded evaluate.
# An evaluate issued while the document is being replaced raises one of them too.
BROWSER_ERRORS = (Error, asyncio.TimeoutError)


class BrowserClosedError(Exception):
    """Raised when the page a query runs in has closed, the browser exiting with it: every later
    call would fail the same way, so the query ends rather than wait out each one."""

    def __init__(self, *args: object) -> None:
        super().__init__(*args)
