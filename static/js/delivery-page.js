/* Сторінка поставки: ручне додавання, правка рядків, привʼязка нерозпізнаних, додавання на склад. */
(function () {
    const page = document.getElementById('delivery-page');
    if (!page) return;
    const $ = (id) => document.getElementById(id);
    const form = $('deliveryForm');
    const staging = $('delivery-staging');
    const search = $('delivery-manual-search-input');
    const results = $('delivery-search-results');
    const errorBox = $('delivery-error');

    function showError(text) {
        errorBox.querySelector('span').textContent = text || '';
        errorBox.hidden = !text;
        if (text) errorBox.scrollIntoView({ block: 'center' });
    }

    const rowsWord = (n) => {
        const d = n % 10, h = n % 100;
        return d === 1 && h !== 11 ? 'назва' : d > 1 && d < 5 && (h < 12 || h > 14) ? 'назви' : 'назв';
    };

    /* підсумки рахуються з рядків, тож завжди відповідають таблицям */
    function refresh() {
        page.querySelectorAll('tr[data-group]').forEach((group) => {
            if (!group.querySelector('.nested-supply-table tr')) group.remove();
        });
        const count = (root) => {
            const names = new Set(), out = { units: 0, names: 0 };
            root.forEach((group) => {
                let units = 0;
                group.querySelectorAll('[data-count]').forEach((row) => { units += Number(row.dataset.count) || 0; });
                if (units) names.add(group.dataset.group);
                out.units += units;
            });
            out.names = names.size;
            return out;
        };
        const all = [...page.querySelectorAll('tr[data-group]')];
        const missed = all.filter((g) => g.dataset.group.startsWith('unk-'));
        const total = count(all);
        page.querySelector('[data-total="names"]').textContent = total.names;
        page.querySelector('[data-total="units"]').textContent = total.units;
        page.querySelectorAll('[data-section]').forEach((section) => {
            const n = section.querySelectorAll('tr[data-group]').length;
            section.querySelector('[data-section-count]').textContent = n;
            if (!n && section.querySelector('#delivery-tbody-unrecognized')) section.remove();
        });
        if (staging) staging.hidden = !staging.querySelector('tr[data-group]');
        const legend = page.querySelector('.dl-legend');
        if (legend) legend.hidden = !page.querySelector('.dl-table .dl-manual-qty');
        if (!form) return;
        const ready = count(all.filter((g) => !missed.includes(g)));
        $('delivery-ready').textContent = ready.names + ' ' + rowsWord(ready.names) + ' · ' + ready.units + ' шт.';
        $('delivery-skipped').textContent = 'Не знайдено: ' + missed.length;
        $('delivery-skipped').hidden = !missed.length;
        form.querySelector('.go-primary').disabled = !ready.units;
    }

    /* ---------- коментар ---------- */
    const comment = $('id_description'), commentForm = $('delivery-comment-form');
    const commentButton = commentForm.querySelector('button'), saved = commentForm.querySelector('.dl-saved');
    let savedText = comment.value;
    const fit = () => { comment.style.height = 'auto'; comment.style.height = comment.scrollHeight + 2 + 'px'; };
    comment.addEventListener('input', () => {
        fit();
        commentButton.hidden = comment.value === savedText;
        saved.textContent = '';
    });
    fit();
    commentForm.addEventListener('submit', async (event) => {
        event.preventDefault();
        const text = comment.value;
        commentButton.disabled = true;
        try {
            const response = await fetch(commentForm.action, { method: 'POST', body: new FormData(commentForm) });
            if (!response.ok) throw new Error();
            savedText = text;
            commentButton.hidden = comment.value === savedText;
            saved.textContent = 'Збережено';
        } catch (e) {
            showError('Не вдалося зберегти коментар. Спробуйте ще раз.');
        }
        commentButton.disabled = false;
    });

    page.querySelectorAll('form[data-confirm]').forEach((f) => f.addEventListener('submit', (event) => {
        if (!confirm(f.dataset.confirm)) event.preventDefault();
    }));

    /* ---------- на склад ---------- */
    let sending = false;
    if (form) form.addEventListener('submit', async (event) => {
        event.preventDefault();
        if (sending) return;
        const draft = page.querySelector('[data-unsaved]');
        if (draft) {
            showError('Є незбережений рядок: підтвердіть його галочкою або приберіть.');
            draft.scrollIntoView({ block: 'center' });
            draft.querySelector('input').focus();
            return;
        }
        const skipped = $('delivery-skipped').hidden ? '' : '\n' + $('delivery-skipped').textContent + ' — ці рядки на склад не потраплять.';
        if (!confirm('Додати на склад: ' + $('delivery-ready').textContent + skipped + '\n\nПісля цього поставку не можна буде редагувати. Продовжити?')) return;
        sending = true;
        const button = form.querySelector('.go-primary');
        button.disabled = true;
        showError('');
        const body = new FormData(form);
        body.set('description', comment.value);
        try {
            const response = await fetch(form.action, { method: 'POST', body });
            const data = await response.json().catch(() => ({}));
            if (!response.ok || data.message !== 'Success') throw new Error(data.error || '');
            alert('Поставку №' + data.delivery_order_id + ' додано на склад.\nПозицій: ' + data.total_count + ', штук: ' + data.total_units);
            location.replace('/all_deliveries/');
        } catch (e) {
            showError(e.message && !(e instanceof TypeError) ? e.message
                : 'Немає відповіді від сервера. Оновіть сторінку й перевірте стан поставки, перш ніж пробувати ще раз.');
            sending = false;
            button.disabled = false;
        }
    });

    /* ---------- дата РРРР-ММ-ДД ---------- */
    document.body.addEventListener('input', (event) => {
        const input = event.target;
        if (!input.matches('[data-delivery-date-mask]')) return;
        const cursor = input.selectionStart, before = input.value.length;
        const digits = input.value.replace(/\D/g, '').slice(0, 8);
        let value = [digits.slice(0, 4), digits.slice(4, 6), digits.slice(6, 8)].filter(Boolean).join('-');
        if (digits.length === 8) {
            const year = Number(digits.slice(0, 4)), month = Math.min(12, Math.max(1, Number(digits.slice(4, 6))));
            const day = Math.min(new Date(year, month, 0).getDate(), Math.max(1, Number(digits.slice(6, 8))));
            value = digits.slice(0, 4) + '-' + String(month).padStart(2, '0') + '-' + String(day).padStart(2, '0');
        }
        input.value = value;
        if (cursor < before) input.setSelectionRange(cursor - (before - value.length), cursor - (before - value.length));
    });

    /* ---------- ручне додавання ---------- */
    function closeSearch(clear) {
        if (!results) return;
        results.hidden = true;
        if (clear) { search.value = ''; results.innerHTML = ''; }
    }

    function pick(row) {
        const id = row.dataset.genSupId;
        const nested = $('delivery-detail-nested-tbody-staging-gs-' + id);
        const target = nested || $('delivery-staging-tbody');
        closeSearch(true);
        staging.hidden = false;
        htmx.ajax('POST', row.dataset.pickUrl, {
            target: target, swap: 'beforeend',
            values: { gen_sup_id: id, delivery_order_id: row.dataset.deliveryOrderId, create_group: nested ? '0' : '1' },
        }).then(() => {
            const inputs = document.querySelectorAll('#delivery-detail-nested-tbody-staging-gs-' + id + ' [data-unsaved] input');
            if (inputs.length) inputs[inputs.length - 3].focus();
        });
    }

    if (search) search.addEventListener('input', () => { if (!search.value.trim()) closeSearch(true); });
    if (search) search.addEventListener('focus', () => { if (results.textContent.trim()) results.hidden = false; });

    document.body.addEventListener('click', (event) => {
        const row = event.target.closest('#delivery-search-results [data-pick-url]');
        if (row) return pick(row);
        const merge = event.target.closest('[data-merge-pick]');
        if (merge) return selectMerge(merge);
        const cancel = event.target.closest('[data-cancel-draft]');
        if (cancel) { cancel.closest('tr').remove(); return refresh(); }
        if (!event.target.closest('.delivery-manual-search')) closeSearch(false);
    });

    document.body.addEventListener('keydown', (event) => {
        if (event.key === 'Escape' && event.target === search) return closeSearch(false);
        if (event.key !== 'Enter' && event.key !== ' ') return;
        const row = event.target.closest('[data-pick-url], [data-merge-pick]');
        if (row) { event.preventDefault(); return row.click(); }
        /* Enter у рядку зберігає рядок */
        const draft = event.key === 'Enter' && event.target.matches('input') && event.target.closest('[data-unsaved]');
        if (draft) { event.preventDefault(); draft.querySelector('.dl-save').click(); }
    });

    /* ---------- привʼязка нерозпізнаного рядка ---------- */
    const mergeRoot = $('delivery-manual-merge-modal-root');

    function showWrite() {
        const modal = $('deliveryManualMergeModal'), box = $('delivery-merge-write-preview');
        const now = (key) => modal.querySelector('[data-selected="' + key + '"]').textContent;
        const parts = [];
        if (modal.dataset.scanSmn) parts.push('SMN ' + now('smn') + ' → ' + modal.dataset.scanSmn);
        if (modal.dataset.scanRef) parts.push('REF ' + now('ref') + ' → ' + modal.dataset.scanRef);
        box.textContent = 'У товарі зміниться: ' + parts.join(', ');
        box.hidden = !parts.length;
    }

    function selectMerge(row) {
        const modal = $('deliveryManualMergeModal');
        $('delivery-merge-gen-sup-id').value = row.dataset.genSupId;
        ['name', 'ref', 'smn', 'category', 'package'].forEach((key) => {
            modal.querySelector('[data-selected="' + key + '"]').textContent = row.dataset[key] || '—';
        });
        $('delivery-manual-merge-form').hidden = false;
        $('delivery-merge-submit-btn').disabled = false;
        $('delivery-merge-search-results').innerHTML = '';
        showWrite();
    }

    /* ---------- htmx ---------- */
    document.body.addEventListener('htmx:beforeSwap', (event) => {
        /* 422 — та сама форма з підказками, її треба показати */
        if (event.detail.xhr.status === 422) { event.detail.shouldSwap = true; event.detail.isError = false; }
        if (event.detail.target === mergeRoot && event.detail.shouldSwap) {
            const old = $('deliveryManualMergeModal');
            const shown = old && bootstrap.Modal.getInstance(old);
            if (shown) {
                /* dispose не повертає прокрутку сторінки */
                shown.dispose();
                document.body.classList.remove('modal-open');
                ['overflow', 'padding-right'].forEach((name) => {
                    document.body.style.removeProperty(name);
                    document.body.removeAttribute('data-bs-' + name);
                });
            }
        }
    });
    document.body.addEventListener('htmx:afterSwap', (event) => {
        const target = event.detail.target;
        if (target === results) { results.hidden = !results.textContent.trim(); return; }
        if (target === mergeRoot && $('deliveryManualMergeModal')) {
            const modal = $('deliveryManualMergeModal');
            bootstrap.Modal.getOrCreateInstance(modal).show();
            modal.addEventListener('shown.bs.modal', () => $('delivery-merge-search-input').focus());
            modal.addEventListener('hidden.bs.modal', () => { mergeRoot.innerHTML = ''; });
            if ($('delivery-merge-gen-sup-id').value) showWrite();
            return;
        }
        refresh();
    });
    document.body.addEventListener('htmx:afterRequest', (event) => {
        const button = event.detail.elt;
        if (!event.detail.successful) return;
        showError('');
        if (button.matches && button.matches('[data-delete-line]')) { button.closest('tr').remove(); refresh(); }
    });
    document.body.addEventListener('htmx:responseError', (event) => {
        const xhr = event.detail.xhr;
        showError(xhr.status === 409 || xhr.status === 400 ? xhr.responseText : 'Не вдалося виконати дію. Оновіть сторінку й спробуйте ще раз.');
    });
    document.body.addEventListener('htmx:sendError', () => showError('Немає звʼязку із сервером.'));

    refresh();
})();
