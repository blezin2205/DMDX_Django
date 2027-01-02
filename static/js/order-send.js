/* Масова відправка замовлень: вікно з поясненням, далі по одному запиту на замовлення.
   openOrderSend([id, ...], дія після відправки) */
(function () {
    const modal = document.getElementById('orderSendModal');
    const content = document.getElementById('orderSendModalContent');
    let run = null;   // поточне відкриття вікна

    window.openOrderSend = function (ids, onSent) {
        run = { onSent: onSent, closed: false };
        showModal('#orderSendModal', '#orderSendModalContent',
            `${modal.dataset.url}?ids=${ids.join(',')}`, 'Перевіряємо замовлення...', null, 'md-lg');
    };

    function mark(row, text, state) {
        const cell = row.querySelector('.od-result');
        cell.textContent = text;
        cell.className = 'od-result' + (state ? ' is-' + state : '');
    }

    async function sendAll(current, button) {
        const cancel = content.querySelector('.modal-footer [data-bs-dismiss]');
        modal.focus();   // вимкнена кнопка губить фокус, і клавіша Escape не спрацювала б
        button.disabled = true;
        cancel.textContent = 'Зупинити';
        let failed = 0;
        let stopped = false;
        for (const row of content.querySelectorAll('[data-send-url]')) {
            if (current.closed || stopped) {
                mark(row, 'Не відправлялось');
                continue;
            }
            mark(row, 'Відправляємо...');
            try {
                await readResponse(fetch(row.dataset.sendUrl, { method: 'POST', headers: { 'X-CSRFToken': csrftoken } }));
                mark(row, 'Відправлено', 'done');
            } catch (error) {
                failed += 1;
                stopped = error.status !== 409;   // сервер не відповідає — решту не чіпаємо
                mark(row, error.message, 'failed');
            }
            row.scrollIntoView({ block: 'nearest' });
        }
        current.running = false;
        if (current.closed) {
            current.onSent();
        } else if (failed) {
            button.remove();
            cancel.textContent = 'Закрити';
        } else {
            $(modal).modal('hide');
        }
    }

    content.addEventListener('click', function (event) {
        const button = event.target.closest('[data-send-confirm]');
        if (!button || button.disabled) return;
        run.started = run.running = true;
        sendAll(run, button);
    });

    modal.addEventListener('hide.bs.modal', function () { run.closed = true; });
    modal.addEventListener('hidden.bs.modal', function () {
        // і після відмови: частину вже могло бути відправлено; якщо запит ще триває — оновить sendAll
        if (run.started && !run.running) run.onSent();
    });
})();
