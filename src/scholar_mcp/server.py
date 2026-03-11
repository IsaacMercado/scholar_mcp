import asyncio
import json
import sys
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
mcp = FastMCP("scholar")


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

    params["as_occt"] = "title" if where_words_appear.strip().lower() == "title" else "any"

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
        "no devolvió datos",
        "respuesta no válida",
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
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()

    if process.returncode != 0:
        error_text = stderr.decode("utf-8", errors="replace").strip()
        return {
            "ok": False,
            "error": f"El scraper de Google Scholar falló: {error_text or 'sin detalles'}",
            "page_url": target_url,
            "results": [],
        }

    raw_output = stdout.decode("utf-8", errors="replace").strip()
    if not raw_output:
        return {
            "ok": False,
            "error": "El scraper no devolvió datos.",
            "page_url": target_url,
            "results": [],
        }

    try:
        payload = json.loads(raw_output)
    except json.JSONDecodeError:
        return {
            "ok": False,
            "error": "Respuesta no válida del scraper.",
            "raw_output": raw_output,
            "page_url": target_url,
            "results": [],
        }

    if payload.get("captcha"):
        payload["warning"] = (
            "Google Scholar solicitó validación adicional. "
            "La página cargó, pero pide captcha o verificación."
        )

    return payload


async def _run_helper(target_url: str) -> dict[str, Any]:
    last_payload: dict[str, Any] | None = None

    for attempt in range(MAX_RETRIES):
        payload = await _run_helper_once(target_url)
        payload["attempt"] = attempt + 1
        payload["max_attempts"] = MAX_RETRIES

        if payload.get("ok") or not _is_retryable_payload(payload) or attempt == MAX_RETRIES - 1:
            if attempt > 0:
                payload["retried"] = True
            return payload

        last_payload = payload
        await asyncio.sleep(RETRY_DELAYS_SECONDS[min(attempt, len(RETRY_DELAYS_SECONDS) - 1)])

    return last_payload or {
        "ok": False,
        "error": "No fue posible completar la consulta.",
        "page_url": target_url,
        "results": [],
    }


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

    await asyncio.gather(*(enrich_result(result) for result in results if isinstance(result, dict)))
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
    """Busca artículos en Google Scholar con filtros avanzados y paginación."""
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
    """Lista artículos que citan un artículo de Scholar, con filtros y paginación."""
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
    """Lista artículos relacionados con un artículo de Scholar, con filtros y paginación."""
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
    """Lista versiones de un artículo de Scholar, con filtros y paginación."""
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
    """Sigue una page_url completa de Google Scholar sin reconstruir parámetros."""
    if not _is_scholar_page_url(page_url):
        return {
            "ok": False,
            "service": "page",
            "page_url": page_url,
            "error": "La page_url debe apuntar a scholar.google.com.",
        }

    payload = await _run_helper(page_url)
    page_kind = _detect_page_kind(page_url)
    return await _finalize_payload(payload, "page", include_bibtex, page_kind=page_kind)


@mcp.tool()
async def scholar_bibtex(bibtex_url: str) -> dict[str, Any]:
    """Descarga la cita BibTeX desde un enlace bibtex_url devuelto por Scholar."""
    try:
        bibtex = await asyncio.to_thread(_fetch_text, bibtex_url)
    except Exception as error:
        return {
            "ok": False,
            "service": "bibtex",
            "bibtex_url": bibtex_url,
            "error": f"No fue posible descargar el BibTeX: {error}",
        }

    return {
        "ok": True,
        "service": "bibtex",
        "bibtex_url": bibtex_url,
        "bibtex": bibtex,
    }


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()