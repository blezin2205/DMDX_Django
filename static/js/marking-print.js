/* Друк маркування НП: вікно вибору першої клітинки й попередній вигляд першого аркуша. */
function openMarkingPrint(url) {
    showModal('#addNewLotModal', '#addNewLotContent', url + '&modal=1', 'Готуємо аркуш...', () => {
        drawMarking(document.querySelector('#addNewLotContent [data-marking]'), 0);
    });
}

// position 0 — без вибору: лише номери клітинок
function drawMarking(box, position) {
    const cells = box.querySelectorAll('[data-cell]');
    const labels = JSON.parse(box.dataset.labels);
    const total = Number(box.dataset.total);
    cells.forEach((cell, index) => {
        const label = position ? labels[index - position + 1] : null;
        cell.classList.toggle('is-filled', Boolean(label));
        cell.classList.toggle('is-first', index + 1 === position);
        cell.textContent = label ? '' : cell.dataset.cell;
        if (!label) return;
        const view = document.createElement('div');
        const number = document.createElement('b');
        const seat = document.createElement('span');
        view.className = 'np-label';
        number.textContent = '…' + label.number.slice(-6);
        seat.textContent = 'місце ' + label.seat;
        view.append(number, seat);
        cell.append(view);
    });
    const about = box.dataset.exact ? '' : ' Нова Пошта ще не повідомила кількість місць, тому наклейок може бути більше.';
    let text = `Усього наклейок: ${total}.`;
    if (position) {
        const first = Math.min(total, cells.length - position + 1);
        const sheets = 1 + Math.ceil((total - first) / cells.length);
        text = sheets > 1 ? `На першому аркуші: ${first} з ${total}. Усього аркушів: ${sheets}.` : `Усі наклейки (${total}) на одному аркуші.`;
    }
    box.querySelector('[data-marking-info]').textContent = text + about;
}

(function () {
    const preview = (event) => {
        const cell = event.target.closest && event.target.closest('[data-marking] [data-cell]');
        if (cell && !cell.classList.contains('is-first')) drawMarking(cell.closest('[data-marking]'), Number(cell.dataset.cell));
    };
    const reset = (event) => {
        const box = event.target.closest && event.target.closest('[data-marking]');
        if (box && !(event.relatedTarget && box.contains(event.relatedTarget))) drawMarking(box, 0);
    };
    document.addEventListener('mouseover', preview);
    document.addEventListener('focusin', preview);
    document.addEventListener('mouseout', reset);
    document.addEventListener('focusout', reset);
    document.addEventListener('click', (event) => {
        // PDF відкривається в новій вкладці, вікно вже не потрібне
        if (event.target.closest('#addNewLotContent [data-cell]')) $('#addNewLotModal').modal('hide');
    });
    document.addEventListener('DOMContentLoaded', () => {
        document.querySelectorAll('[data-marking]').forEach((box) => drawMarking(box, 0));
    });
})();
