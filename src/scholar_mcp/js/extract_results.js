(function () {
    function clean(value) {
        return (value || '').replace(/\s+/g, ' ').trim();
    }

    function text(element) {
        return clean(element ? element.textContent : '');
    }

    function href(element) {
        return element ? element.href || '' : '';
    }

    function absUrl(rawUrl) {
        if (!rawUrl) {
            return '';
        }

        try {
            return new URL(rawUrl, window.location.href).toString();
        } catch (error) {
            return rawUrl;
        }
    }

    function paramValue(rawUrl, name) {
        try {
            const url = new URL(rawUrl, window.location.href);
            const value = url.searchParams.get(name) || '';

            if (!value && name === 'related') {
                const queryValue = url.searchParams.get('q') || '';
                const match = queryValue.match(/^related:([^:]+):/);
                return match ? match[1] : '';
            }

            return value;
        } catch (error) {
            return '';
        }
    }

    function parseCount(label) {
        const match = clean(label).match(/(\d[\d,.]*)/);
        if (!match) {
            return 0;
        }

        return Number(match[1].replace(/[.,]/g, '')) || 0;
    }

    function extractActionLinks(item) {
        const data = {
            cited_by_count: 0,
            cited_by_url: '',
            cited_by_id: '',
            related_url: '',
            related_id: '',
            versions_count: 0,
            versions_url: '',
            cluster_id: '',
            cite_url: '',
            bibtex_url: '',
            endnote_url: '',
            refman_url: '',
            refworks_url: ''
        };

        Array.prototype.forEach.call(item.querySelectorAll('.gs_fl a'), function (link) {
            const label = text(link);
            const url = absUrl(href(link));
            const lower = label.toLowerCase();

            if (lower.indexOf('cited by') !== -1 || lower.indexOf('citado por') !== -1) {
                data.cited_by_count = parseCount(label);
                data.cited_by_url = url;
                data.cited_by_id = paramValue(url, 'cites');
                return;
            }

            if (lower.indexOf('related articles') !== -1 || lower.indexOf('artículos relacionados') !== -1) {
                data.related_url = url;
                data.related_id = paramValue(url, 'related');
                return;
            }

            if (lower.indexOf('versions') !== -1 || lower.indexOf('versiones') !== -1) {
                data.versions_count = parseCount(label);
                data.versions_url = url;
                data.cluster_id = paramValue(url, 'cluster');
                return;
            }

            if (lower == 'cite' || lower == 'citar') {
                data.cite_url = url;
            }
        });

        return data;
    }

    function pageLink(anchor) {
        if (!anchor) {
            return '';
        }

        return absUrl(anchor.getAttribute('href') || anchor.href || '');
    }

    const resultNodes = Array.prototype.slice.call(document.querySelectorAll('.gs_r.gs_or.gs_scl'));
    const results = resultNodes.map(function (item, index) {
        const titleNode = item.querySelector('.gs_rt');
        const titleLink = item.querySelector('.gs_rt a');
        const authorsNode = item.querySelector('.gs_a');
        const snippetNode = item.querySelector('.gs_rs, .gs_abstr');
        const pdfNode = item.querySelector('.gs_or_ggsm a');
        const actionData = extractActionLinks(item);

        return {
            position: index + 1,
            title: text(titleNode),
            url: href(titleLink),
            authors: text(authorsNode),
            snippet: text(snippetNode),
            pdf_url: href(pdfNode),
            cited_by_count: actionData.cited_by_count,
            cited_by_url: actionData.cited_by_url,
            cited_by_id: actionData.cited_by_id,
            related_url: actionData.related_url,
            related_id: actionData.related_id,
            versions_count: actionData.versions_count,
            versions_url: actionData.versions_url,
            cluster_id: actionData.cluster_id,
            cite_url: actionData.cite_url
        };
    }).filter(function (item) {
        return Boolean(item.title);
    });

    const queryInput = document.querySelector('input[name="q"]');
    const navRoot = document.querySelector('#gs_n');
    const pageCells = navRoot ? Array.prototype.slice.call(navRoot.querySelectorAll('td')) : [];
    const pages = pageCells.map(function (cell) {
        const anchor = cell.querySelector('a');
        const label = text(cell);

        if (!label) {
            return null;
        }

        return {
            label: label,
            url: pageLink(anchor),
            current: !anchor
        };
    }).filter(Boolean);
    const nextPage = pages.find(function (item) {
        const label = item.label.toLowerCase();
        return label === 'next' || label === 'siguiente';
    });
    const previousPage = pages.find(function (item) {
        const label = item.label.toLowerCase();
        return label === 'previous' || label === 'anterior';
    });

    const currentUrl = new URL(window.location.href);
    const payload = {
        ok: true,
        page_title: document.title,
        page_url: currentUrl.toString(),
        query: queryInput ? queryInput.value : '',
        start: Number(currentUrl.searchParams.get('start') || '0') || 0,
        results_on_page: results.length,
        captcha: Boolean(
            document.querySelector('#gs_captcha_f') ||
            document.querySelector('form[action*="Captcha"]') ||
            document.querySelector('iframe[src*="recaptcha"]')
        ),
        next_page_url: nextPage ? nextPage.url : '',
        previous_page_url: previousPage ? previousPage.url : '',
        has_next_page: Boolean(nextPage && nextPage.url),
        has_previous_page: Boolean(previousPage && previousPage.url),
        pages: pages,
        results: results
    };

    return JSON.stringify(payload);
})();