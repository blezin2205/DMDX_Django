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
        syncLinks();
    }

    /* ---- прив'язати можна лише до передзамовлення, де є товар, який зараз береться з кошика ---- */
    function syncLinks() {
        const box = byId('cart-link-preorder');
        if (!box) return;
        const taken = new Set(rows().filter((row) => Number(field(row).value) > 0).map((row) => row.dataset.good));
        let any = false;
        box.querySelectorAll('[data-goods]').forEach((option) => {
            const common = option.dataset.goods.split(' ').filter((good) => good && taken.has(good)).length;
            const radio = option.querySelector('input');
            const chip = option.querySelector('[data-common]');
            any = any || common > 0;
            option.classList.toggle('is-off', !common);
            radio.disabled = !common;
            if (!common && radio.checked) box.querySelector('input[value=""]').checked = true;
            chip.textContent = common ? 'Спільних товарів: ' + common : 'Немає що зарахувати';
            chip.classList.toggle('oc-chip--green', common > 0);
            chip.classList.toggle('oc-chip--ghost', !common);
        });
        box.querySelector('[data-link-some]').hidden = !any;
        box.querySelector('[data-link-none]').hidden = any;
    }
    document.body.addEventListener('htmx:afterSettle', (event) => { if (event.target.id === 'cart-target') syncLinks(); });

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

    /* ---- місто й пошук за назвою звужують список організацій ---- */
    if (place) {
        const search = byId('cart-place-search');
        const empty = place.options[0];
        const emptyText = empty.textContent;
        // апостроф і лапки в назвах набирають по-різному
        const plain = (text) => text.toLocaleLowerCase('uk').replace(/['’‘ʼ`´"“”„«»]/g, '').replace(/\s+/g, ' ').trim();
        const groups = Array.from(place.querySelectorAll('optgroup')).map((group) => ({
            group, options: Array.from(group.children).map((option) => ({ option, key: plain(option.textContent) })),
        }));
        const shown = () => place.querySelectorAll('optgroup option');
        const narrow = () => {
            const chosen = place.value;
            const words = plain(search.value).split(' ').filter(Boolean);
            groups.forEach(({ group, options }) => {
                group.remove();
                if (city && city.value && group.dataset.city !== city.value) return;
                const found = options.filter(({ key }) => words.every((word) => key.includes(word)));
                group.replaceChildren(...found.map(({ option }) => option));
                if (found.length) place.append(group);
            });
            place.value = chosen;
            if (place.value !== chosen) place.value = '';
            const count = shown().length;
            empty.textContent = !words.length ? emptyText : count ? 'Знайдено: ' + count + ', виберіть' : 'Нічого не знайдено';
            if (place.value !== chosen) place.dispatchEvent(new Event('change', { bubbles: true }));
        };
        if (city) city.addEventListener('change', narrow);
        search.addEventListener('input', narrow);
        // Enter вибирає єдину знайдену організацію, інакше переводить до списку
        search.addEventListener('keydown', (event) => {
            if (event.key !== 'Enter') return;
            event.preventDefault();
            event.stopPropagation();
            const found = shown();
            if (search.value.trim() && found.length === 1 && place.value !== found[0].value) {
                place.value = found[0].value;
                place.dispatchEvent(new Event('change', { bubbles: true }));
            }
            if (found.length) place.focus();
        });
        window.addEventListener('pageshow', narrow);
        narrow();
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
