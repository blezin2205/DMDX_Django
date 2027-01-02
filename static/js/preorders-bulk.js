/* Передзамовлення: вікна «Закрити» й «Excel і Замовлено у виробника», повернення з архіву.
   Кнопки: [data-preorder-bulk="close" | "order"] і [data-reopen-url]. */
(function () {
    const modal = document.getElementById('preorderBulkModal');
    const content = document.getElementById('preorderBulkModalContent');
    const headers = { 'X-CSRFToken': csrftoken };
    let run = null;   // поточне відкриття вікна

    function refreshPage() {
        if (document.getElementById('preorders-refresh')) htmx.trigger(document.body, 'preordersChanged');
        else window.location.reload();
    }

    document.addEventListener('click', async function (event) {
        const opener = event.target.closest('[data-preorder-bulk]');
        if (opener) {
            const ids = Array.from(document.querySelectorAll('.preorder-selection-checkbox:checked'), (box) => box.value);
            if (!ids.length) return;
            const url = opener.dataset.preorderBulk === 'close' ? modal.dataset.closeUrl : modal.dataset.orderUrl;
            run = { closed: false };
            showModal('#preorderBulkModal', '#preorderBulkModalContent',
                `${url}?ids=${ids.join(',')}`, 'Перевіряємо передзамовлення...', null, 'md-lg');
            return;
        }
        const reopen = event.target.closest('[data-reopen-url]');
        if (!reopen || reopen.disabled || !confirm(reopen.dataset.confirm)) return;
        reopen.disabled = true;
        try {
            await readResponse(fetch(reopen.dataset.reopenUrl, { method: 'POST', headers: headers }));
            refreshPage();
        } catch (error) {
            reopen.disabled = false;
            alert(error.message);
        }
    });

    if (!modal) return;

    function mark(row, text, state) {
        const cell = row.querySelector('.od-result');
        cell.textContent = text;
        cell.className = 'od-result' + (state ? ' is-' + state : '');
    }

    async function closeAll(current, button) {
        const cancel = content.querySelector('.modal-footer [data-bs-dismiss]');
        modal.focus();   // вимкнена кнопка губить фокус, і клавіша Escape не спрацювала б
        button.disabled = true;
        cancel.textContent = 'Зупинити';
        let failed = 0;
        let stopped = false;
        for (const row of content.querySelectorAll('[data-close-url]')) {
            if (current.closed || stopped) {
                mark(row, 'Не закривалось');
                continue;
            }
            mark(row, 'Закриваємо...');
            try {
                const result = await readResponse(fetch(row.dataset.closeUrl, { method: 'POST', headers: headers }));
                mark(row, 'Закрито' + (result.released ? `, знято з броні: ${result.released} шт.` : ''), 'done');
            } catch (error) {
                failed += 1;
                stopped = error.status !== 409;   // сервер не відповідає — решту не чіпаємо
                mark(row, error.message, 'failed');
            }
            row.scrollIntoView({ block: 'nearest' });
        }
        current.running = false;
        if (current.closed) {
            refreshPage();
        } else if (failed) {
            button.remove();
            cancel.textContent = 'Закрити вікно';
        } else {
            $(modal).modal('hide');
        }
    }

    async function downloadExcel(current, button) {
        modal.focus();
        button.disabled = true;
        content.querySelectorAll('.md-error').forEach((note) => note.remove());
        const label = button.innerHTML;
        button.textContent = 'Створюємо файл...';
        const body = new FormData();
        button.dataset.ids.split(',').forEach((id) => body.append('ids', id));
        try {
            const request = fetch(button.dataset.orderConfirm, { method: 'POST', headers: headers, body: body });
            const response = await request.catch(() => null);
            if (!response || !response.ok || response.redirected) {
                await readResponse(request);
                throw new Error('Файл не отримано. Спробуйте ще раз.');
            }
            const file = await response.blob().catch(() => { throw new Error('Файл не довантажився. Оновіть сторінку й перевірте статуси.'); });
            const link = document.createElement('a');
            const name = /filename\*=utf-8''([^;]+)/i.exec(response.headers.get('Content-Disposition') || '');
            link.href = URL.createObjectURL(file);
            link.download = name ? decodeURIComponent(name[1]) : 'Передзамовлення.xlsx';
            document.body.append(link);
            link.click();
            link.remove();
            setTimeout(() => URL.revokeObjectURL(link.href), 60000);
            current.running = false;
            if (current.closed) refreshPage();
            else $(modal).modal('hide');
        } catch (error) {
            current.running = false;
            if (current.closed) { refreshPage(); return; }
            button.disabled = false;
            button.innerHTML = label;
            const note = document.createElement('p');
            note.className = 'md-error';
            note.setAttribute('role', 'alert');
            note.textContent = error.message;
            content.querySelector('.modal-body').prepend(note);
            note.scrollIntoView({ block: 'nearest' });
        }
    }

    content.addEventListener('click', function (event) {
        const button = event.target.closest('[data-close-confirm], [data-order-confirm]');
        if (!button || button.disabled) return;
        run.started = run.running = true;
        if ('closeConfirm' in button.dataset) closeAll(run, button);
        else downloadExcel(run, button);
    });

    modal.addEventListener('hide.bs.modal', function () { run.closed = true; });
    modal.addEventListener('hidden.bs.modal', function () {
        // і після відмови: частину вже могло бути закрито; якщо запит ще триває, список оновиться після нього
        if (run.started && !run.running) refreshPage();
    });
})();
