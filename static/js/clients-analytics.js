/* Аналітика на сторінці «Клієнти»: завантажується, коли блок відкрито. */
(function () {
    var collapseEl = document.getElementById('clientsInfoAnalyticsBody');
    if (!collapseEl || typeof Chart === 'undefined') return;

    var loadingEl = document.getElementById('ciAnalyticsLoading');
    var contentEl = document.getElementById('ciAnalyticsContent');
    var errorEl = document.getElementById('ciAnalyticsError');
    var typeChart = null;
    var citiesChart = null;
    var citiesResizeObserver = null;
    var loadedQuery = null;
    var fetchInFlight = false;

    function setVisible(el, show) {
        if (!el) return;
        el.classList.toggle('d-none', !show);
    }

    function destroyCharts() {
        if (typeChart) { typeChart.destroy(); typeChart = null; }
        if (citiesChart) { citiesChart.destroy(); citiesChart = null; }
        if (citiesResizeObserver) { citiesResizeObserver.disconnect(); citiesResizeObserver = null; }
    }

    function setText(id, v) {
        var n = document.getElementById(id);
        if (n) n.textContent = v;
    }

    function renderAnalytics(D) {
        if (!D || D.total == null) return;
        destroyCharts();

        setText('ci-total', String(D.total));
        setText('ci-private', String(D.private_places));
        setText('ci-public', String(D.public_places));
        setText('ci-with-users', String(D.with_login_users));
        setText('ci-without-users', String(D.without_login_users));
        setText('ci-np', String(D.in_np));
        setText('ci-orders', String(D.related_orders));
        setText('ci-preorders', String(D.related_preorders));
        setText('ci-workers', String(D.related_workers));
        setText('ci-devices', String(D.related_devices));

        var tc = D.type_chart;
        if (tc && tc.counts && tc.counts.some(function (x) { return x > 0; })) {
            typeChart = new Chart(document.getElementById('ciChartType'), {
                type: 'doughnut',
                data: {
                    labels: tc.labels,
                    datasets: [{
                        data: tc.counts,
                        backgroundColor: tc.colors || ['#0d6efd', '#6c757d'],
                        borderWidth: 1,
                        borderColor: '#fff'
                    }]
                },
                options: {
                    responsive: true,
                    maintainAspectRatio: true,
                    plugins: { legend: { position: 'bottom' } },
                    cutout: '52%'
                }
            });
        }

        var cities = D.top_cities;
        if (cities && cities.labels && cities.labels.length) {
            var cs = document.getElementById('ciCitiesChartSizer');
            var scr = cs ? cs.closest('.oa-chart-scroll-y') : null;
            var n = cities.labels.length;
            if (cs && scr) { cs.style.minHeight = Math.max(200, n * 24 + 56) + 'px'; }
            citiesChart = new Chart(document.getElementById('ciChartCities'), {
                type: 'bar',
                data: {
                    labels: cities.labels,
                    datasets: [{ label: 'Організацій', data: cities.counts, backgroundColor: '#198754' }]
                },
                options: {
                    indexAxis: 'y',
                    responsive: true,
                    maintainAspectRatio: false,
                    plugins: { legend: { display: false } },
                    scales: {
                        x: { ticks: { precision: 0 } },
                        y: { ticks: { font: { size: n > 15 ? 9 : 10 }, maxRotation: 0 } }
                    }
                }
            });
            if (scr && typeof ResizeObserver !== 'undefined') {
                citiesResizeObserver = new ResizeObserver(function () {
                    try { citiesChart.resize(); } catch (e) {}
                });
                citiesResizeObserver.observe(scr);
            }
        }
    }

    function currentFilterQuery() {
        var params = new URLSearchParams(new FormData(document.getElementById('clients-filter-form')));
        return params.toString();
    }

    function loadAnalytics() {
        var filterQuery = currentFilterQuery();
        if (loadedQuery === filterQuery || fetchInFlight) return;

        var baseUrl = collapseEl.getAttribute('data-analytics-url');
        if (!baseUrl) return;

        fetchInFlight = true;
        setVisible(loadingEl, true);
        setVisible(errorEl, false);
        setVisible(contentEl, false);

        var url = filterQuery ? baseUrl + '?' + filterQuery : baseUrl;
        fetch(url, {
            credentials: 'same-origin',
            headers: { 'X-Requested-With': 'XMLHttpRequest' }
        })
            .then(function (response) {
                if (!response.ok) throw new Error('HTTP ' + response.status);
                return response.json();
            })
            .then(function (data) {
                loadedQuery = filterQuery;
                renderAnalytics(data);
                setVisible(contentEl, true);
            })
            .catch(function () {
                loadedQuery = null;
                setVisible(errorEl, true);
            })
            .finally(function () {
                fetchInFlight = false;
                setVisible(loadingEl, false);
                if (filterQuery !== currentFilterQuery()) loadAnalytics();
            });
    }

    collapseEl.addEventListener('shown.bs.collapse', loadAnalytics);
    // Відкрита аналітика йде за фільтрами списку.
    document.body.addEventListener('htmx:afterSettle', function (event) {
        var target = event.detail.target;
        if (target && target.id === 'clients-list' && collapseEl.classList.contains('show')) loadAnalytics();
    });
})();
