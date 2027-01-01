/* Сторінка передзамовлень: вкладки, фільтри, масові дії. */
function toggle_preorder_pinned_status(preorderId, isPinned) {
    htmx.ajax('POST', '/update-preorder-status-pinned/' + preorderId, {
        target: '#preorder_preview_cell' + preorderId,
        swap: 'outerHTML',
        values: { is_pinned: isPinned }
    });
}

(function () {
    const form = document.getElementById('preorders-filter-form');
    if (!form) return;

    /* ---- фільтри: застосовуються одразу ---- */
    const tabs = form.querySelectorAll('.crm-tab');
    const search = form.elements.search_text;
    const archive = form.elements.archive_mode;
    const dates = [form.elements.date_range_min, form.elements.date_range_max];
    const selects = form.querySelectorAll('.crm-select select');
    const states = Array.from(form.querySelectorAll('input[name="state_of_delivery"]'));
    const reset = document.getElementById('preorders-reset');
    let timer = null;

    function syncControls() {
        const checked = states.filter(function (box) { return box.checked; });
        const values = checked.map(function (box) { return box.value; }).join();
        tabs.forEach(function (tab) {
            const active = tab.dataset.archive === archive.value
                && (tab.dataset.archive === '1' || tab.dataset.state === values);
            tab.setAttribute('aria-pressed', active ? 'true' : 'false');
        });
        document.getElementById('preorders-state-label').textContent = !checked.length ? 'Всі'
            : (checked.length === 1 ? checked[0].parentNode.textContent.trim() : 'вибрано ' + checked.length);
        document.getElementById('preorders-state-toggle').classList.toggle('is-set', checked.length > 0);
        const hasDates = dates.some(function (input) { return input.value; });
        dates[0].closest('.crm-select').classList.toggle('is-set', hasDates);
        selects.forEach(function (select) {
            select.closest('.crm-select').classList.toggle('is-set', Boolean(select.value));
        });
        reset.hidden = !(archive.value || checked.length || hasDates || search.value.trim()
            || Array.from(selects).some(function (select) { return select.value; }));
    }

    function refresh() {
        clearTimeout(timer);
        syncControls();
        htmx.trigger('#preorders-refresh', 'preorders:refresh');
    }

    function refreshSoon() {
        clearTimeout(timer);
        timer = setTimeout(refresh, 350);
    }

    function setStates(value) {
        states.forEach(function (box) { box.checked = box.value === value; });
    }

    tabs.forEach(function (tab) {
        tab.addEventListener('click', function () {
            archive.value = tab.dataset.archive;
            setStates(tab.dataset.state);
            refresh();
        });
    });
    states.concat(Array.from(selects)).forEach(function (input) { input.addEventListener('change', refresh); });
    dates.forEach(function (input) { input.addEventListener('change', refreshSoon); });
    search.addEventListener('input', refreshSoon);
    document.addEventListener('click', function (event) {
        if (!event.target.closest('[data-preorders-reset]')) return;
        archive.value = '';
        setStates('');
        search.value = '';
        dates.concat(Array.from(selects)).forEach(function (input) { input.value = ''; });
        refresh();
    });

    document.body.addEventListener('preordersCounts', function (event) {
        event.detail.counts.forEach(function (count, index) {
            tabs[index].querySelector('.crm-tab-count').textContent = count;
        });
    });

    /* ---- вибір і масові дії ---- */
    const bulk = document.getElementById('preorders-bulk');

    function boxes() { return Array.from(form.querySelectorAll('.preorder-selection-checkbox')); }

    function updateBulk() {
        if (!bulk) return;
        const all = boxes();
        const count = all.filter(function (box) { return box.checked; }).length;
        bulk.hidden = all.length === 0;
        bulk.classList.toggle('has-selection', count > 0);
        document.getElementById('preorders-bulk-buttons').hidden = count === 0;
        document.getElementById('preorders-selection').hidden = count === 0;
        document.getElementById('preorders-selection-count').textContent = 'Вибрано: ' + count;
        document.getElementById('preorders-select-all').disabled = count === all.length;
    }

    function setAll(checked) {
        boxes().forEach(function (box) { box.checked = checked; });
        updateBulk();
    }

    if (bulk) {
        document.getElementById('preorders-select-all').addEventListener('click', function () { setAll(true); });
        document.getElementById('preorders-clear').addEventListener('click', function () { setAll(false); });
        form.addEventListener('change', function (event) {
            if (event.target.matches('.preorder-selection-checkbox')) updateBulk();
        });
    }
    document.body.addEventListener('htmx:afterSwap', updateBulk);

    form.addEventListener('submit', function (event) {
        const button = event.submitter;
        if (!button || !button.name) {
            event.preventDefault();
            refresh();
            return;
        }
        if (button.dataset.confirm && !confirm(button.dataset.confirm)) {
            event.preventDefault();
            return;
        }
        if (button.name === 'print_choosed_and_status_updated') {
            // відповідь — файл, сторінка лишається: показуємо нові статуси
            setTimeout(refresh, 2000);
        }
    });

    syncControls();
    updateBulk();
})();
