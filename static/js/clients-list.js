/* Сторінка «Клієнти»: фільтри, сторінки списку, оновлення картки. */
(function () {
    const form = document.getElementById('clients-filter-form');
    if (!form) return;

    /* ---- фільтри: застосовуються одразу ---- */
    const refreshUrl = document.getElementById('clients-refresh').getAttribute('hx-get');
    const tabs = form.querySelectorAll('.crm-tab');
    const type = form.elements.isPrivatePlace;
    const search = form.elements.search;
    const selects = Array.from(form.querySelectorAll('.crm-select select'));
    const options = Array.from(form.querySelectorAll('input[name="is_has_options_button"]'));
    const reset = document.getElementById('clients-reset');
    let timer = null;

    function syncControls() {
        tabs.forEach(function (tab) {
            tab.setAttribute('aria-pressed', tab.dataset.type === type.value ? 'true' : 'false');
        });
        selects.forEach(function (select) {
            select.closest('.crm-select').classList.toggle('is-set', Boolean(select.value));
        });
        const checked = options.filter(function (box) { return box.checked; });
        document.getElementById('clients-has-label').textContent = !checked.length ? 'Будь-які'
            : (checked.length === 1 ? checked[0].parentNode.textContent.trim() : 'вибрано ' + checked.length);
        document.getElementById('clients-has-toggle').classList.toggle('is-set', checked.length > 0);
        reset.hidden = !(type.value || checked.length || search.value.trim()
            || selects.some(function (select) { return select.value; }));
    }

    function refresh() {
        clearTimeout(timer);
        syncControls();
        htmx.trigger('#clients-refresh', 'clients:refresh');
    }

    tabs.forEach(function (tab) {
        tab.addEventListener('click', function () { type.value = tab.dataset.type; refresh(); });
    });
    options.concat(selects).forEach(function (input) { input.addEventListener('change', refresh); });
    search.addEventListener('input', function () {
        clearTimeout(timer);
        timer = setTimeout(refresh, 350);
    });
    form.addEventListener('submit', function (event) { event.preventDefault(); refresh(); });

    document.addEventListener('click', function (event) {
        if (event.target.closest('[data-clients-reset]')) {
            type.value = '';
            search.value = '';
            selects.forEach(function (select) { select.value = ''; });
            options.forEach(function (box) { box.checked = false; });
            refresh();
            return;
        }
        const pageLink = event.target.closest('[data-clients-page]');
        if (pageLink && !event.metaKey && !event.ctrlKey && !event.shiftKey) {
            event.preventDefault();
            htmx.ajax('GET', refreshUrl + pageLink.getAttribute('href'), { target: '#clients-list', swap: 'innerHTML' })
                .then(function () { form.scrollIntoView({ block: 'start' }); });
            return;
        }
        const opener = event.target.closest('[data-client-modal]');
        if (opener && !event.metaKey && !event.ctrlKey && !event.shiftKey) {
            event.preventDefault();
            openFormModal(opener.dataset.clientModal, showFreshCard);
        }
    });

    /* ---- картка оновлюється після збереження у вікні (modal.js) ---- */
    function showFreshCard(result) {
        const card = document.querySelector('.cl-card[data-client-id="' + result.clientId + '"]');
        const holder = document.createElement('template');
        holder.innerHTML = result.html;
        const fresh = holder.content.querySelector('.cl-card');
        if (card && fresh) card.replaceWith(fresh);
    }

    syncControls();
})();
