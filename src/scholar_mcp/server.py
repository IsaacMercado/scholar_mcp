import asyncio
import json
import random
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from mcp.server.fastmcp import FastMCP

SCHOLAR_BASE_URL = "https://scholar.google.com/scholar"
HELPER_PATH = Path(__file__).with_name("scraper.py")
HELPER_TIMEOUT_MS = 30000
MAX_RETRIES = 3
RETRY_DELAYS_SECONDS = (1.0, 2.0, 4.0)
MIN_REQUEST_INTERVAL_SECONDS = 8.0
REQUEST_JITTER_SECONDS = 3.0
CAPTCHA_COOLDOWN_SECONDS = 90.0
PROFILE_DIR = Path.home() / ".cache" / "scholar-mcp" / "qt-profile"
mcp = FastMCP("scholar")
_helper_lock = asyncio.Lock()
_next_request_not_before = 0.0


def _is_scholar_page_url(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme in {"http", "https"} and parts.netloc == "scholar.google.com"


def _detect_page_kind(url: str) -> str:
    params = dict(parse_qsl(urlsplit(url).query, keep_blank_values=True))
    if "cites" in params:
        return "cited_by"
    if "cluster" in params:
        return "versions"

    query_value = params.get("q", "")
    if query_value.startswith("related:"):
        return "related"

    return "search"


def _build_filter_params(
    query: str = "",
    exact_phrase: str = "",
    at_least_one: str = "",
    without_words: str = "",
    where_words_appear: str = "anywhere",
    author: str = "",
    publication: str = "",
    year_from: int | None = None,
    year_to: int | None = None,
    start: int = 0,
) -> dict[str, str]:
    params: dict[str, str] = {
        "hl": "en",
        "as_sdt": "0,5",
    }

    if query.strip():
        params["as_q"] = query.strip()
    if exact_phrase.strip():
        params["as_epq"] = exact_phrase.strip()
    if at_least_one.strip():
        params["as_oq"] = at_least_one.strip()
    if without_words.strip():
        params["as_eq"] = without_words.strip()

    params["as_occt"] = (
        "title" if where_words_appear.strip().lower() == "title" else "any"
    )

    if author.strip():
        params["as_sauthors"] = author.strip()
    if publication.strip():
        params["as_publication"] = publication.strip()
    if year_from is not None:
        params["as_ylo"] = str(year_from)
    if year_to is not None:
        params["as_yhi"] = str(year_to)
    if start > 0:
        params["start"] = str(start)

    return params


def _merge_url(base_url: str, updates: dict[str, str | None]) -> str:
    absolute_url = urljoin(SCHOLAR_BASE_URL, base_url)
    parts = urlsplit(absolute_url)
    params = dict(parse_qsl(parts.query, keep_blank_values=True))

    for key, value in updates.items():
        if value is None or value == "":
            params.pop(key, None)
        else:
            params[key] = value

    query = urlencode(params, doseq=True)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, parts.fragment))


def _is_retryable_payload(payload: dict[str, Any]) -> bool:
    if payload.get("captcha"):
        return False

    error = str(payload.get("error", "")).lower()
    retryable_fragments = (
        "failed to load google scholar",
        "timed out",
        "returned no data",
        "invalid response",
        "unexpected response",
        "unexpected non-json response",
    )
    return any(fragment in error for fragment in retryable_fragments)


async def _run_helper_once(target_url: str) -> dict[str, Any]:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(HELPER_PATH),
        "--url",
        target_url,
        "--timeout-ms",
        str(HELPER_TIMEOUT_MS),
        "--profile-dir",
        str(PROFILE_DIR),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()

    if process.returncode != 0:
        error_text = stderr.decode("utf-8", errors="replace").strip()
        return {
            "ok": False,
            "error": f"Google Scholar scraper failed: {error_text or 'no details'}",
            "page_url": target_url,
            "results": [],
        }

    raw_output = stdout.decode("utf-8", errors="replace").strip()
    if not raw_output:
        return {
            "ok": False,
            "error": "The scraper returned no data.",
            "page_url": target_url,
            "results": [],
        }

    try:
        payload = json.loads(raw_output)
    except json.JSONDecodeError:
        return {
            "ok": False,
            "error": "Invalid response from the scraper.",
            "raw_output": raw_output,
            "page_url": target_url,
            "results": [],
        }

    if payload.get("captcha"):
        payload["warning"] = (
            "Google Scholar requested additional validation. "
            "The page loaded, but it requires a captcha or verification step."
        )

    return payload


