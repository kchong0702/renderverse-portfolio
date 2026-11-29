import asyncio
from hashlib import sha256
from typing import Any

from document_schema import Report
from playwright.async_api import Page, Route

from src.core.config import get_settings
from src.features.render_document.browser import Browser
from src.features.render_document.download import download_asset
from src.features.render_document.schemas import RenderRequest, RenderResponse
from src.shared.templates import templates

_settings = get_settings()


async def render_document(request: RenderRequest, browser: Browser) -> RenderResponse:
    """Prints the document as a PDF and measures its pages, downloading the assets
    the request sends no bytes for"""
    dist = _settings.renderer.dist.resolve()
    origin = _settings.renderer.origin
    assets = dict(request.assets)
    for file, asset in request.document.assets.items():
        if file not in assets and asset.uri is not None:
            assets[file] = await download_asset(
                file, asset.uri, asset.media_type, _settings.download
            )

    async def serve(route: Route) -> None:
        """Answers with an asset's bytes or a renderer file, and fails the rest"""
        path = route.request.url.removeprefix(origin).split("?")[0]
        file = (dist / path).resolve()
        asset = path.removeprefix("assets/")
        if asset in assets:
            await route.fulfill(
                body=assets[asset],
                content_type=request.document.assets[asset].media_type,
            )
        elif file.is_relative_to(dist) and file.is_file():
            await route.fulfill(path=file)
        else:
            await route.abort()

    async def work(page: Page) -> tuple[Any, bytes]:
        """Loads the renderer on page, lays the document out and prints it"""
        async with asyncio.timeout(_settings.renderer.timeout_s):
            await page.route(f"{origin}**", serve)
            await page.goto(f"{origin}index.html")
            measurement = await page.evaluate(
                "input => window.render(input)",
                {
                    "document": request.document.model_dump(mode="json"),
                    "template": templates()[
                        request.document.design.template
                    ].model_dump(mode="json"),
                },
            )
            pdf = await page.pdf(prefer_css_page_size=True, print_background=True)
            return measurement, pdf

    measurement, pdf = await browser.run(work)
    report = Report.model_validate(
        {**measurement, "render_id": sha256(pdf).hexdigest()}
    )
    return RenderResponse(artifact=pdf, report=report)
