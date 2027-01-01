/* Редагування клієнта: захист ЄДРПОУ від випадкової зміни, новий контакт без втрати введеного. */
(function () {
    const code = document.querySelector('.ce-code');
    const input = code.querySelector('input');
    function lock(on) {
        input.readOnly = on;
        code.querySelector('[data-code-edit]').hidden = !on;
        code.querySelector('[data-code-cancel]').hidden = on;
        code.querySelector('[data-code-hint]').hidden = on;
    }
    code.querySelector('[data-code-edit]').addEventListener('click', () => { lock(false); input.focus(); input.select(); });
    code.querySelector('[data-code-cancel]').addEventListener('click', () => { input.value = code.dataset.code; lock(true); });
    lock(input.value === code.dataset.code && !code.classList.contains('is-bad'));

    // новий контакт зʼявляється у списку й одразу вибирається; решта полів не змінюється
    document.querySelector('[data-add-worker]').addEventListener('click', (event) => {
        openFormModal(event.currentTarget.dataset.addWorker, async () => {
            const before = document.getElementById('id_worker_NP');
            const known = [...before.options].map((option) => option.value);
            const picked = before.value;
            await htmx.ajax('GET', location.pathname + '?part=worker', { target: '#ce-worker', swap: 'innerHTML' });
            const select = document.getElementById('id_worker_NP');
            const added = [...select.options].find((option) => !known.includes(option.value));
            select.value = added ? added.value : picked;
            if (added) return;
            const note = document.createElement('p');
            note.className = 'ex-err';
            note.textContent = 'Контакт збережено, але не для Нової Пошти, тому у списку його немає.';
            select.after(note);
        });
    });
    // адреса додається один раз, навіть якщо натиснути двічі
    const address = document.getElementById('ce-new-address').closest('form');
    address.addEventListener('htmx:beforeRequest', (event) => {
        if (event.target === address) address.querySelectorAll('.np-add').forEach((button) => { button.disabled = true; });
    });
    address.addEventListener('htmx:afterRequest', (event) => {
        if (event.target !== address || event.detail.successful) return;
        address.querySelectorAll('.np-add').forEach((button) => { button.disabled = false; });
        alert('Не вдалося додати адресу. Спробуйте ще раз.');
    });
})();
