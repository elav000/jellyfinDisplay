from urllib.parse import urlsplit

import httpx


def http_url(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("Enter a valid HTTP(S) address.")
    url = urlsplit(value.strip())
    if (
        url.scheme not in {"http", "https"}
        or not url.hostname
        or url.username is not None
        or url.password is not None
        or url.query
        or url.fragment
    ):
        raise ValueError(
            "Enter a valid HTTP(S) address without credentials, query parameters or a fragment."
        )
    try:
        return str(httpx.URL(url.geturl()))
    except httpx.InvalidURL:
        raise ValueError("Enter a valid HTTP(S) address.") from None