async def _run_warmup_window(target_url: str, timeout_ms: int) -> dict[str, Any]:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(HELPER_PATH),
        "--url",
        target_url,
        "--timeout-ms",
        str(timeout_ms),
        "--profile-dir",
        str(PROFILE_DIR),
        "--interactive-warmup",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()

    if process.returncode != 0:
        error_text = stderr.decode("utf-8", errors="replace").strip()
        return {
            "ok": False,
            "service": "warmup",
            "page_url": target_url,
            "error": f"Warmup window failed: {error_text or 'no details'}",
            "profile_dir": str(PROFILE_DIR),
        }

    raw_output = stdout.decode("utf-8", errors="replace").strip()
    if not raw_output:
        return {
            "ok": False,
            "service": "warmup",
            "page_url": target_url,
            "error": "Warmup window returned no data.",
            "profile_dir": str(PROFILE_DIR),
        }

    try:
        payload = json.loads(raw_output)
    except json.JSONDecodeError:
        return {
            "ok": False,
            "service": "warmup",
            "page_url": target_url,
            "error": "Warmup window returned an invalid response.",
            "raw_output": raw_output,
            "profile_dir": str(PROFILE_DIR),
        }

    payload["service"] = "warmup"
    payload["profile_dir"] = str(PROFILE_DIR)
    return payload


async def _wait_for_request_slot() -> float:
    global _next_request_not_before

    now = time.monotonic()
    wait_seconds = max(0.0, _next_request_not_before - now)
    if wait_seconds > 0:
        await asyncio.sleep(wait_seconds)

    jitter = random.uniform(0.0, REQUEST_JITTER_SECONDS)
    if jitter > 0:
        await asyncio.sleep(jitter)

    cooldown_applied = max(wait_seconds, 0.0) + jitter
    _next_request_not_before = time.monotonic() + MIN_REQUEST_INTERVAL_SECONDS
    return cooldown_applied


def _schedule_followup_cooldown(payload: dict[str, Any]) -> None:
    global _next_request_not_before

    base_cooldown = MIN_REQUEST_INTERVAL_SECONDS
    if payload.get("captcha"):
        base_cooldown = CAPTCHA_COOLDOWN_SECONDS

    _next_request_not_before = max(
        _next_request_not_before,
        time.monotonic() + base_cooldown + random.uniform(0.0, REQUEST_JITTER_SECONDS),
    )


async def _run_helper(target_url: str) -> dict[str, Any]:
    async with _helper_lock:
        last_payload: dict[str, Any] | None = None
        cooldown_applied = await _wait_for_request_slot()

        for attempt in range(MAX_RETRIES):
            payload = await _run_helper_once(target_url)
            payload["attempt"] = attempt + 1
            payload["max_attempts"] = MAX_RETRIES
            payload["cooldown_applied_seconds"] = round(cooldown_applied, 2)
            payload["profile_dir"] = str(PROFILE_DIR)

            if (
                payload.get("ok")
                or not _is_retryable_payload(payload)
                or attempt == MAX_RETRIES - 1
            ):
                if attempt > 0:
                    payload["retried"] = True
                _schedule_followup_cooldown(payload)
                return payload

            last_payload = payload
            await asyncio.sleep(
                RETRY_DELAYS_SECONDS[min(attempt, len(RETRY_DELAYS_SECONDS) - 1)]
            )

        final_payload = last_payload or {
            "ok": False,
            "error": "The request could not be completed.",
            "page_url": target_url,
            "results": [],
            "cooldown_applied_seconds": round(cooldown_applied, 2),
            "profile_dir": str(PROFILE_DIR),
        }
        _schedule_followup_cooldown(final_payload)
        return final_payload


