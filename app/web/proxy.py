"""Client address behind a reverse proxy: believe X-Forwarded-For only when the connection comes from a trusted proxy."""

import ipaddress
from typing import Iterable


class TrustedProxyFix:
    """WSGI middleware that sets REMOTE_ADDR to the real client when the peer is in `trusted`.

    The header is read from the right, skipping trusted proxies: entries further left are written by the client and
    could be forged, so the first address that is not a trusted proxy is the client.
    """

    def __init__(self, app, trusted: Iterable[str]):
        self.app = app
        self.trusted = {str(ipaddress.ip_address(item)) for item in trusted}

    def __call__(self, environ, start_response):
        peer = environ.get("REMOTE_ADDR", "")
        if peer in self.trusted:
            client = self._client(environ.get("HTTP_X_FORWARDED_FOR", ""), peer)
            environ["REMOTE_ADDR"] = client
        return self.app(environ, start_response)

    def _client(self, header: str, peer: str) -> str:
        for part in reversed([p.strip() for p in header.split(",")]):
            try:
                address = str(ipaddress.ip_address(part))
            except ValueError:
                return peer  # a malformed header is not believed
            if address not in self.trusted:
                return address
        return peer
