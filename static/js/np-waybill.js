/* Вікно накладної НП на сторінці замовлень: кілька місць, документи, створення й друк. */
function initNpWaybill() {
    const form = document.getElementById('npOrderForm');
    const error = form.querySelector('.md-error[hidden]');
    const template = form.querySelector('template');
    const tools = form.querySelector('.np-tools');
    const sizes = ['weight', 'width', 'length', 'height'];
    // namedItem, бо elements.length — це кількість полів, а не поле «довжина»
    const size = (name) => form.elements.namedItem(name);
    const places = () => form.querySelectorAll('[data-place]');

    function number() {
        places().forEach((place, index) => { place.querySelector('b').textContent = 'Місце ' + (index + 1); });
    }
    function addPlace(copy) {
        const place = template.content.firstElementChild.cloneNode(true);
        if (copy) sizes.forEach((name) => { place.querySelector(`[name="${name}_input_field"]`).value = size(name).value; });
        tools.before(place);
        number();
        if (!copy) place.querySelector('input').focus();
    }
    form.querySelector('[data-place-add]').addEventListener('click', () => addPlace(false));
    form.querySelector('[data-place-copy]').addEventListener('click', () => addPlace(true));
    form.addEventListener('click', (event) => {
        const button = event.target.closest('[data-place-remove]');
        if (!button) return;
        button.closest('[data-place]').remove();
        number();
    });

    // для документів підставляються найменші вага й розміри, для посилки повертаються введені
    let parcel = null;
    form.elements.cargo_type.addEventListener('change', (event) => {
        const documents = event.target.value === 'Documents';
        if (documents === Boolean(parcel)) return;
        if (documents) {
            parcel = sizes.map((name) => size(name).value);
            sizes.forEach((name) => { size(name).value = name === 'weight' ? '0.1' : '1'; });
        } else {
            sizes.forEach((name, index) => { size(name).value = parcel[index]; });
            parcel = null;
        }
    });

    form.addEventListener('submit', async (event) => {
        event.preventDefault();
        const data = new FormData(form);
        data.append(event.submitter ? event.submitter.name : 'save_and_exit', '1');
        const buttons = form.querySelectorAll('.modal-footer button');
        form.closest('.modal').focus();   // щоб Escape працював і після помилки
        buttons.forEach((button) => { button.disabled = true; });
        error.hidden = true;
        let result;
        try {
            result = await readResponse(fetch(form.action, { method: 'POST', body: data, headers: { 'X-CSRFToken': csrftoken } }));
        } catch (e) {
            result = { message: e.message + ' Перед повтором перевірте, чи накладна не створилася.' };
        }
        if (result.status === 'success') {
            const card = `#order_preview_cell${result.order_id}`;
            if (document.querySelector(card)) htmx.ajax('POST', `orderCellUpdateNPStatus/${result.order_id}`, { target: card, swap: 'outerHTML' });
            const printed = !result.url_to_redirect || window.open(result.url_to_redirect, '_blank');
            if (!form.isConnected) return;
            if (printed) {
                $('#npModal').modal('hide');
                return;
            }
            // браузер заблокував нове вікно — даємо посилання на друк
            form.innerHTML = '<div class="modal-body"><p class="mb-2">Накладну створено. Браузер не дав відкрити друк сам.</p><a class="crm-btn" target="_blank" rel="noopener"><i class="bi bi-printer"></i>Відкрити друк</a></div>';
            form.querySelector('a').href = result.url_to_redirect;
            return;
        }
        buttons.forEach((button) => { button.disabled = false; });
        error.textContent = result.message || 'Накладну не створено. Спробуйте ще раз.';
        error.hidden = false;
        error.scrollIntoView({ block: 'nearest' });
    });
}
