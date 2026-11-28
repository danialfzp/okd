const dashboard = document.querySelector("[data-dashboard]");
if (dashboard && window.Chart) {
    const stats = JSON.parse(dashboard.dataset.statistics);
    const colors = ["#6366f1", "#0891b2", "#059669", "#d97706", "#d946ef", "#64748b", "#dc2626"];
    const currency = new Intl.NumberFormat(undefined, {
        style: "currency", currency: stats.currency, minimumFractionDigits: stats.currency_digits,
        maximumFractionDigits: stats.currency_digits,
    });
    const scale = 10 ** stats.currency_digits;
    const statusLabel = (name) => name.charAt(0).toUpperCase() + name.slice(1).replaceAll("_", " ");
    const lines = (key) => stats.series.map((row) => row[key] / (key === "revenue" ? scale : 1));
    const charts = {
        appointments: ["line", stats.series.map((row) => row.date), lines("appointments")],
        revenue: ["line", stats.series.map((row) => row.date), lines("revenue")],
        customers: ["line", stats.series.map((row) => row.date), lines("customers")],
        services: ["bar", stats.services.map(([name]) => name), stats.services.map(([, count]) => count)],
        statuses: ["doughnut", Object.keys(stats.statuses).map(statusLabel), Object.values(stats.statuses)],
        employees: ["bar", stats.employees.map((row) => row.name), stats.employees.map((row) => row.appointments)],
        peaks: ["bar", stats.peaks.map((row) => String(row.hour).padStart(2, "0") + ":00"), stats.peaks.map((row) => row.count)],
    };
    const styles = getComputedStyle(document.documentElement);
    const text = styles.getPropertyValue("--muted").trim();
    const border = styles.getPropertyValue("--border").trim();
    document.querySelectorAll("[data-chart]").forEach((canvas) => {
        const key = canvas.dataset.chart;
        const [type, labels, data] = charts[key];
        if (!data.some((value) => value > 0)) {
            const message = document.createElement("p");
            message.className = "chart-empty muted";
            message.textContent = "No activity in this period.";
            canvas.replaceWith(message);
            return;
        }
        new Chart(canvas, {
            type,
            data: { labels, datasets: [{ data, borderColor: type === "doughnut" ? "transparent" : colors[0],
                backgroundColor: type === "doughnut" ? colors : "#6366f130", borderWidth: 2, tension: 0.25, fill: true }] },
            options: {
                color: text, responsive: true, maintainAspectRatio: false,
                animation: matchMedia("(prefers-reduced-motion: reduce)").matches ? false : { duration: 250 },
                scales: type === "doughnut" ? {} : {
                    x: { grid: { display: false }, ticks: { color: text, maxTicksLimit: 7 } },
                    y: { beginAtZero: true, grid: { color: border }, ticks: { color: text, precision: 0,
                        ...(key === "revenue" && { callback: (value) => currency.format(value) }) } },
                },
                plugins: { legend: { display: type === "doughnut", position: "bottom", labels: { color: text } },
                    tooltip: key === "revenue" ? { callbacks: { label: ({ raw }) => currency.format(raw) } } : {} },
            },
        });
    });
}
