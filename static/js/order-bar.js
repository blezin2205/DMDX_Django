/* Панель оформлення: нове чи існуюче, дата, захист від випадкового й повторного надсилання.
   Сторінка сама вмикає кнопки: слухає change форми. */
(function () {
    const form = document.querySelector('[data-order-form]');
    if (!form) return;
    const find = (selector) => form.querySelector(selector);
    const date = find('#id_dateToSend');
    const days = Array.from(form.querySelectorAll('.go-day'));
    const label = find('#go-create span');
    const createLabel = label.textContent;

    function day(offset) {
        const value = new Date();
        value.setDate(value.getDate() + Number(offset));
        return [value.getFullYear(), value.getMonth() + 1, value.getDate()].map((n) => String(n).padStart(2, '0')).join('-');
    }

    function sync() {
        // у кошику ці поля з'являються після вибору організації
        const target = find('#uncompleted_orders');
        const toExisting = Boolean(find('#addToExisting:checked'));
        if (target) target.hidden = !toExisting;
        const linking = find('#cart-link-preorder');
        if (linking) linking.hidden = linking.disabled = toExisting;
        const preorder = find('[name="selected_non_completed_preorder"]:checked');
        const kind = find('#cart-preorder-type');
        const existing = toExisting ? target.value : preorder ? preorder.value : '';
        if (kind) kind.hidden = Boolean(existing);
        if (existing) label.textContent = 'Додати до №' + existing;
        else label.textContent = find('[name="preorderType"][value="new_agreement"]:checked') ? 'Створити договір' : createLabel;
        days.forEach((button) => button.setAttribute('aria-pressed', String(date.value === day(button.dataset.day))));
    }

    days.forEach((button) => button.addEventListener('click', () => {
        const value = day(button.dataset.day);
        date.value = date.value === value ? '' : value;
        sync();
    }));
    form.addEventListener('change', sync);
    document.body.addEventListener('htmx:afterSettle', (event) => { if (form.contains(event.target)) sync(); });

    // коментар в один рядок росте разом із текстом; у кошиках поле одразу високе
    const comment = find('.go-comment');
    function fitComment() {
        if (comment.rows > 1) return;
        comment.style.height = 'auto';
        comment.style.height = comment.scrollHeight + comment.offsetHeight - comment.clientHeight + 'px';
    }
    comment.addEventListener('input', fitComment);
    window.addEventListener('resize', fitComment);

    // Enter у полі не створює замовлення випадково
    form.addEventListener('keydown', (event) => {
        if (event.key === 'Enter' && event.target.matches('input')) {
            event.preventDefault();
            event.target.blur();
        }
    });

    // повторне натискання не дублює замовлення
    form.addEventListener('submit', (event) => {
        if (form.dataset.sent) { event.preventDefault(); return; }
        form.dataset.sent = '1';
        setTimeout(() => form.querySelectorAll('.go-actions [type="submit"]').forEach((button) => { button.disabled = true; }));
    });
    window.addEventListener('pageshow', () => {
        delete form.dataset.sent;
        form.dispatchEvent(new Event('change'));
        fitComment();
    });
    sync();
    fitComment();
})();
