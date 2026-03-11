Scholar MCP server for Google Scholar using PySide6 WebEngine.

Run the MCP server:

uv run scholar-mcp

Run it directly from GitHub with uvx:

uvx --from git+https://github.com/IsaacMercado/scholar_mcp scholar-mcp

Available tools:

- scholar_warmup(page_url, timeout_minutes)
- scholar_search(query, exact_phrase, at_least_one, without_words, where_words_appear, author, publication, year_from, year_to, start)
- scholar_cited_by(cited_by_url, ...same filters..., start, include_bibtex)
- scholar_related(related_url, ...same filters..., start, include_bibtex)
- scholar_versions(versions_url, ...same filters..., start, include_bibtex)
- scholar_page(page_url, include_bibtex)
- scholar_bibtex(bibtex_url)

All list/search tools also accept:

- include_bibtex: true by default; set false to skip downloading BibTeX and make responses faster

Transient load failures are retried automatically with backoff before returning an error.
Requests are serialized, paced with cooldown and jitter, and reuse a persistent Qt WebEngine profile on disk.
Use scholar_warmup first if you want to open a visible browser window, solve a captcha manually, and reuse that session later.

All tools return structured JSON-like data with:

- results: all results found on the current page
- next_page_url and previous_page_url
- pages: page links reported by Scholar
- action URLs per result: cited_by_url, related_url, versions_url, bibtex_url, cite_url
- bibtex: BibTeX embedded directly in each result when Scholar allows it
- page_kind: detected automatically for scholar_page as search, cited_by, related or versions
