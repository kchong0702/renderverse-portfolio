import hashlib
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from typing import override

import pytest

from src.core.config import DownloadSettings
from src.features.render_document.download import download_asset
from src.features.render_document.exceptions import AssetDownloadFailed

PHOTO = b"photo bytes"
FILE = hashlib.sha256(PHOTO).hexdigest()


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        """Serve the photo at /photo, the wrong type at /text, a redirect at
        /moved and too many bytes at /large"""
        status, headers, body = {
            "/photo": (200, {"Content-Type": "image/png"}, PHOTO),
            "/text": (200, {"Content-Type": "text/html"}, PHOTO),
            "/moved": (302, {"Location": "/photo"}, b""),
            "/large": (200, {"Content-Type": "image/png"}, b"x" * 100),
        }.get(self.path, (404, {}, b""))
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    @override
    def log_message(self, format: str, *args: object) -> None:
        """Keep the test output quiet"""


@pytest.fixture(scope="module")
def host() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    yield f"127.0.0.1:{server.server_address[1]}"
    server.shutdown()


async def test_the_local_ops_api_host_is_downloaded_over_http(host: str) -> None:
    settings = DownloadSettings(local_host=host)
    downloaded = await download_asset(
        FILE, f"http://{host}/photo", "image/png", settings
    )

    assert downloaded == PHOTO


@pytest.mark.parametrize(
    ("path", "media_type", "file", "max_bytes", "message"),
    [
        ("/text", "image/png", FILE, 1024, "did not serve image/png"),
        ("/moved", "image/png", FILE, 1024, "answered 302"),
        ("/large", "image/png", FILE, 10, "larger than 10 bytes"),
        ("/photo", "image/png", "0" * 64, 1024, "do not hash to it"),
    ],
)
async def test_a_download_must_be_the_files_type_size_and_bytes(
    host: str, path: str, media_type: str, file: str, max_bytes: int, message: str
) -> None:
    settings = DownloadSettings(local_host=host, max_bytes=max_bytes)

    with pytest.raises(AssetDownloadFailed, match=message):
        await download_asset(file, f"http://{host}{path}", media_type, settings)


@pytest.mark.parametrize(
    ("uri", "message"),
    [
        ("http://cdn.example.com/photo", "only https URLs"),
        ("https://other.example.com/photo", "not an allowed host"),
        ("https://user:secret@cdn.example.com/photo", "user name or password"),
        ("https://localhost/photo", "resolves to a private address"),
    ],
)
async def test_a_url_off_the_allowlist_or_to_a_private_address_is_refused(
    host: str, uri: str, message: str
) -> None:
    settings = DownloadSettings(
        allowed_hosts=["cdn.example.com", "localhost"], local_host=host
    )

    with pytest.raises(AssetDownloadFailed, match=message):
        await download_asset(FILE, uri, "image/png", settings)


async def test_another_loopback_port_is_not_the_local_host(host: str) -> None:
    settings = DownloadSettings(local_host="127.0.0.1:1", allowed_hosts=["127.0.0.1"])

    with pytest.raises(AssetDownloadFailed, match="only https URLs"):
        await download_asset(FILE, f"http://{host}/photo", "image/png", settings)
