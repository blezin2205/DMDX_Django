/* Каталог клієнта й аналітика передзамовлень: фото, пошук у таблиці, помилка додавання в кошик. */
(function () {
    document.addEventListener('click', (event) => {
        const link = event.target.closest('a[data-photo]');
        if (!link || event.metaKey || event.ctrlKey || event.shiftKey) return;
        event.preventDefault();
        const modal = document.getElementById('cp-photo');
        const image = modal.querySelector('img');
        modal.querySelector('.modal-title').textContent = link.dataset.title;
        modal.querySelector('.md-image a').href = image.src = link.href;
        image.alt = link.dataset.title;
        bootstrap.Modal.getOrCreateInstance(modal).show();
    });

    const search = document.getElementById('cp-search');
    if (search) {
        const rows = [...document.querySelectorAll('#cp-rows tr')];
        const filter = () => {
            const words = search.value.toLowerCase().split(/\s+/).filter(Boolean);
            let found = 0;
            rows.forEach((row) => {
                const text = row.dataset.find.toLowerCase();
                row.hidden = !words.every((word) => text.includes(word));
                if (!row.hidden) found += 1;
            });
            document.getElementById('cp-none').hidden = found > 0;
        };
        search.addEventListener('input', filter);
        filter();   // браузер міг повернути введений текст після «Назад»
    }

    // товар не додано: сервер пояснює причину (наприклад, незавершений кошик іншої організації)
    let hideTimer;
    function showError(text) {
        let note = document.getElementById('cp-error');
        if (!note) {
            note = document.createElement('p');
            note.id = 'cp-error';
            note.setAttribute('role', 'alert');
            document.body.append(note);
        }
        note.textContent = text;
        note.hidden = false;
        clearTimeout(hideTimer);
        hideTimer = setTimeout(() => { note.hidden = true; }, 8000);
    }
    document.body.addEventListener('htmx:responseError', (event) => {
        if (!event.target.closest('.add-btn')) return;
        const reply = event.detail.xhr;
        showError(reply.status === 400 && reply.responseText ? reply.responseText : 'Не вдалося додати товар. Оновіть сторінку й спробуйте ще раз.');
    });
    document.body.addEventListener('htmx:sendError', () => showError('Немає звʼязку із сервером. Перевірте інтернет і спробуйте ще раз.'));
})();
