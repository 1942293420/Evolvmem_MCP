"""Authenticated star field, search, and on-demand details over real isolated PG."""
import gzip
import http.client
import json
from urllib.parse import urlencode

from tests.stage5.test_web_console_v2_full_chain import _http_req, v2_live_server  # noqa: F401


def test_star_projection_and_library_boundaries(v2_live_server):
    port = v2_live_server["port"]
    ids = v2_live_server["seeds"]
    path = "/api/console-v2/overview/stars"
    owner = "tok-owner-v2"
    peer = "tok-peer-v2"

    def get(cookie=owner, expected=200, **params):
        url = path + ("?" + urlencode(params) if params else "")
        status, _, raw = _http_req(port, "GET", url, cookie=cookie)
        assert status == expected, (status, raw[:180])
        return json.loads(raw)

    get("", 401)
    data = get()
    assert data["owner_id"] == "admin_owner"
    assert data["has_more"] is False
    assert {r["id"] for r in data["items"]} == {ids["active_id"]}
    assert set(data["items"][0]) == {"id", "category", "problem", "updated"}
    assert "pg_dumpall" in get(note_id=ids["active_id"])["item"]["solution"]
    for term in ("隔离库", "PG_DUMPALL", "roles 脚本"):
        assert get(q=term)["items"] == data["items"]
    assert not get(q="%")["items"]
    assert not get(q="pg%dumpall")["items"]
    get(expected=400, q="x" * 257)
    get(expected=400, note_id=ids["active_id"], q="PG")
    get(expected=404, note_id=ids["retired_id"])
    assert get(peer)["items"] == []
    get(peer, 404, note_id=ids["active_id"])
    assert get(peer, owner_id="admin_owner")["items"] == data["items"]
    get(peer, 404, owner_id="admin_owner", note_id=ids["retired_id"])
    get(peer, 403, owner_id="other_unshared")


def test_versioned_assets_and_entry_points(v2_live_server):
    port = v2_live_server["port"]
    for path in ("/", "/v2/"):
        status, _, html = _http_req(port, "GET", path, cookie="tok-owner-v2")
        assert status == 200
        assert b'<base href="/v2/">' in html
        assert b'js/celestial.js?v=' in html and b'js/workspaces.js?v=' in html
        assert b'/guard.js' not in html
        assert b'favicon-light.png' in html and b'favicon-dark.png' in html
        assert b'prefers-color-scheme: dark' in html
    for asset, mime in (("assets/evolvmem-galaxy.svg", "image/svg+xml"),
                        ("assets/evolvmem-galaxy-light.svg", "image/svg+xml"),
                        ("assets/galaxy-light.webp", "image/webp"), ("assets/galaxy-dark.webp", "image/webp"),
                        ("assets/celestial.webp", "image/webp"), ("assets/inter.woff2", "font/woff2"),
                        ("styles/celestial.css", "text/css"), ("js/celestial.js", "javascript")):
        status, headers, raw = _http_req(port, "GET", "/v2/" + asset + "?v=1", cookie="tok-owner-v2")
        assert status == 200 and len(raw) > 1500
        assert mime in str(headers)


def test_gzip_only_for_eligible_static_files(v2_live_server):
    from evolvmem.web_v2.http_router import _accepts_gzip

    assert not _accepts_gzip("br, gzip;q=0.000")
    assert not _accepts_gzip("x-gzip-other, br")
    assert _accepts_gzip("deflate, GZip; q=0.5, br")
    port = v2_live_server["port"]
    for path, compressed in (
        ("/v2/js/celestial.js", True),
        ("/v2/styles/celestial.css", True),
        ("/v2/assets/celestial.webp", False),
        ("/api/console-v2/overview/stars", False),
    ):
        status, _, raw = _http_req(port, "GET", path, cookie="tok-owner-v2")
        assert status == 200
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            conn.request("GET", path, headers={
                "Cookie": "evolvmem_session=tok-owner-v2", "Accept-Encoding": "gzip, br"
            })
            response = conn.getresponse()
            blob = response.read()
            assert response.status == 200
            if compressed:
                assert response.getheader("Content-Encoding") == "gzip"
                assert "Accept-Encoding" in response.getheader("Vary")
                assert len(blob) < len(raw)
                assert gzip.decompress(blob) == raw
            else:
                assert not response.getheader("Content-Encoding")
                assert blob == raw
        finally:
            conn.close()
