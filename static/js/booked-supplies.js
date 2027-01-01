/* Заброньовані товари: підсумок, підтвердження масового зняття й статистика за поточною вибіркою. */
(function () {
    const stats = document.getElementById('booked-stats');
    if (!stats) return;
    const COLORS = { bad: '#c2453a', good: '#2f8f63', bar: '#2a6db0' };
    const charts = {};
    let refreshTimer;

    const isOpen = () => stats.classList.contains('show');
    const lots = () => Array.from(document.querySelectorAll('.booked-stock tr[data-booked]'));

    function updateTotal() {
        const total = document.getElementById('booked-total');
        if (!total) return;
        const rows = lots();
        const units = rows.reduce((sum, row) => sum + Number(row.dataset.booked), 0);
        const products = document.querySelectorAll('.booked-stock .main_tr').length;
        total.textContent = 'Товарів: ' + products + ' · позицій: ' + rows.length + ' · ' + units + ' шт.';
    }

    /* ---- статистика ---- */
    function draw(name, config, sizer) {
        const canvas = stats.querySelector('[data-chart="' + name + '"]');
        if (charts[name]) charts[name].destroy();
        if (sizer) canvas.parentElement.style.height = Math.max(200, sizer * 24 + 40) + 'px';
        charts[name] = new Chart(canvas, config);
    }

    function bars(name, data) {
        draw(name, {
            type: 'bar',
            data: { labels: data.labels, datasets: [{ label: 'Штук', data: data.units, backgroundColor: COLORS.bar, maxBarThickness: 18 }] },
            options: {
                indexAxis: 'y', responsive: true, maintainAspectRatio: false, animation: false,
                plugins: { legend: { display: false } },
                scales: { x: { beginAtZero: true, ticks: { precision: 0 } }, y: { ticks: { autoSkip: false, font: { size: 11 } } } },
            },
        }, data.labels.length);
    }

    function render(data) {
        stats.querySelectorAll('[data-stat]').forEach((el) => { el.textContent = data[el.dataset.stat]; });
        if (typeof Chart === 'undefined') return;
        draw('expiry', {
            type: 'doughnut',
            data: { labels: data.expiry.labels, datasets: [{ data: data.expiry.counts, backgroundColor: [COLORS.bad, COLORS.good], borderWidth: 0 }] },
            options: { responsive: true, maintainAspectRatio: false, cutout: '64%', animation: false, plugins: { legend: { position: 'bottom' } } },
        });
        bars('categories', data.categories);
        bars('top_products', data.top_products);
    }

    const readData = (root) => JSON.parse(root.getElementById('booked-stats-data').textContent);
    let stale = false;

    // Після зміни рядка дані на сторінці застарілі — беремо свіжі з тієї ж адреси.
    function showStats() {
        if (!stale) { render(readData(document)); return; }
        fetch(location.href, { credentials: 'same-origin' })
            .then((response) => { if (!response.ok) throw new Error(response.status); return response.text(); })
            .then((html) => {
                const fresh = new DOMParser().parseFromString(html, 'text/html').getElementById('booked-stats-data');
                document.getElementById('booked-stats-data').textContent = fresh.textContent;
                stale = false;
                render(readData(document));
            })
            .catch(() => {});
    }

    stats.addEventListener('shown.bs.collapse', (event) => { if (event.target === stats) showStats(); });

    document.body.addEventListener('booked-changed', () => {
        if (!document.querySelector('.booked-stock .main_tr')) { location.reload(); return; }
        updateTotal();
        stale = true;
        clearTimeout(refreshTimer);
        if (isOpen()) refreshTimer = setTimeout(showStats, 500);
    });

    document.body.addEventListener('htmx:afterSettle', (event) => {
        if (!event.detail.target || event.detail.target.id !== 'home-results') return;
        stale = false;
        updateTotal();
        if (isOpen()) showStats();
    });

    document.addEventListener('submit', (event) => {
        if (event.target.id !== 'booked-bulk' || !event.submitter || event.submitter.name !== 'delete_all_sups') return;
        const rows = lots();
        const units = rows.reduce((sum, row) => sum + Number(row.dataset.booked), 0);
        const text = 'Зняти з броні все, що зараз у таблиці: позицій — ' + rows.length + ', штук — ' + units
            + '?\nТовар стане вільним на складі. Те, що вже в замовленнях, залишиться.';
        if (!window.confirm(text)) event.preventDefault();
    });

    updateTotal();
})();
