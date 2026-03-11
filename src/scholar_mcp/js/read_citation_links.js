(function () {
    const links = Array.prototype.map.call(document.querySelectorAll('#gs_citi a'), function (anchor) {
        return {
            label: (anchor.textContent || '').trim(),
            url: anchor.href || anchor.getAttribute('href') || ''
        };
    });

    const closeButton = document.querySelector('#gs_cit-x');
    if (closeButton) {
        closeButton.click();
    }

    return JSON.stringify(links);
})();