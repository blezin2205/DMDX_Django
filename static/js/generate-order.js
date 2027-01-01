/* Створення замовлення з передзамовлення: вибір партій і броні, підсумок, вкладки. */
(function () {
    const form = document.getElementById('generate-order-form');
    if (!form) return;

    const byId = (id) => document.getElementById(id);
    const rows = Array.from(form.querySelectorAll('.go-row')).map((el) => ({
        el,
        debt: Number(el.dataset.debt),
        left: Number(el.dataset.left),
        placed: Number(el.dataset.placed),
        booked: el.querySelector('input[name="booked_items_id"]'),
        note: el.querySelector('.go-picked'),
        lots: Array.from(el.querySelectorAll('.go-pick')).map((pick) => ({
            count: pick.querySelector('.go-count'),
            check: pick.querySelector('.go-check'),
            touched: false,
        })),
    }));
    const createButton = byId('go-create');
    const bookButton = byId('go-book');

    const stockPicked = (row, except) => row.lots.reduce(
        (sum, lot) => sum + (lot !== except && lot.check.checked ? Number(lot.count.value) || 0 : 0), 0);

    function plural(n, one, few, many) {
        const ten = n % 10, hundred = n % 100;
        if (ten === 1 && hundred !== 11) return one;
        return ten >= 2 && ten <= 4 && (hundred < 12 || hundred > 14) ? few : many;
    }

    function update() {
        let items = 0, units = 0, over = 0, stock = 0;
        rows.forEach((row) => {
            const fromStock = stockPicked(row);
            const fromBooked = row.booked && row.booked.checked ? Number(row.booked.dataset.count) : 0;
            const picked = fromStock + fromBooked;
            // бронь входить у борг, тож зі складу зайве — все, що понад left
            const isOver = fromStock > row.left;
            row.el.classList.toggle('is-picked', picked > 0);
            row.note.hidden = !picked;
            row.note.textContent = picked ? 'вибр. ' + picked : '';
            row.note.classList.toggle('is-over', picked > 0 && isOver);
            row.note.title = picked && isOver ? 'Більше, ніж треба: борг ' + row.debt
                + (row.placed ? ', з них уже в замовленнях ' + row.placed : '') : '';
            if (picked) items += 1;
            if (picked && isOver) over += 1;
            units += picked;
            stock += fromStock;
        });
        byId('go-total').textContent = items
            ? items + ' ' + plural(items, 'товар', 'товари', 'товарів') + ', ' + units + ' шт.' : 'Нічого не вибрано';
        byId('go-over').hidden = !over;
        byId('go-over').textContent = over ? 'Більше, ніж треба: ' + over : '';
        byId('go-clear').hidden = !items;
        createButton.disabled = !items;
        bookButton.disabled = !stock;
    }

    /* ---- вибір ---- */
    rows.forEach((row) => row.lots.forEach((lot) => {
        lot.count.addEventListener('input', () => {
            const max = Number(lot.count.max);
            if (Number(lot.count.value) > max) lot.count.value = max;
            if (Number(lot.count.value) < 0) lot.count.value = 0;
            lot.touched = true;
            lot.check.checked = Number(lot.count.value) > 0;
            update();
        });
        lot.count.addEventListener('change', () => {
            lot.count.value = Math.floor(Number(lot.count.value)) || 0;
            lot.check.checked = Number(lot.count.value) > 0;
            update();
        });
        lot.check.addEventListener('change', () => {
            if (lot.check.checked) {
                // кількість не змінювали вручну — пропонуємо те, чого ще бракує після інших партій
                const rest = Math.min(row.left - stockPicked(row, lot), Number(lot.count.max));
                if (!lot.touched && rest > 0) lot.count.value = rest;
                if (!(Number(lot.count.value) > 0)) lot.count.value = 1;
            }
            update();
        });
    }));
    form.addEventListener('change', update);

    byId('go-pick-all').addEventListener('click', () => {
        rows.filter((row) => !row.el.hidden).forEach((row) => {
            if (row.booked) row.booked.checked = true;
            let rest = row.left - stockPicked(row);
            row.lots.forEach((lot) => {
                if (rest <= 0 || lot.check.checked || lot.check.dataset.expiry === 'expired') return;
                const take = Math.min(rest, Number(lot.count.max));
                lot.count.value = take;
                lot.check.checked = true;
                rest -= take;
            });
        });
        update();
    });

    byId('go-clear').addEventListener('click', () => {
        rows.forEach((row) => {
            if (row.booked) row.booked.checked = false;
            row.lots.forEach((lot) => {
                lot.check.checked = false;
                lot.touched = false;
                lot.count.value = lot.count.dataset.suggest;
            });
        });
        update();
    });

    /* ---- вкладки: лише ховають рядки, вибір лишається ---- */
    const tabs = Array.from(form.querySelectorAll('.crm-tab'));
    tabs.forEach((tab) => tab.addEventListener('click', () => {
        const group = tab.dataset.group;
        tabs.forEach((other) => other.setAttribute('aria-pressed', String(other === tab)));
        rows.forEach((row) => { row.el.hidden = Boolean(group) && row.el.dataset.group !== group; });
        byId('go-none').hidden = !rows.length || rows.some((row) => !row.el.hidden);
    }));

    update();
})();
