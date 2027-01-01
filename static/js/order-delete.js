/* Видалення замовлень і їхніх накладних НП: вікно з попередженням, далі по одному запиту на замовлення.
   openOrderDelete('orders' | 'waybills', [id, ...], дія після видалення) */
(function () {
    const modal = document.getElementById('orderDeleteModal');
    const content = document.getElementById('orderDeleteModalContent');
    let run = null;   // поточне відкриття вікна

    window.openOrderDelete = function (what, ids, onDeleted) {
        run = { onDeleted: onDeleted, deleted: 0, closed: false };
        showModal('#orderDeleteModal', '#orderDeleteModalContent',
            `${modal.dataset.url}?what=${what}&ids=${ids.join(',')}`, 'Перевіряємо замовлення...', null, 'md-lg');
    };

    function mark(row, text, state) {
        const cell = row.querySelector('.od-result');
        cell.textContent = text;
        cell.className = 'od-result' + (state ? ' is-' + state : '');
    }

    async function deleteAll(current, button) {
        const rows = Array.from(content.querySelectorAll('[data-delete-url]'));
        const cancel = content.querySelector('.modal-footer [data-bs-dismiss]');
        modal.focus();   // вимкнена кнопка губить фокус, і клавіша Escape не спрацювала б
        button.disabled = true;
        cancel.textContent = 'Зупинити';
        let failed = 0;
        let stopped = false;
        for (const row of rows) {
            if (current.closed || stopped) {
                mark(row, 'Не видалялось');
                continue;
            }
            mark(row, 'Видаляємо...');
            try {
                await readResponse(fetch(row.dataset.deleteUrl, { method: 'POST', headers: { 'X-CSRFToken': csrftoken } }));
                current.deleted += 1;
                mark(row, 'Видалено', 'done');
            } catch (error) {
                failed += 1;
                stopped = error.status !== 409;   // НП або сервер не відповідає — решту не чіпаємо
                mark(row, error.message, 'failed');
            }
            row.scrollIntoView({ block: 'nearest' });
        }
        current.running = false;
        if (current.closed) {
            finish(current);
        } else if (failed) {
            button.remove();
            cancel.textContent = 'Закрити';
        } else {
            $(modal).modal('hide');
        }
    }

    function finish(current) {
        // після відмови частину накладних могло бути видалено, тож список оновлюємо і тоді
        if (current.started) current.onDeleted(current.deleted);
    }

    content.addEventListener('click', function (event) {
        const button = event.target.closest('[data-delete-confirm]');
        if (!button || button.disabled) return;
        run.started = run.running = true;
        deleteAll(run, button);
    });

    modal.addEventListener('hide.bs.modal', function () {
        run.closed = true;
    });
    modal.addEventListener('hidden.bs.modal', function () {
        if (!run.running) finish(run);   // інакше — щойно завершиться поточний запит
    });
})();
