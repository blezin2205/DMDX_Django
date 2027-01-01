/* Завантаження кодів списком: нова поставка або додавання до наявної. */
(function () {
    const form = document.getElementById('upload-form');
    if (!form) return;
    const text = form.querySelector('textarea');
    const button = form.querySelector('[type="submit"]');
    const label = button.querySelector('span');
    const caption = label.textContent;
    const errorBox = document.getElementById('upload-error');
    let sending = false;

    const codes = () => text.value.trim().split(/\s+/).filter(Boolean).length;

    function refresh() {
        const n = codes();
        document.getElementById('upload-count').textContent = n ? 'Кодів: ' + n : '';
        button.disabled = sending || !n;
        label.textContent = sending ? 'Зберігаю…' : caption;
    }

    function fail(message) {
        errorBox.querySelector('span').textContent = message;
        errorBox.hidden = !message;
        if (message) errorBox.scrollIntoView({ block: 'center' });
    }

    text.addEventListener('input', refresh);
    form.addEventListener('change', () => text.focus());
    form.addEventListener('submit', async (event) => {
        event.preventDefault();
        if (sending || !codes()) return;
        sending = true;
        fail('');
        refresh();
        try {
            const response = await fetch(form.dataset.url, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrftoken },
                body: JSON.stringify({
                    barcode_type: form.querySelector('[name="barcode_type"]:checked').value,
                    description: text.value,
                    deliveryOrderId: form.dataset.delivery || null,
                }),
            });
            const data = await response.json().catch(() => ({}));
            if (response.ok && data.delivery_order_id) {
                window.location.href = '/all_deliveries/' + data.delivery_order_id;
                return;
            }
            fail(data.message || 'Сервер не зміг зберегти коди (помилка ' + response.status + '). Текст лишився в полі.');
        } catch (error) {
            fail('Немає звʼязку із сервером. Перш ніж надсилати ще раз, перевірте в списку поставок, чи коди не збереглися.');
        }
        sending = false;
        refresh();
    });
    // після «назад» браузер повертає сторінку з памʼяті — кнопка має знову працювати
    window.addEventListener('pageshow', () => { sending = false; refresh(); });
    refresh();
})();