def _fetch_text(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read().decode("utf-8", errors="replace")


async def _attach_bibtex_entries(payload: dict[str, Any]) -> dict[str, Any]:
    if not payload.get("ok") or payload.get("captcha"):
        return payload

    results = payload.get("results")
    if not isinstance(results, list) or not results:
        return payload

    async def enrich_result(result: dict[str, Any]) -> None:
        bibtex_url = result.get("bibtex_url")
        if not isinstance(bibtex_url, str) or not bibtex_url:
            result["bibtex"] = ""
            return

        try:
            result["bibtex"] = await asyncio.to_thread(_fetch_text, bibtex_url)
        except Exception as error:
            result["bibtex"] = ""
            result["bibtex_error"] = str(error)

    await asyncio.gather(
        *(enrich_result(result) for result in results if isinstance(result, dict))
    )
    return payload


async def _finalize_payload(
    payload: dict[str, Any],
    service: str,
    include_bibtex: bool,
    page_kind: str | None = None,
) -> dict[str, Any]:
    if include_bibtex:
        payload = await _attach_bibtex_entries(payload)

    payload["service"] = service
    payload["page_kind"] = page_kind or service
    payload["include_bibtex"] = include_bibtex
    return payload


def _search_url(
    query: str = "",
    exact_phrase: str = "",
    at_least_one: str = "",
    without_words: str = "",
    where_words_appear: str = "anywhere",
    author: str = "",
    publication: str = "",
    year_from: int | None = None,
    year_to: int | None = None,
    start: int = 0,
) -> str:
    params = _build_filter_params(
        query=query,
        exact_phrase=exact_phrase,
        at_least_one=at_least_one,
        without_words=without_words,
        where_words_appear=where_words_appear,
        author=author,
        publication=publication,
        year_from=year_from,
        year_to=year_to,
        start=start,
    )
    return _merge_url(SCHOLAR_BASE_URL, params)


def _contextual_url(
    base_url: str,
    query: str = "",
    exact_phrase: str = "",
    at_least_one: str = "",
    without_words: str = "",
    where_words_appear: str = "anywhere",
    author: str = "",
    publication: str = "",
    year_from: int | None = None,
    year_to: int | None = None,
    start: int = 0,
) -> str:
    params = _build_filter_params(
        query=query,
        exact_phrase=exact_phrase,
        at_least_one=at_least_one,
        without_words=without_words,
        where_words_appear=where_words_appear,
        author=author,
        publication=publication,
        year_from=year_from,
        year_to=year_to,
        start=start,
    )
    return _merge_url(base_url, params)


@mcp.tool()
async def scholar_search(
    query: str = "",
    exact_phrase: str = "",
    at_least_one: str = "",
    without_words: str = "",
    where_words_appear: str = "anywhere",
    author: str = "",
    publication: str = "",
    year_from: int | None = None,
    year_to: int | None = None,
    start: int = 0,
    include_bibtex: bool = True,
) -> dict[str, Any]:
    """Search Google Scholar with advanced filters and pagination."""
    payload = await _run_helper(
        _search_url(
            query=query,
            exact_phrase=exact_phrase,
            at_least_one=at_least_one,
            without_words=without_words,
            where_words_appear=where_words_appear,
            author=author,
            publication=publication,
            year_from=year_from,
            year_to=year_to,
            start=max(0, start),
        )
    )
    return await _finalize_payload(payload, "search", include_bibtex)


@mcp.tool()
async def scholar_cited_by(
    cited_by_url: str,
    query: str = "",
    exact_phrase: str = "",
    at_least_one: str = "",
    without_words: str = "",
    where_words_appear: str = "anywhere",
    author: str = "",
    publication: str = "",
    year_from: int | None = None,
    year_to: int | None = None,
    start: int = 0,
    include_bibtex: bool = True,
) -> dict[str, Any]:
    """List papers that cite a Scholar result, with filters and pagination."""
    payload = await _run_helper(
        _contextual_url(
            base_url=cited_by_url,
            query=query,
            exact_phrase=exact_phrase,
            at_least_one=at_least_one,
            without_words=without_words,
            where_words_appear=where_words_appear,
            author=author,
            publication=publication,
            year_from=year_from,
            year_to=year_to,
            start=max(0, start),
        )
    )
    return await _finalize_payload(payload, "cited_by", include_bibtex)


@mcp.tool()
async def scholar_related(
    related_url: str,
    query: str = "",
    exact_phrase: str = "",
    at_least_one: str = "",
    without_words: str = "",
    where_words_appear: str = "anywhere",
    author: str = "",
    publication: str = "",
    year_from: int | None = None,
    year_to: int | None = None,
    start: int = 0,
    include_bibtex: bool = True,
) -> dict[str, Any]:
    """List related Scholar results, with filters and pagination."""
    payload = await _run_helper(
        _contextual_url(
            base_url=related_url,
            query=query,
            exact_phrase=exact_phrase,
            at_least_one=at_least_one,
            without_words=without_words,
            where_words_appear=where_words_appear,
            author=author,
            publication=publication,
            year_from=year_from,
            year_to=year_to,
            start=max(0, start),
        )
    )
    return await _finalize_payload(payload, "related", include_bibtex)


@mcp.tool()
async def scholar_versions(
    versions_url: str,
    query: str = "",
    exact_phrase: str = "",
    at_least_one: str = "",
    without_words: str = "",
    where_words_appear: str = "anywhere",
    author: str = "",
    publication: str = "",
    year_from: int | None = None,
    year_to: int | None = None,
    start: int = 0,
    include_bibtex: bool = True,
) -> dict[str, Any]:
    """List versions of a Scholar result, with filters and pagination."""
    payload = await _run_helper(
        _contextual_url(
            base_url=versions_url,
            query=query,
            exact_phrase=exact_phrase,
            at_least_one=at_least_one,
            without_words=without_words,
            where_words_appear=where_words_appear,
            author=author,
            publication=publication,
            year_from=year_from,
            year_to=year_to,
            start=max(0, start),
        )
    )
    return await _finalize_payload(payload, "versions", include_bibtex)


@mcp.tool()
async def scholar_page(page_url: str, include_bibtex: bool = True) -> dict[str, Any]:
    """Follow a full Google Scholar page_url without rebuilding its parameters."""
    if not _is_scholar_page_url(page_url):
        return {
            "ok": False,
            "service": "page",
            "page_url": page_url,
            "error": "page_url must point to scholar.google.com.",
        }

    payload = await _run_helper(page_url)
    page_kind = _detect_page_kind(page_url)
    return await _finalize_payload(payload, "page", include_bibtex, page_kind=page_kind)


@mcp.tool()
async def scholar_bibtex(bibtex_url: str) -> dict[str, Any]:
    """Download the BibTeX entry from a bibtex_url returned by Scholar."""
    try:
        bibtex = await asyncio.to_thread(_fetch_text, bibtex_url)
    except Exception as error:
        return {
            "ok": False,
            "service": "bibtex",
            "bibtex_url": bibtex_url,
            "error": f"Could not download the BibTeX entry: {error}",
        }

    return {
        "ok": True,
        "service": "bibtex",
        "bibtex_url": bibtex_url,
        "bibtex": bibtex,
    }


@mcp.tool()
async def scholar_warmup(
    page_url: str = "https://scholar.google.com/", timeout_minutes: int = 15
) -> dict[str, Any]:
    """Open a visible Scholar browser window so the persistent profile can be warmed up manually."""
    if not _is_scholar_page_url(page_url):
        return {
            "ok": False,
            "service": "warmup",
            "page_url": page_url,
            "error": "page_url must point to scholar.google.com.",
        }

    timeout_ms = max(0, timeout_minutes) * 60 * 1000
    async with _helper_lock:
        return await _run_warmup_window(page_url, timeout_ms)


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
