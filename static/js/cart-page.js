/* Кошики: − / + біля кількості, прибирання рядків, вибір організації й підсумок.
   Дата, «до існуючого» і захист від повторного надсилання — order-bar.js. */
(function () {
    const form = document.getElementById('cart-form');
    if (!form) return;
    const byId = (id) => document.getElementById(id);
    const rows = () => Array.from(form.querySelectorAll('[data-line-url]'));
    const field = (row) => row.querySelector('.ct-qty input');
    const pending = new Map();
    const place = form.querySelector('select[name="place_id"]');
    const city = byId('cart-city');

    function update() {
        let items = 0, units = 0;
        rows().forEach((row) => {
            const input = field(row);
            const count = Number(input.value) || 0;
            row.classList.toggle('is-skipped', !count);
            row.querySelector('[data-step="1"]').disabled = Boolean(input.max) && count >= Number(input.max);
            if (count) { items += 1; units += count; }
        });
        const needPlace = Boolean(place) && !place.value;
        byId('go-total').textContent = items ? 'Позицій: ' + items + ', ' + units + ' шт.' : 'Нічого не вибрано';
        const hint = byId('cart-hint');
        if (hint) hint.hidden = !needPlace;
        form.querySelectorAll('.go-actions [type="submit"]').forEach((button) => { button.disabled = !items || needPlace; });
    }

    /* ---- збереження: кількість лишається в кошику, навіть якщо піти зі сторінки ---- */
    const send = (row, body) => fetch(row.dataset.lineUrl, {
        method: 'POST', body: new URLSearchParams(body), keepalive: true, headers: { 'X-CSRFToken': csrftoken },
    }).then((response) => {
        if (!response.ok) throw new Error(response.status);
        return response.json();
    });
    const refreshBadge = () => htmx.trigger(document.body, form.dataset.badge, {});

    function save(row) {
        clearTimeout(pending.get(row));
        pending.delete(row);
        const count = Number(field(row).value) || 0;
        if (count) send(row, { count }).then(refreshBadge).catch(() => {});
    }

    function saveLater(row) {
        clearTimeout(pending.get(row));
        pending.set(row, setTimeout(() => save(row), 500));
    }

    function remove(row) {
        if (row.dataset.removing) return;
        row.dataset.removing = '1';
        clearTimeout(pending.get(row));
        pending.delete(row);
        send(row, {}).then((data) => {
            if (data.empty) { location.replace(form.dataset.back); return; }
            row.remove();
            // заголовок категорії без товарів більше не потрібен
            form.querySelectorAll('.ct-group').forEach((group) => {
                const next = group.nextElementSibling;
                if (!next || next.classList.contains('ct-group')) group.remove();
            });
            update();
            refreshBadge();
        }).catch(() => {
            delete row.dataset.removing;
            window.alert('Не вдалося прибрати товар із кошика. Оновіть сторінку й спробуйте ще раз.');
        });
    }

    form.addEventListener('click', (event) => {
        const button = event.target.closest('[data-step], [data-remove]');
        if (!button) return;
        const row = button.closest('[data-line-url]');
        if (button.hasAttribute('data-remove')) { remove(row); return; }
        const input = field(row);
        const count = (Number(input.value) || 0) + Number(button.dataset.step);
        if (count <= 0) { remove(row); return; }
        input.value = input.max ? Math.min(count, Number(input.max)) : count;
        update();
        saveLater(row);
    });

    form.addEventListener('input', (event) => {
        if (!event.target.matches('.ct-qty input')) return;
        const input = event.target;
        if (input.max && Number(input.value) > Number(input.max)) input.value = input.max;
        if (Number(input.value) < 0) input.value = 0;
        update();
        saveLater(input.closest('[data-line-url]'));
    });

    form.addEventListener('change', (event) => {
        if (event.target.matches && event.target.matches('.ct-qty input')) event.target.value = Math.floor(Number(event.target.value)) || 0;
        update();
    });

    form.addEventListener('submit', () => { pending.forEach((timer) => clearTimeout(timer)); pending.clear(); });
    window.addEventListener('pagehide', () => Array.from(pending.keys()).forEach(save));

    /* ---- місто звужує список організацій ---- */
    if (city) {
        const groups = Array.from(place.querySelectorAll('optgroup'));
        const showCity = () => {
            const chosen = place.value;
            groups.forEach((group) => group.remove());
            groups.filter((group) => !city.value || group.dataset.city === city.value).forEach((group) => place.append(group));
            place.value = chosen;
            if (place.value !== chosen) place.value = '';
            return place.value !== chosen;
        };
        city.addEventListener('change', () => {
            if (showCity()) place.dispatchEvent(new Event('change', { bubbles: true }));
        });
        showCity();
    }

    /* ---- перегляд передзамовлення зі списку ---- */
    form.addEventListener('click', (event) => {
        const button = event.target.closest('[data-preorder-info]');
        if (!button) return;
        const id = button.dataset.preorderInfo;
        byId('preorderDetailInfoModalInCartLabel').textContent = 'Передзамовлення №' + id;
        showModal('#preorderDetailInfoModalInCart', '#preorderDetailInfoContent', '/preorder-detail-modal/' + id, 'Завантаження...');
    });

    update();
})();
