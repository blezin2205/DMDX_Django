/* Додаткові сторінки: прилади, довідники, форми додавання. Кожен блок працює, лише якщо його розмітка є на сторінці. */
(function () {
    const norm = (text) => text.toLowerCase().trim();
    const matches = (text, query) => norm(query).split(/\s+/).every((word) => norm(text).includes(word));

    /* ---------- вибір зі списку з пошуком ---------- */
    document.querySelectorAll('[data-picker]').forEach((picker) => {
        const options = [...picker.querySelectorAll('.ex-option')];
        const search = picker.querySelector('[data-pick-search]');
        const output = picker.querySelector('[data-picked]');
        function count() {
            const picked = options.filter((option) => option.querySelector('input').checked);
            if (options[0] && options[0].querySelector('input').type === 'radio') output.textContent = picked[0] ? picked[0].textContent.trim() : '';
            else output.textContent = picked.length ? 'вибрано ' + picked.length : '';
        }
        picker.addEventListener('change', count);
        if (search) {
            search.addEventListener('input', () => {
                options.forEach((option) => { option.hidden = !matches(option.textContent, search.value); });
                picker.querySelector('[data-pick-empty]').hidden = options.some((option) => !option.hidden);
            });
            // Enter у пошуку вибирає єдиний знайдений варіант, а не надсилає форму
            search.addEventListener('keydown', (event) => {
                if (event.key !== 'Enter') return;
                event.preventDefault();
                const shown = options.filter((option) => !option.hidden);
                if (shown.length === 1 && search.value.trim()) shown[0].querySelector('input').click();
            });
        }
        count();
        const checked = options.find((option) => option.querySelector('input').checked);
        if (checked) checked.parentNode.scrollTop = checked.offsetTop - checked.parentNode.offsetTop - 40;
    });

    /* ---------- форма надсилається один раз ---------- */
    document.querySelectorAll('form[data-once]').forEach((form) => {
        const lock = (on) => form.querySelectorAll('[type="submit"]').forEach((button) => { button.disabled = on; });
        form.addEventListener('submit', () => setTimeout(() => lock(true)));
        window.addEventListener('pageshow', () => lock(false));
    });

    /* ---------- пароль ---------- */
    const makePassword = document.querySelector('[data-make-password]');
    if (makePassword) {
        const fields = document.querySelectorAll('#id_password1, #id_password2');
        const show = document.querySelector('[data-show-password]');
        const reveal = () => fields.forEach((field) => { field.type = show.checked ? 'text' : 'password'; });
        show.addEventListener('change', reveal);
        makePassword.addEventListener('click', () => {
            const letters = 'abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789';
            const limit = 256 - 256 % letters.length;
            let password = '';
            while (password.length < 12) {
                const [byte] = crypto.getRandomValues(new Uint8Array(1));
                if (byte < limit) password += letters[byte % letters.length];
            }
            fields.forEach((field) => { field.value = password; });
            show.checked = true;
            reveal();
            fields[0].select();
        });
    }

    /* ---------- фото приладу ---------- */
    const photo = document.getElementById('ex-photo');
    if (photo) {
        document.addEventListener('click', (event) => {
            const button = event.target.closest('[data-photo]');
            if (!button) return;
            photo.querySelector('.modal-title').textContent = button.dataset.title;
            photo.querySelector('a').href = photo.querySelector('img').src = button.dataset.photo;
            photo.querySelector('img').alt = button.dataset.title;
            bootstrap.Modal.getOrCreateInstance(photo).show();
        });
    }

    /* ---------- налаштування: перемикач зберігається одразу, а якщо не вдалося — повертається назад ---------- */
    const settings = document.querySelector('[data-settings]');
    if (settings) {
        const saved = settings.querySelector('output');
        const problem = settings.querySelector('.go-error');
        let timer;
        settings.addEventListener('change', async (event) => {
            const input = event.target;
            const value = input.checked;
            input.disabled = true;
            problem.hidden = true;
            saved.textContent = '';
            let ok = false;
            try {
                const response = await fetch(settings.dataset.settings, {
                    method: 'POST', headers: { 'X-CSRFToken': csrftoken }, body: new URLSearchParams({ field: input.name, value }),
                });
                ok = response.status === 204;
            } catch (e) { /* немає звʼязку */ }
            input.disabled = false;
            if (document.activeElement === document.body) input.focus({ preventScroll: true });
            if (!ok) {
                input.checked = !value;
                problem.textContent = 'Не збережено. Перевірте звʼязок, оновіть сторінку й спробуйте ще раз.';
                problem.hidden = false;
                return;
            }
            saved.textContent = 'Збережено';
            clearTimeout(timer);
            timer = setTimeout(() => { saved.textContent = ''; }, 2500);
        });
    }

    /* ---------- довідник: міста й категорії ---------- */
    const rows = document.getElementById('dir-rows');
    if (!rows) return;
    document.querySelector('[data-dir-search]').addEventListener('input', (event) => {
        let shown = 0;
        rows.querySelectorAll('tr').forEach((row) => {
            row.hidden = !matches(row.dataset.name, event.target.value);
            shown += !row.hidden;
        });
        document.getElementById('dir-empty').hidden = shown > 0;
    });
    // кнопка «Зберегти» зʼявляється, щойно назву змінено; Esc повертає попередню
    function edited(input) {
        input.form.querySelector('button').hidden = input.value.trim() === input.closest('tr').dataset.name;
    }
    rows.addEventListener('input', (event) => edited(event.target));
    rows.addEventListener('keydown', (event) => {
        if (event.key !== 'Escape' || event.target.name !== 'name') return;
        event.target.value = event.target.closest('tr').dataset.name;
        edited(event.target);
        event.target.blur();
    });

    const dialog = document.getElementById('ex-delete');
    const form = dialog.querySelector('form');
    const error = dialog.querySelector('.ex-err');
    const submit = form.querySelector('[type="submit"]');
    let row, url, needsName;
    function check() { submit.disabled = needsName && form.confirm.value.trim() !== row.dataset.name.trim(); }
    rows.addEventListener('click', (event) => {
        const button = event.target.closest('[data-delete]');
        if (!button) return;
        row = button.closest('tr');
        url = button.dataset.delete;
        const counts = [...row.querySelectorAll('[data-count]')];
        needsName = counts.length > 0;
        dialog.querySelector('.modal-title').textContent = 'Видалити «' + row.dataset.name + '»?';
        dialog.querySelector('[data-full]').hidden = !needsName;
        dialog.querySelector('[data-empty]').hidden = needsName;
        dialog.querySelector('ul').replaceChildren(...counts.map((cell) => {
            const item = document.createElement('li');
            item.textContent = cell.dataset.label + ': ' + cell.dataset.count;
            return item;
        }));
        dialog.querySelector('label b').textContent = row.dataset.name;
        form.confirm.value = '';
        error.hidden = true;
        check();
        bootstrap.Modal.getOrCreateInstance(dialog).show();
    });
    dialog.addEventListener('shown.bs.modal', () => (needsName ? form.confirm : submit).focus());
    form.addEventListener('input', check);
    form.addEventListener('submit', async (event) => {
        event.preventDefault();
        if (submit.disabled) return;
        submit.disabled = true;
        let message = '';
        try {
            const response = await fetch(url, {
                method: 'POST', headers: { 'X-CSRFToken': csrftoken }, body: new URLSearchParams({ confirm: form.confirm.value }),
            });
            if (!response.ok) message = (await response.json().catch(() => ({}))).error || 'Не вдалося видалити (помилка ' + response.status + ').';
            else if (!(await response.json().catch(() => ({}))).ok) message = 'Не вдалося видалити.';
        } catch (e) {
            message = 'Немає звʼязку із сервером. Оновіть сторінку й перевірте, чи запис ще є.';
        }
        error.textContent = message;
        error.hidden = !message;
        check();
        if (message) return;
        row.remove();
        bootstrap.Modal.getInstance(dialog).hide();
    });
})();
