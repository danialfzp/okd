window.lucide?.createIcons();

const menu = document.querySelector("[data-menu]");
if (menu) {
    const desktop = matchMedia("(min-width: 1000px)");
    const isWorkspace = Boolean(document.querySelector(".workspace"));
    menu.addEventListener("click", () => {
        if (isWorkspace && desktop.matches) {
            const collapsed = document.body.classList.toggle("workspace-collapsed");
            menu.setAttribute("aria-expanded", String(!collapsed));
        } else {
            const open = document.body.classList.toggle("menu-open");
            menu.setAttribute("aria-expanded", String(open));
            if (open) document.getElementById(menu.getAttribute("aria-controls")).querySelector("a")?.focus();
        }
    });
    const syncMenu = () => {
        document.body.classList.remove("menu-open");
        menu.setAttribute("aria-expanded", String(isWorkspace && desktop.matches && !document.body.classList.contains("workspace-collapsed")));
    };
    desktop.addEventListener("change", syncMenu);
    document.addEventListener("keydown", (event) => {
        if (event.key === "Escape" && document.body.classList.contains("menu-open")) {
            syncMenu();
            menu.focus();
        }
    });
    syncMenu();
}

document.querySelectorAll("[data-copy]").forEach((button) => {
    button.addEventListener("click", async () => {
        let feedback = document.querySelector("[data-copy-feedback]");
        if (!feedback) {
            feedback = document.createElement("div");
            feedback.className = "toast";
            feedback.dataset.copyFeedback = "";
            feedback.setAttribute("role", "status");
            document.body.append(feedback);
        }
        try {
            await navigator.clipboard.writeText(button.dataset.copy);
            feedback.textContent = "Link copied.";
        } catch {
            const input = document.createElement("input");
            input.value = button.dataset.copy;
            input.readOnly = true;
            input.setAttribute("aria-label", "Link to copy");
            feedback.replaceChildren("Copy this link: ", input);
            input.focus();
            input.select();
        }
        feedback.hidden = false;
        clearTimeout(feedback.dismiss);
        feedback.dismiss = setTimeout(() => { feedback.hidden = true; }, 5500);
    });
});

document.querySelectorAll("[data-range-select]").forEach((select) => {
    const dates = select.form.querySelector("[data-range-dates]");
    const sync = () => {
        dates.hidden = select.value !== "custom";
        dates.querySelectorAll("input").forEach((input) => { input.required = !dates.hidden; });
    };
    select.addEventListener("change", sync);
    sync();
});

document.querySelectorAll("[data-auto-search]").forEach((form) => {
    const search = form.elements.q;
    let timer;
    search.addEventListener("input", () => {
        clearTimeout(timer);
        timer = setTimeout(() => form.requestSubmit(), 850);
    });
});

document.querySelectorAll("[data-dirty]").forEach((form) => {
    let dirty = false;
    const mark = () => { dirty = true; };
    const prompt = (event) => {
        if (dirty) {
            event.preventDefault();
            event.returnValue = true;
        }
    };
    form.addEventListener("input", mark);
    form.addEventListener("change", mark);
    form.addEventListener("submit", () => { dirty = false; });
    window.addEventListener("beforeunload", prompt);
});

document.querySelectorAll("[data-confirmation]").forEach((form) => {
    form.addEventListener("submit", (event) => {
        if (!window.confirm(form.dataset.confirmation)) event.preventDefault();
    });
});

document.querySelector("[data-back]")?.addEventListener("click", () => {
    if (history.length > 1) history.back();
    else location.assign("/");
});

document.querySelectorAll("[data-accent]").forEach((element) => {
    const hex = element.dataset.accent;
    if (!/^#[a-f\d]{6}$/i.test(hex)) return;
    const rgb = hex.slice(1).match(/../g).map((pair) => parseInt(pair, 16) / 255);
    const linear = rgb.map((value) => value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4);
    const luminance = 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2];
    element.style.setProperty("--button-bg", hex);
    element.style.setProperty("--button-text", luminance > 0.179 ? "#000" : "#fff");
});

window.morrowRequest = async (url, options = {}) => {
    const headers = new Headers(options.headers);
    headers.set("Accept", "application/json");
    if (options.body) {
        headers.set("Content-Type", "application/json");
        headers.set("X-CSRFToken", document.querySelector('meta[name="csrf-token"]').content);
    }
    const response = await fetch(url, { ...options, headers });
    const data = await response.json();
    if (!response.ok) {
        const error = new Error(data.error || "The request could not be completed.");
        error.status = response.status;
        throw error;
    }
    return data.data;
};
