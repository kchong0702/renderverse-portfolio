import asyncio
import ipaddress
from hashlib import sha256

import httpx2

from src.core.config import DownloadSettings
from src.features.render_document.exceptions import AssetDownloadFailed


async def download_asset(
    file: str, uri: str, media_type: str, settings: DownloadSettings
) -> bytes:
    """The asset's bytes from its URL, kept to the download rules; AssetDownloadFailed
    when the URL breaks one or the download fails"""
    url = httpx2.URL(uri)
    local = bool(settings.local_host) and url.netloc.decode() == settings.local_host
    if url.userinfo:
        raise AssetDownloadFailed(f"{file}: its URL holds a user name or password")
    if url.scheme != "https" and not (local and url.scheme == "http"):
        raise AssetDownloadFailed(f"{file}: only https URLs are downloaded")
    if not local and url.host not in settings.allowed_hosts:
        raise AssetDownloadFailed(f"{file}: {url.host} is not an allowed host")
    try:
        async with asyncio.timeout(settings.timeout_s):
            found = await asyncio.get_running_loop().getaddrinfo(
                url.host, url.port or (443 if url.scheme == "https" else 80)
            )
            addresses = [ipaddress.ip_address(info[4][0]) for info in found]
            if not local and not all(address.is_global for address in addresses):
                raise AssetDownloadFailed(
                    f"{file}: {url.host} resolves to a private address"
                )
            async with (
                httpx2.AsyncClient(trust_env=False) as client,
                client.stream(
                    "GET",
                    url.copy_with(host=str(addresses[0])),
                    headers={"Host": url.netloc.decode()},
                    extensions={"sni_hostname": url.host},
                ) as response,
            ):
                if response.status_code != 200:
                    raise AssetDownloadFailed(
                        f"{file}: its URL answered {response.status_code}"
                    )
                if (
                    response.headers.get("content-type", "").split(";")[0].strip()
                    != media_type
                ):
                    raise AssetDownloadFailed(
                        f"{file}: its URL did not serve {media_type}"
                    )
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    data += chunk
                    if len(data) > settings.max_bytes:
                        raise AssetDownloadFailed(
                            f"{file}: it is larger than {settings.max_bytes} bytes"
                        )
    except (OSError, httpx2.HTTPError, TimeoutError) as error:
        raise AssetDownloadFailed(f"{file}: it could not be downloaded") from error
    if sha256(data).hexdigest() != file:
        raise AssetDownloadFailed(f"{file}: the downloaded bytes do not hash to it")
    return bytes(data)
