import re
from urllib.parse import SplitResult, parse_qs, urlsplit

import html_text
import httpx

from src.shared.jobs import PostingLine, posting_lines


def _linkedin_guest_page(link: SplitResult) -> str | None:
    """LinkedIn's logged-out guest page of the posting a LinkedIn job link names, by
    currentJobId or /jobs/view/<id>; None for any other link"""
    host = link.hostname or ""
    if not (host == "linkedin.com" or host.endswith(".linkedin.com")):
        return None
    view = re.fullmatch(r"/jobs/view/(?:[^/]*-)?(\d+)/?", link.path)
    job_id = parse_qs(link.query).get("currentJobId", [""])[0] or (
        view.group(1) if view else ""
    )
    if not job_id.isdigit():
        return None
    return f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job_id}"


async def fetch_posting(url: str) -> list[PostingLine]:
    """Fetch a posting page, through its job board's guest page when the link is to a
    board with one, and split its visible text into numbered lines"""
    url = _linkedin_guest_page(urlsplit(url)) or url
    async with httpx.AsyncClient(follow_redirects=True, timeout=20) as client:
        response = await client.get(url)
    response.raise_for_status()
    return posting_lines(html_text.extract_text(response.text))
