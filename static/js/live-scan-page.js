/* Сторінка live-скану. Розбір коду й пошук у каталозі — delivery-live-scan.js. */
(function () {
    const page = document.getElementById('live-scan');
    if (!page) return;
    const $ = (id) => document.getElementById(id);
    const capture = $('live-capture');
    const status = $('live-status');
    const index = DeliveryLiveScan.buildGeneralSupplyIndex(JSON.parse($('live-catalog').textContent));
    const groups = new Map();
    let deliveryId = page.dataset.delivery;
    let saveUrl = deliveryId ? '/live_scan_delivery_probe/' + deliveryId + '/save/' : page.dataset.saveUrl;
    let total = 0, saved = 0, queued = 0;
    let failed = [];
    let chain = Promise.resolve();
    let hasResult = false;

    /* ---------- стан ---------- */
    const barcodeType = () => page.querySelector('[name="live_barcode_type"]:checked').value;
    const modalOpen = () => document.querySelector('.modal.show');

    function setStatus(kind, title, text) {
        status.dataset.kind = kind;
        status.querySelector('i').className = 'bi ' + { ok: 'bi-check-circle', err: 'bi-question-circle', off: 'bi-hand-index', idle: 'bi-upc-scan' }[kind];
        status.querySelector('b').textContent = title;
        status.querySelector('span').textContent = text || '';
    }

    function ready() {
        if (!hasResult) setStatus('idle', 'Готово до скану', 'Тип: ' + (barcodeType() === 'Siemens' ? 'Siemens' : 'Lifotronic (Data Matrix)'));
        status.classList.remove('is-off');
    }

    function refresh() {
        $('live-total').textContent = total;
        $('live-ok').textContent = saved;
        $('live-queue').textContent = queued;
        $('live-queue-wrap').hidden = !queued;
        $('live-failed').textContent = failed.length;
        $('live-failed-wrap').hidden = !failed.length;
        $('live-retry').disabled = queued > 0;
        ['found', 'missed'].forEach((name) => {
            const section = $('live-' + name);
            const count = section.querySelectorAll('tr[data-group]').length;
            section.querySelector('[data-count]').textContent = count;
            if (name === 'missed') section.hidden = !count;
        });
    }

    /* ---------- таблиці ---------- */
    function cell(tag, className, text) {
        const node = document.createElement(tag);
        node.className = className;
        node.textContent = text || '';
        if (text && className.includes('truncate-cell')) node.title = text;
        return node;
    }

    function groupFor(result, raw) {
        const gs = result.generalSupply;
        const key = gs ? 'gs-' + gs.id : 'unk-' + raw;
        if (groups.has(key)) return groups.get(key);
        const row = document.createElement('tr');
        row.dataset.group = key;
        if (gs) {
            row.append(cell('th', 'col-name text-start', gs.name), cell('td', 'truncate-cell col-pack', gs.package_and_tests),
                cell('td', 'col-category', gs.category), cell('td', 'truncate-cell col-ref', gs.ref), cell('td', 'truncate-cell col-smn', gs.SMN_code));
        } else {
            const name = cell('th', 'col-name text-start');
            name.append(cell('span', 'dl-barcode', raw));
            row.append(name, cell('td', 'col-pack'), cell('td', 'col-category'),
                cell('td', 'col-ref', result.byRef ? result.smn : ''), cell('td', 'col-smn', result.byRef ? '' : result.smn));
        }
        const lots = cell('td', 'supplyRow');
        lots.innerHTML = '<table class="nested-supply-table"><tbody></tbody></table>';
        row.append(lots);
        const body = $(gs ? 'live-found' : 'live-missed').querySelector('tbody');
        const empty = body.querySelector('.dl-none');
        if (empty) empty.remove();
        body.append(row);
        const group = { row, body: lots.querySelector('tbody'), lines: new Map() };
        groups.set(key, group);
        return group;
    }

    function addLine(result, raw) {
        const group = groupFor(result, raw);
        const key = (result.lot || '') + '|' + (result.expiryIso || result.expiryLabel || '');
        let line = group.lines.get(key);
        if (!line) {
            const row = document.createElement('tr');
            const qty = cell('td', 'supply-qty-col'), dot = cell('td', 'ds-dot-col');
            qty.append(cell('span', 'home-qty', '0'));
            dot.append(cell('span', 'ds-dot'));
            row.append(cell('td', 'supply-lot-col', result.lot || '—'), qty, cell('td', 'supply-exp-col', result.expiryLabel || '—'), dot);
            group.body.append(row);
            line = { row, count: 0, waiting: 0, errors: new Set() };
            group.lines.set(key, line);
        }
        line.count += 1;
        line.row.querySelector('.home-qty').textContent = line.count;
        line.row.classList.remove('ds-new');
        void line.row.offsetWidth;
        line.row.classList.add('ds-new');
        return line;
    }

    /* крапка рядка враховує всі його скани, а не лише останній */
    function paint(line) {
        const dot = line.row.querySelector('.ds-dot');
        dot.dataset.state = line.waiting ? 'pending' : line.errors.size ? 'err' : 'ok';
        dot.title = line.waiting ? 'Зберігаю…' : line.errors.size ? 'Не збережено: ' + [...line.errors][0].message : line.note || 'Збережено';
    }

    /* ---------- збереження: по черзі, у порядку сканування ---------- */
    function bindDelivery(id) {
        if (String(id) === deliveryId) return;
        deliveryId = String(id);
        saveUrl = '/live_scan_delivery_probe/' + id + '/save/';
        page.querySelectorAll('[data-delivery-link]').forEach((link) => { link.href = '/all_deliveries/' + id; });
        $('live-open').hidden = false;
        $('live-upload-link').href = '/all_deliveries/' + id + '/add_more_scan_to_exist_delivery_order/';
        $('live-title').textContent = document.title = 'Live-скан · поставка №' + id;
        history.replaceState(null, '', '/live_scan_delivery_probe/' + id + '/');
    }

    async function send(scan) {
        try {
            const response = await fetch(saveUrl, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrftoken },
                body: JSON.stringify({ barcode: scan.raw, barcode_type: scan.type }),
            });
            const data = await response.json().catch(() => ({}));
            if (!response.ok || data.error) throw new Error(data.error || 'помилка сервера ' + response.status);
            bindDelivery(data.delivery_order_id);
            saved += 1;
            // каталог на сторінці міг застаріти — вирішує відповідь сервера
            if (data.recognized !== scan.recognized) {
                scan.line.note = data.recognized ? 'У поставці цей код знайдено' : 'У поставку код записано як «не знайдено»';
                setStatus(data.recognized ? 'ok' : 'err', scan.line.note, scan.raw + ' · оновіть сторінку, щоб підтягнути свіжий каталог');
            }
        } catch (error) {
            scan.message = error instanceof TypeError ? 'немає звʼязку із сервером' : error.message;
            failed.push(scan);
            scan.line.errors.add(scan);
        }
        queued -= 1;
        scan.line.waiting -= 1;
        paint(scan.line);
        refresh();
    }

    function enqueue(scan) {
        queued += 1;
        scan.line.waiting += 1;
        scan.line.errors.delete(scan);
        paint(scan.line);
        chain = chain.then(() => send(scan));
    }

    $('live-retry').addEventListener('click', () => {
        const again = failed;
        failed = [];
        again.forEach(enqueue);
        refresh();
        capture.focus();
    });

    window.addEventListener('beforeunload', (event) => {
        if (!queued && !failed.length) return;
        event.preventDefault();
        event.returnValue = '';
    });

    /* ---------- сканер ---------- */
    function scan(raw) {
        const type = barcodeType();
        const result = DeliveryLiveScan.lookupGeneralSupply(DeliveryLiveScan.parseBarcode(raw, type), raw, index);
        const line = addLine(result, raw);
        total += 1;
        hasResult = true;
        if (result.recognized) {
            setStatus('ok', result.generalSupply.name, 'LOT ' + (result.lot || '—') + ' · термін ' + result.expiryLabel + ' · разом ' + line.count + ' шт.');
        } else {
            setStatus('err', 'Не знайдено', raw + ' · разом ' + line.count + ' шт.');
        }
        DeliveryLiveScan.playFeedback(result.recognized ? 'ok' : 'err');
        enqueue({ raw, type, line, recognized: result.recognized });
        refresh();
    }

    function take() {
        // сканери інколи додають переведення рядка в саме значення — дістаємо окремі коди
        const codes = capture.value.replace(/\u001d/g, '').split(/[\r\n]+/).map((code) => code.trim()).filter(Boolean);
        capture.value = '';
        codes.forEach(scan);
    }

    capture.addEventListener('keydown', (event) => {
        if (event.key !== 'Enter' && event.keyCode !== 13) return;
        event.preventDefault();
        take();
    });
    capture.addEventListener('input', () => { if (/[\r\n]/.test(capture.value)) take(); });
    capture.addEventListener('focus', ready);
    capture.addEventListener('blur', () => {
        capture.value = '';
        status.classList.add('is-off');
        if (!hasResult) setStatus('off', 'Клікніть тут, щоб сканувати', 'Сторінка зараз не отримує коди зі сканера');
    });
    page.addEventListener('change', (event) => {
        if (event.target.name !== 'live_barcode_type') return;
        hasResult = false;
        capture.focus();
        ready();
    });
    document.addEventListener('click', (event) => {
        if (modalOpen() || event.target.closest('a, button, input, label, header, .modal')) return;
        if (!String(getSelection())) capture.focus();
    });
    document.addEventListener('hidden.bs.modal', () => capture.focus());

    DeliveryLiveScan.bindAudioUnlock(capture);
    refresh();
    capture.focus();
    if (document.activeElement !== capture) capture.dispatchEvent(new Event('blur'));
})();
