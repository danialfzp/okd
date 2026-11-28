const root = document.querySelector("[data-booking]");
if (root) {
    const form = root.querySelector("[data-booking-form]");
    const service = form.elements.service;
    const employee = form.elements.employee;
    const day = form.elements.day;
    const options = root.querySelector("[data-slots]");
    const state = root.querySelector("[data-slot-status]");
    const error = root.querySelector("[data-booking-error]");
    const confirm = root.querySelector("[data-confirm]");
    const staffOptions = Array.from(employee.options);
    let slot = null;
    let pending;
    const prefill = new URLSearchParams(location.search).get("time");

    function summarize() {
        const selected = service.selectedOptions[0];
        root.querySelector("[data-summary-service]").textContent = selected?.dataset.name || "Select a service";
        root.querySelector("[data-summary-duration]").textContent = selected?.dataset.duration ? selected.dataset.duration + " min" : "—";
        root.querySelector("[data-summary-price]").textContent = selected?.dataset.price || "—";
        root.querySelector("[data-summary-staff]").textContent = slot?.employee_name || (employee.value ? employee.selectedOptions[0].text : "Any available");
        root.querySelector("[data-summary-time]").textContent = slot ? day.value + " · " + slot.label : "Select a time";
        for (const link of form.querySelectorAll("[data-book-auth]")) {
            const url = new URL(link.href);
            for (const [key, value] of Object.entries({ service: service.value, employee: employee.value, day: day.value })) {
                if (value) url.searchParams.set(key, value);
                else url.searchParams.delete(key);
            }
            link.href = url.href;
        }
        if (confirm) confirm.disabled = !slot;
    }

    function syncStaff(preferred) {
        const ids = JSON.parse(service.selectedOptions[0]?.dataset.staffList || "[]").map(String);
        employee.replaceChildren(...staffOptions.filter((option) => !option.value || ids.includes(option.value)));
        employee.value = ids.includes(preferred) ? preferred : "";
        employee.disabled = !service.value;
    }

    async function refresh() {
        pending?.abort();
        slot = null;
        options.replaceChildren();
        summarize();
        if (!service.value || !day.value || !day.validity.valid) {
            state.textContent = "Choose a service and date to see times.";
            return;
        }
        const controller = new AbortController();
        pending = controller;
        state.textContent = "Loading available times…";
        options.setAttribute("aria-busy", "true");
        const params = new URLSearchParams({ business: root.dataset.business, service: service.value, day: day.value });
        if (employee.value) params.set("employee", employee.value);
        if (root.dataset.workspace) params.set("workspace", "1");
        if (form.elements.customer?.value) params.set("customer", form.elements.customer.value);
        if (root.dataset.appointment) params.set("appointment", root.dataset.appointment);
        try {
            const available = await window.morrowRequest("/api/availability?" + params, { signal: controller.signal });
            if (controller.signal.aborted) return;
            state.textContent = available.length ? "Choose one of the listed times." : "No times available. Try another date or team member.";
            available.forEach((entry, index) => {
                const label = document.createElement("label");
                label.className = "slot";
                const radio = document.createElement("input");
                radio.type = "radio";
                radio.name = "slot";
                radio.value = String(index);
                const text = document.createElement("span");
                text.textContent = !employee.value && root.dataset.appointment ? entry.label + " · " + entry.employee_name : entry.label;
                radio.addEventListener("change", () => {
                    slot = entry;
                    error.hidden = true;
                    summarize();
                });
                if (!slot && prefill && entry.label.startsWith(prefill)) {
                    radio.checked = true;
                    slot = entry;
                }
                label.append(radio, text);
                options.append(label);
            });
            summarize();
        } catch (failure) {
            if (failure.name !== "AbortError") state.textContent = failure.message || "Could not load times. Try again.";
        } finally {
            if (pending === controller) options.removeAttribute("aria-busy");
        }
    }

    service.addEventListener("change", () => { syncStaff(employee.value); refresh(); });
    employee.addEventListener("change", refresh);
    day.addEventListener("change", refresh);
    form.elements.customer?.addEventListener("change", refresh);
    form.addEventListener("submit", async (event) => {
        event.preventDefault();
        if (!slot || !confirm || confirm.disabled) return;
        const chosen = slot;
        confirm.disabled = true;
        form.setAttribute("aria-busy", "true");
        error.hidden = true;
        const appointment = root.dataset.appointment;
        try {
            const payload = { time: chosen.time, employee: chosen.employee };
            if (appointment && root.dataset.workspace) payload.workspace = root.dataset.business;
            if (!appointment) Object.assign(payload, {
                business: root.dataset.business, service: service.value,
                customer: form.elements.customer?.value, request_key: root.dataset.key,
            });
            const data = await window.morrowRequest(appointment ? "/api/appointments/" + appointment : "/api/appointments", {
                method: appointment ? "PATCH" : "POST", body: JSON.stringify(payload),
            });
            location.assign(appointment ? root.dataset.return : data.url);
        } catch (failure) {
            if (failure.status === 409) await refresh();
            error.textContent = failure.message || "Could not save your appointment.";
            error.hidden = false;
            summarize();
        } finally {
            form.removeAttribute("aria-busy");
        }
    });
    syncStaff(root.dataset.staff);
    refresh();
}
