class CallbackException(Exception):
    """Raised when an exception occurs in a scraper callback"""

    def __init__(self, *args: object) -> None:
        super().__init__(*args)


class ChromeNotFoundError(FileNotFoundError):
    """Raised when Google Chrome is not installed at the default location or at the path given"""

    def __init__(self, *args: object) -> None:
        super().__init__(*args)


class InvalidCookieException(Exception):
    """Raised when the session cookie is invalid"""

    def __init__(self, *args: object) -> None:
        super().__init__(*args)


class UnresolvedLocationError(ValueError):
    """Raised when a location is a name that cannot be turned into a LinkedIn geoId"""

    def __init__(self, *args: object) -> None:
        super().__init__(*args)


class LocationResolutionError(Exception):
    """Raised when a location name could not be looked up: the location picker could not be
    operated or the page holding it never rendered"""

    def __init__(self, *args: object) -> None:
        super().__init__(*args)


class ProxyAuthenticationError(Exception):
    """Raised when the proxy refuses the credentials it was given"""

    def __init__(self, *args: object) -> None:
        super().__init__(*args)


class PageStructureError(Exception):
    """Raised when LinkedIn's pages no longer have the structure the scraper reads: jobs keep
    failing one after another, or a results page shows jobs whose ids cannot be read"""

    def __init__(self, *args: object) -> None:
        super().__init__(*args)
