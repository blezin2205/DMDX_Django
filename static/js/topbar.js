/* Меню шапки: та сама панель відкривається кнопкою користувача або «бургером». */
(function () {
    const menu = document.getElementById('tb-menu');
    const toggles = document.querySelectorAll('[data-tb-toggle]');
    if (!menu || !toggles.length) return;

    function setOpen(open) {
        menu.hidden = !open;
        toggles.forEach((button) => button.setAttribute('aria-expanded', String(open)));
    }

    toggles.forEach((button) => button.addEventListener('click', () => setOpen(menu.hidden)));
    document.addEventListener('click', (event) => {
        if (menu.hidden || event.target.closest('[data-tb-toggle]')) return;
        // пункт «Накладні НП» у меню відкриває вікно — меню тоді закриваємо
        if (!menu.contains(event.target) || event.target.closest('[data-bs-toggle="modal"]')) setOpen(false);
    });
    document.addEventListener('keydown', (event) => {
        if (event.key !== 'Escape' || menu.hidden) return;
        setOpen(false);
        const visible = [...toggles].find((button) => button.offsetParent);
        if (visible) visible.focus();
    });
    // повернення кнопкою браузера «назад» не має показувати відкрите меню
    window.addEventListener('pageshow', () => setOpen(false));
})();
