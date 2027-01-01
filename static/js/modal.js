/* Вікна, вміст яких завантажується із сервера. Вигляд — modals.css.
   showModal(вікно, місце для вмісту, адреса, напис під час завантаження, дія після завантаження, розмір: '', 'md-lg' або 'md-xl')
   openFormModal(адреса, дія після збереження, розмір) — форма у спільному вікні #addNewLotModal. */

const MODAL_OFFLINE = 'Немає звʼязку із сервером. Перевірте інтернет і спробуйте ще раз.';

const modalShell = (content, body) => {
    // у вікні з власним заголовком (історія, передзамовлення) другий заголовок не потрібен
    const inner = content.is('.modal-content')
        ? '<div class="modal-header"><div></div><button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="Закрити"></button></div><div class="modal-body"></div>'
        : '<div></div>';
    content.html(inner);
    content.children().last().append(body);
};

const showLoadingSpinner = (content, title) => {
    const body = document.createElement('div');
    body.className = 'md-wait';
    body.setAttribute('role', 'status');
    body.innerHTML = '<span class="spinner-border" aria-hidden="true"></span>';
    body.append(title || 'Завантаження...');
    modalShell(content, body);
};

const showModalError = (content, message) => {
    const body = document.createElement('p');
    body.className = 'md-error';
    body.setAttribute('role', 'alert');
    body.textContent = message;
    modalShell(content, body);
};

const fillModal = (content, html) => {
    content.html(html);
    if (window.htmx) htmx.process(content[0]);
    content.find('input[name="expiredDate"]').each(function () {
        this.addEventListener('input', handleDateInput);
        this.addEventListener('input', () => this.setCustomValidity(''));
        this.addEventListener('blur', handleDateBlur);
    });
};

// Відповідь сервера: текст помилки зрозумілою мовою; завершений сеанс веде на вхід
const readResponse = async (request) => {
    let response;
    try { response = await request; } catch (error) { throw new Error(MODAL_OFFLINE); }
    if (response.redirected && new URL(response.url).pathname.startsWith('/login')) {
        window.location.reload();
        throw new Error('Сеанс завершився. Увійдіть ще раз.');
    }
    const isJson = (response.headers.get('Content-Type') || '').includes('application/json');
    if (!response.ok) {
        const data = isJson ? await response.json().catch(() => ({})) : {};
        const error = new Error(data.error || {
            403: 'У вас немає прав на цю дію.',
            404: 'Запису вже немає. Оновіть сторінку.',
        }[response.status] || 'Помилка сервера. Спробуйте ще раз.');
        error.status = response.status;
        throw error;
    }
    return isJson ? response.json() : response.text();
};

const showModal = (modalId, contentElement, fetchUrl, title, onSuccess, size = '') => {
    const modal = $(modalId);
    const content = $(contentElement);
    // якщо за цей час відкрили інше вікно, запізніла відповідь не затирає його вміст
    const request = {};
    content[0].modalRequest = request;

    modal.find('.modal-dialog').removeClass('md-lg md-xl').addClass(size);
    showLoadingSpinner(content, title);
    modal.modal('show');

    readResponse(fetch(fetchUrl))
        .then((data) => {
            if (content[0].modalRequest !== request) return;
            fillModal(content, data);
            if (onSuccess) onSuccess(data);
        })
        .catch((error) => {
            if (content[0].modalRequest === request) showModalError(content, error.message);
        });
};

const openFormModal = (url, onSaved, size = '') => {
    const content = $('#addNewLotContent');
    const form = $('#addNewLotForm');
    form.off('submit');
    showModal('#addNewLotModal', '#addNewLotContent', url, 'Завантаження форми...', () => {
        const first = content[0].querySelector('.modal-body :is(input:not([type="hidden"], [type="radio"], [type="checkbox"], [type="file"]), textarea)');
        if (first && window.matchMedia('(pointer: fine)').matches) first.focus();
        form.on('submit', async function (event) {
            event.preventDefault();
            const submitter = event.originalEvent.submitter;
            if (submitter && submitter.dataset.confirm && !confirm(submitter.dataset.confirm)) return;
            const data = new FormData(this);
            data.append(submitter && submitter.name ? submitter.name : 'save', '');
            const request = content[0].modalRequest;
            const buttons = content[0].querySelectorAll('.modal-footer button');
            // вимкнена кнопка губить фокус, і без цього вікно не закривалося б клавішею Escape
            $('#addNewLotModal')[0].focus();
            buttons.forEach((button) => { button.disabled = true; });
            content.find('.md-error').remove();
            try {
                const result = await readResponse(fetch(url, { method: 'POST', body: data, headers: { 'X-CSRFToken': csrftoken } }));
                const here = content[0].modalRequest === request;
                if (typeof result === 'string') {
                    // форма з помилками (зокрема від Нової Пошти) — у тому ж вікні
                    if (!here) return;
                    fillModal(content, result);
                    const problem = content[0].querySelector('.md-error, .is-bad');
                    if (problem) problem.scrollIntoView({ block: 'nearest' });
                    return;
                }
                if (here) $('#addNewLotModal').modal('hide');
                onSaved(result);
            } catch (error) {
                if (content[0].modalRequest !== request) return;
                buttons.forEach((button) => { button.disabled = false; });
                const note = document.createElement('p');
                note.className = 'md-error';
                note.setAttribute('role', 'alert');
                note.textContent = error.message;
                content[0].querySelector('.modal-body').prepend(note);
                note.scrollIntoView({ block: 'nearest' });
            }
        });
    }, size);
};
