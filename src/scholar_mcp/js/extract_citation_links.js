(function () {
    var buttons = Array.prototype.slice.call(document.querySelectorAll('.gs_r.gs_or.gs_scl .gs_or_cit'));
    var button = buttons[$index];
    if (!button) {
        return false;
    }

    button.click();
    return true;
})();