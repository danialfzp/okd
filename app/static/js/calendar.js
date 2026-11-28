const calendarElement = document.querySelector("[data-calendar]");
if (calendarElement && window.FullCalendar) {
    const group = calendarElement.closest("[data-calendar-group]");
    const filters = group.querySelector("form.calendar-filters");
    const error = group.querySelector("[data-calendar-error]");
    const detail = group.querySelector("[data-calendar-detail]");
    const { workspace, timezone, manual, interval } = calendarElement.dataset;
    const mobile = matchMedia("(max-width: 700px)");
    const bookingInterval = Number(interval || 15);
    const calendar = new FullCalendar.Calendar(calendarElement, {
        plugins: [FullCalendar.Luxon3.default],
        timeZone: timezone,
        initialView: mobile.matches ? "listWeek" : "timeGridWeek",
        nowIndicator: true,
        navLinks: true,
        height: mobile.matches ? "auto" : 680,
        scrollTime: "08:00:00",
        slotDuration: { minutes: 30 % bookingInterval === 0 ? 30 : bookingInterval },
        snapDuration: { minutes: bookingInterval },
        slotLabelFormat: { hour: "2-digit", minute: "2-digit", hour12: false },
        buttonIcons: false,
        buttonText: { prev: "‹", next: "›", today: "Today", month: "Month", week: "Week", day: "Day", list: "Agenda" },
        buttonHints: { prev: "Previous date range", next: "Next date range" },
        headerToolbar: mobile.matches ? { start: "title", center: "", end: "prev,next today" }
                                      : { start: "prev,next today", center: "title", end: "dayGridMonth,timeGridWeek,timeGridDay,listWeek" },
        footerToolbar: mobile.matches ? { start: "dayGridMonth,timeGridWeek,timeGridDay,listWeek", center: "", end: "" } : false,
        eventTimeFormat: { hour: "2-digit", minute: "2-digit", hour12: false },
        events: async ({ start, end }, accept, reject) => {
            const params = new URLSearchParams(new FormData(filters));
            params.set("workspace", workspace);
            params.set("start", start.toISOString());
            params.set("end", end.toISOString());
            try {
                accept(await window.morrowRequest("/api/calendar/events?" + params));
            } catch (failure) {
                error.textContent = failure.message;
                error.hidden = false;
                reject(failure);
            }
        },
        eventContent: ({ event, timeText }) => {
            if (!event.extendedProps.status) return true;
            const content = document.createElement("div");
            content.className = "calendar-event-copy";
            const first = document.createElement("strong");
            first.textContent = [timeText, event.title].filter(Boolean).join(" ");
            const second = document.createElement("div");
            second.textContent = event.extendedProps.staff + " · " + event.extendedProps.duration + " min · " + event.extendedProps.status.replaceAll("_", " ");
            content.title = first.textContent + " · " + second.textContent;
            content.append(first, second);
            return { domNodes: [content] };
        },
        dateClick: ({ dateStr }) => {
            if (!manual) return;
            const params = new URLSearchParams({ day: dateStr.slice(0, 10) });
            if (dateStr.includes("T")) params.set("time", dateStr.slice(11, 16));
            location.assign(manual + "?" + params);
        },
        eventClick: ({ event, jsEvent }) => {
            if (!event.url) return;
            jsEvent.preventDefault();
            detail.querySelector("[data-event-title]").textContent = event.title;
            detail.querySelector("[data-event-time]").textContent = new Intl.DateTimeFormat(undefined, {
                dateStyle: "full", timeStyle: "short", timeZone: timezone,
            }).format(event.start);
            detail.querySelector("[data-event-status]").textContent = event.extendedProps.staff + " · " + event.extendedProps.duration + " min · " + event.extendedProps.status.replaceAll("_", " ");
            detail.querySelector("[data-event-link]").href = event.url;
            detail.showModal();
        },
        eventDrop: async ({ event, revert }) => {
            error.hidden = true;
            try {
                await window.morrowRequest("/api/appointments/" + event.id, {
                    method: "PATCH", body: JSON.stringify({ workspace, time: event.start.toISOString() }),
                });
                calendar.refetchEvents();
            } catch (failure) {
                revert();
                error.textContent = failure.message;
                error.hidden = false;
            }
        },
    });
    filters.addEventListener("change", () => { error.hidden = true; calendar.refetchEvents(); });
    calendar.render();
}
