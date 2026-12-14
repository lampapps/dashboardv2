import pytest

from app import config, db
from app.config import Config
from app.web import create_app
from app.web.proxy import TrustedProxyFix


def peer_seen(trusted, remote, forwarded=None):
    seen = {}

    def inner(environ, _start):
        seen["addr"] = environ["REMOTE_ADDR"]
    environ = {"REMOTE_ADDR": remote}
    if forwarded is not None:
        environ["HTTP_X_FORWARDED_FOR"] = forwarded
    TrustedProxyFix(inner, trusted)(environ, None)
    return seen["addr"]


class TestTrustedProxyFix:
    def test_trusted_peer_gives_the_forwarded_client(self):
        assert peer_seen(["10.10.1.2"], "10.10.1.2", "10.10.2.10") == "10.10.2.10"

    def test_untrusted_peer_cannot_forge_the_header(self):
        assert peer_seen(["10.10.1.2"], "10.10.3.3", "10.10.2.10") == "10.10.3.3"

    def test_forged_left_entries_are_ignored(self):
        assert peer_seen(["10.10.1.2"], "10.10.1.2", "6.6.6.6, 10.10.2.10") == "10.10.2.10"

    def test_chained_trusted_proxies_are_skipped(self):
        assert peer_seen(["10.10.1.2", "10.10.1.3"], "10.10.1.2", "10.10.2.10, 10.10.1.3") == "10.10.2.10"

    @pytest.mark.parametrize("header", [None, "", "not-an-ip"])
    def test_missing_or_malformed_header_keeps_the_peer(self, header):
        assert peer_seen(["10.10.1.2"], "10.10.1.2", header) == "10.10.1.2"


def test_invalid_trusted_proxy_is_rejected():
    with pytest.raises(ValueError):
        Config.model_validate({"server": {"trusted_proxies": ["caddy"]}})


def test_allowed_ip_uses_the_forwarded_client(home):
    db.init_db()
    key = config.add_agent("nas1", allowed_ip="10.10.2.10")
    cfg = Config.model_validate({"server": {"trusted_proxies": ["127.0.0.1"]}})
    client = create_app(cfg).test_client()
    post = lambda ip: client.post("/api/v2/heartbeat", json={}, headers={"X-API-Key": key, "X-Forwarded-For": ip})
    assert post("10.10.2.10").status_code == 201
    assert post("10.10.9.9").status_code == 403
