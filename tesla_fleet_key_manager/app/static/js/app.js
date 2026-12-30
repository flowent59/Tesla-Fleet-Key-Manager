/* =================================================================
 * Tesla Fleet Key Manager — dashboard interactions
 * ================================================================= */
(function () {
    "use strict";

    function readInitialState() {
        const el = document.getElementById("tfk-initial");
        try {
            return el ? JSON.parse(el.textContent) : {};
        } catch (e) {
            console.error("Invalid initial state", e);
            return {};
        }
    }

    const INITIAL = readInitialState();
    let translations = INITIAL.t || {};
    let currentLang = INITIAL.lang || "en";

    // -----------------------------------------------------------------
    // Utilities
    // -----------------------------------------------------------------
    function t(key, fallback) {
        return translations[key] || fallback || key;
    }

    // Replace {name} placeholders with values (always rendered with textContent).
    function fmt(template, params) {
        return template.replace(/\{(\w+)\}/g, (m, name) =>
            params && params[name] !== undefined ? String(params[name]) : m);
    }

    // Dates from the server are ISO 8601 (UTC); shown in the page language and
    // the browser's time zone. Unparseable values are shown as they are.
    function formatDate(iso) {
        if (!iso) return "—";
        const date = new Date(iso);
        if (Number.isNaN(date.getTime())) return iso;
        try {
            return new Intl.DateTimeFormat(currentLang, {
                dateStyle: "medium", timeStyle: "short",
            }).format(date);
        } catch (e) {
            return date.toISOString();
        }
    }

    // Accessible dialogs: focus moves into the dialog, Tab stays inside,
    // Escape closes it and the focus returns to the button that opened it.
    let openDialog = null;
    let dialogOpener = null;
    const FOCUSABLE = "button:not([disabled]), [href], input:not([disabled]), " +
        "select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex='-1'])";

    function focusableIn(el) {
        return Array.from(el.querySelectorAll(FOCUSABLE))
            .filter(node => !node.hidden && node.offsetParent !== null);
    }

    function openModal(id, focusEl) {
        const modal = document.getElementById(id);
        if (openDialog && openDialog !== modal) closeModal(openDialog.id, false);
        dialogOpener = document.activeElement;
        openDialog = modal;
        modal.hidden = false;
        modal.classList.add("show");
        const target = focusEl || focusableIn(modal)[0];
        if (target) target.focus();
    }

    function closeModal(id, restoreFocus = true) {
        const modal = document.getElementById(id);
        modal.classList.remove("show");
        modal.hidden = true;
        if (openDialog === modal) {
            openDialog = null;
            if (restoreFocus && dialogOpener && document.contains(dialogOpener) &&
                    !dialogOpener.hidden) {
                dialogOpener.focus();
            }
            dialogOpener = null;
        }
    }

    function onModalKeydown(e) {
        if (!openDialog) return;
        if (e.key === "Escape") {
            e.preventDefault();
            if (openDialog.id === "modal-import") closeImportModal();
            else closeModal(openDialog.id);
            return;
        }
        if (e.key !== "Tab") return;
        const items = focusableIn(openDialog);
        if (!items.length) {
            e.preventDefault();
            return;
        }
        const first = items[0];
        const last = items[items.length - 1];
        if (e.shiftKey && (document.activeElement === first || !openDialog.contains(document.activeElement))) {
            e.preventDefault();
            last.focus();
        } else if (!e.shiftKey && (document.activeElement === last || !openDialog.contains(document.activeElement))) {
            e.preventDefault();
            first.focus();
        }
    }

    // Messages under the actions (test, Tesla check): remembered as a
    // translation key + parameters so that a language switch redraws them.
    const results = {};

    function renderResult(id) {
        const el = document.getElementById(id);
        const r = results[id];
        if (!r) {
            el.className = "tfk-test-result";
            el.textContent = "";
            return;
        }
        el.className = "tfk-test-result show tfk-test-result--" + r.kind;
        el.textContent = fmt(t(r.key, t(r.fallback)), r.params);
    }

    function showResult(id, kind, key, params, fallback) {
        results[id] = kind ? { kind, key, params: params || {}, fallback } : null;
        renderResult(id);
    }

    function toast(message) {
        const el = document.getElementById("toast");
        el.textContent = message;
        el.classList.add("show");
        clearTimeout(toast._tid);
        toast._tid = setTimeout(() => el.classList.remove("show"), 2200);
    }

    async function copyToClipboard(text) {
        try {
            await navigator.clipboard.writeText(text);
            toast(t("btn_copied", "Copied!"));
        } catch (e) {
            // Fallback
            const ta = document.createElement("textarea");
            ta.value = text; document.body.appendChild(ta);
            ta.select(); document.execCommand("copy"); ta.remove();
            toast(t("btn_copied", "Copied!"));
        }
    }

    function apiBase() {
        // Detect HA ingress base path by reading current pathname
        let base = window.location.pathname;
        if (!base.endsWith("/")) base += "/";
        return base;
    }

    async function api(path, options = {}) {
        const url = apiBase() + path.replace(/^\//, "");
        const resp = await fetch(url, {
            headers: { "Content-Type": "application/json" },
            ...options,
        });
        // 400 (bad input) and 409 (key state conflict) carry a JSON explanation.
        if (!resp.ok && resp.status !== 400 && resp.status !== 409) {
            throw new Error("API " + resp.status);
        }
        return resp.json();
    }

    // Run an action from a button: disabled and aria-busy while it runs, and a
    // visible error instead of a silent failure (network down, 5xx...).
    async function busy(btn, action) {
        if (btn.disabled) return undefined;
        btn.disabled = true;
        btn.setAttribute("aria-busy", "true");
        try {
            return await action();
        } catch (e) {
            console.error(e);
            toast(t("error_generic", "Something went wrong, please retry."));
            return undefined;
        } finally {
            btn.disabled = false;
            btn.removeAttribute("aria-busy");
        }
    }

    // -----------------------------------------------------------------
    // i18n
    // -----------------------------------------------------------------
    async function switchLanguage(lang) {
        try {
            const resp = await fetch(apiBase() + "api/translations/" + lang);
            const data = await resp.json();
            translations = data;
            currentLang = lang;
            applyTranslations();
            document.documentElement.setAttribute("lang", lang);
            document.querySelectorAll("#lang-switch button").forEach(b => {
                b.classList.toggle("active", b.dataset.lang === lang);
                b.setAttribute("aria-pressed", String(b.dataset.lang === lang));
            });
            rerenderTexts();
            // Remember the choice for the next visits (preferences.json).
            api("api/preferences", { method: "PUT", body: JSON.stringify({ language: lang }) })
                .catch(e => console.error("Could not save the language", e));
        } catch (e) {
            console.error("Failed to load language", lang, e);
        }
    }

    function applyTranslations() {
        document.querySelectorAll("[data-i18n]").forEach(el => {
            const key = el.dataset.i18n;
            if (translations[key]) el.textContent = translations[key];
        });
        [["i18nAlt", "alt"], ["i18nAriaLabel", "aria-label"],
         ["i18nPlaceholder", "placeholder"], ["i18nHref", "href"]].forEach(([prop, attr]) => {
            const selector = "[data-" + prop.replace(/[A-Z]/g, c => "-" + c.toLowerCase()) + "]";
            document.querySelectorAll(selector).forEach(el => {
                const key = el.dataset[prop];
                if (translations[key]) el.setAttribute(attr, translations[key]);
            });
        });
    }

    // Texts built by the script (states, results, lists, dates) are redrawn
    // from what is remembered: nothing stays in the previous language.
    function rerenderTexts() {
        renderKeyState(currentKey);
        renderDomainState();
        renderDnsState();
        renderSteps();
        Object.keys(results).forEach(renderResult);
        refreshTeslaStatus();
        if (lastDiagData && !document.getElementById("diag").hidden) {
            const stale = !document.getElementById("diag-stale").hidden;
            renderDiagnostic(lastDiagData);
            document.getElementById("diag-stale").hidden = !stale;
        }
        if (lastBackups) renderBackups(lastBackups);
        if (lastMonitoring) renderMonitoring(lastMonitoring);
        renderProxyGuide();
    }

    // -----------------------------------------------------------------
    // Key management
    // -----------------------------------------------------------------
    let currentKey = INITIAL.key || {};
    let lastTeslaCheck = null;  // result bound to the checked key, domain and region
    let teslaCheckRevision = 0;
    let problemShown = false;

    function sourceName(source) {
        if (source === "home_assistant") return t("key_source_home_assistant");
        if (source === "standalone") return t("key_source_standalone");
        return t("key_source_none");
    }

    function advancedJourney() {
        return currentKey.source === "standalone" &&
            (currentKey.exists || currentKey.source_mode === "standalone");
    }

    function renderSourceDecision() {
        const panel = document.getElementById("key-source-decision");
        const selected = document.getElementById("key-source-mode").value;
        const visible = Boolean(currentKey.has_source_conflict ||
            selected !== (currentKey.source_mode || "auto"));
        panel.hidden = !visible;
        panel.classList.toggle("show", visible);
        if (panel.hidden) return;
        document.getElementById("key-source-decision-title").textContent =
            t(currentKey.has_source_conflict
                ? "key_source_decision_title" : "key_source_review_title");
        const fingerprint = (value) => value || t("key_source_unknown");
        const detail = (state, value) =>
            (state || "missing") + " · " + fingerprint(value);
        document.getElementById("source-active").textContent = sourceName(currentKey.source);
        document.getElementById("source-ha").textContent =
            detail(currentKey.ha_state, currentKey.ha_fingerprint);
        document.getElementById("source-standalone").textContent =
            detail(currentKey.standalone_state, currentKey.standalone_fingerprint);
        document.getElementById("source-published").textContent =
            currentKey.exists ? fingerprint(currentKey.fingerprint) : t("key_source_none");
        const domain = document.getElementById("domain-input").value.trim();
        document.getElementById("source-tesla").textContent =
            lastTeslaCheck && normaliseDomain(lastTeslaCheck.domain) === normaliseDomain(domain)
                && lastTeslaCheck.keyFingerprint === currentKey.fingerprint
                ? lastTeslaCheck.fingerprint : t("key_source_unknown");
        document.getElementById("source-proposed").textContent =
            selected === "auto" ? t("key_source_auto") : sourceName(selected);
        const proposedFingerprint = selected === "home_assistant"
            ? currentKey.ha_fingerprint : selected === "standalone"
                ? currentKey.standalone_fingerprint
                : currentKey.ha_state === "ok" ? currentKey.ha_fingerprint
                    : currentKey.ha_state === "missing" && !currentKey.ha_fingerprint
                        ? currentKey.standalone_fingerprint : null;
        document.getElementById("source-proposed-fingerprint").textContent =
            proposedFingerprint || t("key_source_unknown");
        document.getElementById("source-impact").textContent =
            selected === "auto" && currentKey.has_source_conflict
            ? t("key_source_impact_auto")
            : selected === "auto" && !proposedFingerprint
                ? t("key_source_impact_auto_safe")
            : selected === "standalone" && currentKey.standalone_state === "missing"
                ? t("key_source_impact_new_standalone")
            : selected === "home_assistant" && currentKey.ha_state === "missing"
                ? t("key_source_impact_missing_ha")
            : !proposedFingerprint ? t("key_source_impact_invalid")
            : currentKey.fingerprint === proposedFingerprint && currentKey.exists
                ? t("key_source_impact_same") : t("key_source_impact_changed");
    }

    function renderKeyState(info) {
        const oldIdentity = (currentKey.exists ? "ok:" : "off:") + (currentKey.fingerprint || "");
        currentKey = info || {};
        const newIdentity = (currentKey.exists ? "ok:" : "off:") + (currentKey.fingerprint || "");
        if (oldIdentity !== newIdentity) {
            lastDiag = null;
            lastDiagData = null;
            lastTeslaCheck = null;
            teslaCheckRevision++;
            pairingShown = null;
            document.getElementById("diag").hidden = true;
            showResult("test-result", null);
            showResult("tesla-result", null);
        }
        markDiagnosticStale();  // also refreshes the guided steps
        const state = (info && info.state) || (info && info.exists ? "ok" : "missing");
        const hasKey = state === "ok";
        const standalone = info && info.source === "standalone" &&
            info.source_mode === "standalone";
        const show = (id, visible) => {
            document.getElementById(id).hidden = !visible;
        };
        document.getElementById("key-section").dataset.keyState = state;
        show("key-meta", hasKey);
        show("pem-box", hasKey);
        show("key-empty", standalone && state === "missing");
        show("btn-generate", standalone && state === "missing");
        show("btn-repair", standalone && Boolean(info.repairable));
        show("btn-regenerate", standalone && state !== "missing");
        show("btn-copy-pem", hasKey);
        show("btn-download", hasKey);
        show("btn-import", standalone);
        show("btn-backup-now", standalone);
        show("backups-section", standalone);
        show("ha-change-warning", Boolean(info && info.ha_changed));
        document.getElementById("key-source-mode").value = info.source_mode || "auto";

        const sourceKey = info.source === "source_conflict" ? "key_source_status_conflict"
            : info.source === "standalone" && info.source_mode === "auto" &&
                info.ha_state === "missing" && !info.exists
                ? "key_source_status_ha_missing"
            : info.source === "home_assistant" ?
                (info.ha_state === "missing" ? "key_source_status_ha_missing"
                                             : "key_source_status_ha")
            : "key_source_status_standalone";
        document.getElementById("key-source-status").textContent = t(sourceKey);
        renderSourceDecision();
        refreshTeslaStatus();
        if (lastBackups) renderBackups(lastBackups);

        const problem = document.getElementById("key-problem");
        const hasProblem = state !== "ok" && state !== "missing";
        const problemKey = info.source === "home_assistant" && state === "invalid_private"
            ? "key_state_ha_invalid" : "key_state_" + state;
        problem.textContent = hasProblem ? t(problemKey) : "";
        problem.classList.toggle("show", hasProblem);

        // A problem is explained, and solved, in the advanced key settings.
        if (hasProblem && !problemShown) document.getElementById("key-section").open = true;
        problemShown = hasProblem;

        document.getElementById("dot-key").className =
            "tfk-dot tfk-dot--" + (hasKey ? "ok" : hasProblem ? "err" : "warn");
        document.getElementById("status-key").textContent = t(
            hasKey ? (info.source === "home_assistant" ? "status_key_ha" : "status_key_standalone")
                : state === "missing" ? "status_key_missing"
                : state === "source_conflict" ? "status_key_conflict" : "status_key_problem");
        document.getElementById("status-fingerprint").textContent =
            hasKey ? info.fingerprint || "" : "";
        if (hasKey) {
            document.getElementById("key-fingerprint").textContent = info.fingerprint || "—";
            const created = document.getElementById("key-created");
            created.textContent = formatDate(info.created_at);
            created.title = info.created_at || "";
            show("key-created", Boolean(info.created_at));
            show("key-created-label", Boolean(info.created_at));
            document.getElementById("pem-content").textContent = info.public_pem || "";
        }
    }

    // Key endpoints answer the key info, or {ok: false, reason, key} (409).
    function handleKeyResponse(data, successMessage) {
        const info = data && data.ok === false ? data.key : data;
        renderKeyState(info);
        toast(data && data.ok === false ? t("key_state_" + data.reason) : successMessage);
    }

    async function chooseKeySource() {
        const select = document.getElementById("key-source-mode");
        renderSourceDecision();
        if (select.value !== (currentKey.source_mode || "auto") &&
                !window.confirm([
                    select.value === "standalone" && currentKey.source_mode !== "standalone"
                        ? t("advanced_mode_confirm") : "",
                    currentKey.has_source_conflict ? t("key_source_confirm_conflict") : "",
                    t("key_source_change_confirmation"),
                    t("key_source_before") + " " +
                        sourceName(currentKey.source) + " · " +
                        (currentKey.fingerprint || t("key_source_none")),
                    t("key_source_after") + " " +
                        document.getElementById("source-proposed").textContent + " · " +
                        document.getElementById("source-proposed-fingerprint").textContent,
                    document.getElementById("source-impact").textContent,
                ].filter(Boolean).join("\n"))) {
            select.value = currentKey.source_mode || "auto";
            renderSourceDecision();
            return;
        }
        try {
            const data = await api("api/key/source", {
                method: "PUT", body: JSON.stringify({
                    mode: select.value,
                    expected_ha_fingerprint: currentKey.ha_fingerprint || null,
                    expected_standalone_fingerprint: currentKey.standalone_fingerprint || null,
                    expected_standalone_state: currentKey.standalone_state || "missing",
                }),
            });
            if (data.ok === false) {
                if (data.key) renderKeyState(data.key);
                toast(t("key_source_changed_during_choice"));
                return;
            }
            renderKeyState(data);
        } catch (e) {
            console.error("Could not change key source", e);
            select.value = currentKey.source_mode || "auto";
            renderSourceDecision();
            toast(t("error_generic"));
        }
    }

    async function acknowledgeHaChange() {
        try {
            renderKeyState(await api("api/key/acknowledge-ha-change", { method: "POST" }));
        } catch (e) {
            console.error("Could not acknowledge HA key change", e);
            toast(t("error_generic"));
        }
    }

    async function generateKey() {
        await busy(document.getElementById("btn-generate"), async () => {
            handleKeyResponse(await api("api/key/generate", { method: "POST" }),
                t("status_key_ok", "Key generated"));
        });
    }

    // Phrase the user must type before a rotation (second confirmation).
    function expectedRegenPhrase() {
        return currentKey.fingerprint ? currentKey.fingerprint.slice(0, 6) : "RESET";
    }

    function openRegenModal() {
        document.getElementById("regen-confirm-expected").textContent = expectedRegenPhrase();
        const input = document.getElementById("regen-confirm-input");
        input.value = "";
        document.getElementById("btn-regen-confirm").disabled = true;
        openModal("modal-regen", input);
    }

    async function regenerateKey() {
        // confirm_token = fingerprint of the key being replaced: the server
        // refuses the rotation if the key changed since this page loaded.
        const data = await api("api/key/regenerate", {
            method: "POST",
            body: JSON.stringify({ confirm: currentKey.confirm_token || "" }),
        });
        handleKeyResponse(data, t("key_rotated", "New key generated, previous key backed up."));
        loadBackups();
    }

    // -----------------------------------------------------------------
    // Tesla registration check (optional, tesla_registration.py)
    // -----------------------------------------------------------------
    function updateTeslaButton() {
        document.getElementById("btn-tesla-check").disabled =
            !document.getElementById("tesla-region").value ||
            !document.getElementById("tesla-token").value.trim();
    }

    function setTeslaStatus(state, key) {
        document.getElementById("dot-tesla").className =
            "tfk-dot" + (state ? " tfk-dot--" + state : "");
        document.getElementById("status-tesla").textContent = t(key);
    }

    function currentTeslaRegistration() {
        if (!lastTeslaCheck ||
                lastTeslaCheck.keyFingerprint !== currentKey.fingerprint ||
                normaliseDomain(lastTeslaCheck.domain) !==
                    normaliseDomain(document.getElementById("domain-input").value) ||
                lastTeslaCheck.region !== document.getElementById("tesla-region").value) {
            return "unknown";
        }
        return lastTeslaCheck.status;
    }

    // Only known after the optional check: nothing is shown before it.
    function refreshTeslaStatus() {
        const registration = currentTeslaRegistration();
        const known = registration === "confirmed" || registration === "mismatch";
        document.getElementById("tile-tesla").hidden = !known;
        if (known) setTeslaStatus(registration === "confirmed" ? "ok" : "err",
            "status_tesla_" + registration);
    }

    function invalidateTeslaCheck() {
        teslaCheckRevision++;
        lastTeslaCheck = null;
        showResult("tesla-result", null);
        refreshTeslaStatus();
        renderSourceDecision();
        renderSteps();
    }

    async function checkTeslaRegistration() {
        const checkedFingerprint = currentKey.fingerprint;
        const checkedDomain = document.getElementById("domain-input").value.trim();
        const checkedRegion = document.getElementById("tesla-region").value;
        const revision = teslaCheckRevision;
        const tokenInput = document.getElementById("tesla-token");
        const token = tokenInput.value.trim();
        // The token leaves the page with this request only.
        tokenInput.value = "";
        updateTeslaButton();
        showResult("tesla-result", null);
        let data;
        try {
            const resp = await fetch(apiBase() + "api/tesla/registration", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    domain: checkedDomain,
                    region: checkedRegion,
                    token,
                }),
            });
            data = await resp.json();
        } catch (e) {
            data = { ok: false, code: "unreachable" };
        }
        if (revision !== teslaCheckRevision || checkedFingerprint !== currentKey.fingerprint ||
                normaliseDomain(checkedDomain) !==
                    normaliseDomain(document.getElementById("domain-input").value) ||
                checkedRegion !== document.getElementById("tesla-region").value) return;
        if (["confirmed", "mismatch"].includes(data.status)) {
            lastTeslaCheck = { domain: checkedDomain, keyFingerprint: checkedFingerprint,
                region: checkedRegion, status: data.status,
                fingerprint: data.registered_fingerprint || null };
        } else lastTeslaCheck = null;
        renderSourceDecision();
        const code = data.code || data.reason || "unknown";
        const params = {
            registered: data.registered_fingerprint || "?",
            local: data.local_fingerprint || "?",
            status: data.http_status || "?",
        };
        let kind = "err";
        if (data.status === "confirmed") {
            kind = "ok";
        } else if (data.status === "not_registered") {
            kind = "warn";
        } else {
            kind = "warn";
        }
        refreshTeslaStatus();
        renderSteps();
        showResult("tesla-result", kind, "tesla_reg_" + code, params, "tesla_reg_unknown");
    }

    // -----------------------------------------------------------------
    // Import an existing key pair
    // -----------------------------------------------------------------
    const IMPORT_MAX_BYTES = 8192;  // same limit as the server (keys.MAX_IMPORT_BYTES)

    function importNeedsConfirmation() {
        return (currentKey.state || "missing") !== "missing";
    }

    function updateImportButton() {
        const hasFile = document.getElementById("import-private").files.length > 0;
        const typed = document.getElementById("import-confirm-input").value.trim().toUpperCase();
        const confirmed = !importNeedsConfirmation() ||
            typed === expectedRegenPhrase().toUpperCase();
        document.getElementById("btn-import-confirm").disabled = !(hasFile && confirmed);
    }

    function resetImportForm() {
        // Drop the selected files: the private key must not linger in the page.
        document.getElementById("import-private").value = "";
        document.getElementById("import-public").value = "";
        document.getElementById("import-confirm-input").value = "";
        document.getElementById("btn-import-confirm").disabled = true;
    }

    function openImportModal() {
        resetImportForm();
        document.getElementById("import-replace").hidden = !importNeedsConfirmation();
        document.getElementById("import-confirm-expected").textContent = expectedRegenPhrase();
        openModal("modal-import");
    }

    function closeImportModal() {
        resetImportForm();
        closeModal("modal-import");
    }

    async function readPemFile(input) {
        const file = input.files[0];
        if (!file) return null;
        if (file.size > IMPORT_MAX_BYTES) throw new Error("too_large");
        return file.text();
    }

    async function importKey() {
        const btn = document.getElementById("btn-import-confirm");
        if (btn.disabled) return;
        btn.disabled = true;
        let data;
        try {
            const body = {
                private_pem: await readPemFile(document.getElementById("import-private")),
                public_pem: await readPemFile(document.getElementById("import-public")),
                confirm: importNeedsConfirmation() ? (currentKey.confirm_token || "") : null,
            };
            data = await api("api/key/import", { method: "POST", body: JSON.stringify(body) });
        } catch (e) {
            data = { ok: false, reason: "import_invalid",
                     problem: e.message === "too_large" ? "too_large" : "unreadable" };
        }
        if (data && data.ok === false && data.reason === "import_invalid") {
            // Invalid file: keep the dialog open so another file can be chosen.
            toast(t("import_err_" + data.problem, t("import_err_unreadable")));
            resetImportForm();
            return;
        }
        closeImportModal();
        if (data && data.ok === false) {
            handleKeyResponse(data);
            return;
        }
        let message = t("import_same", "This key is already in use");
        if (data.changed) {
            message = data.backup ? t("import_done", "Key imported")
                                  : t("import_done_new", "Key imported");
        }
        handleKeyResponse(data, message);
        loadBackups();
    }

    // -----------------------------------------------------------------
    // Backups
    // -----------------------------------------------------------------
    function backupLabel(b) {
        const reason = t("backup_reason_" + b.reason, b.reason);
        const fp = b.fingerprint || t("backup_unhealthy", "damaged key");
        return formatDate(b.backed_up_at) + " — " + fp + " — " + reason;
    }

    let lastBackups = null;

    function renderBackups(backups) {
        lastBackups = backups;
        const list = document.getElementById("backup-list");
        list.replaceChildren();
        document.getElementById("backup-empty").hidden = backups.length > 0;
        backups.forEach(b => {
            const li = document.createElement("li");
            const text = document.createElement("span");
            text.textContent = backupLabel(b);
            li.appendChild(text);
            const active = b.fingerprint && b.fingerprint === currentKey.fingerprint &&
                currentKey.state === "ok";
            if (b.valid && !active && currentKey.source === "standalone") {
                const btn = document.createElement("button");
                btn.className = "tfk-btn tfk-btn--ghost";
                btn.textContent = t("btn_restore", "Restore");
                btn.addEventListener("click", () => restoreBackup(b));
                li.appendChild(btn);
            } else if (active) {
                const tag = document.createElement("em");
                tag.textContent = t("backup_active", "active key");
                li.appendChild(tag);
            }
            list.appendChild(li);
        });
    }

    async function loadBackups() {
        try {
            const data = await api("api/key/backups");
            renderBackups(data.backups || []);
        } catch (e) {
            console.error("Failed to load backups", e);
        }
    }

    async function backupNow() {
        await busy(document.getElementById("btn-backup-now"), async () => {
            const data = await api("api/key/backups", { method: "POST" });
            toast(data.ok ? t("backup_created", "Backup created") : t("status_key_missing"));
            loadBackups();
        });
    }

    async function restoreBackup(b) {
        const message = t("confirm_restore", "Restore key {fp}?").replace("{fp}", b.fingerprint);
        if (!window.confirm(message)) return;
        try {
            const data = await api("api/key/backups/" + encodeURIComponent(b.id) + "/restore", {
                method: "POST",
                body: JSON.stringify({ confirm: b.fingerprint }),
            });
            handleKeyResponse(data, t("key_restored", "Key restored"));
            loadBackups();
        } catch (e) {
            console.error(e);
            toast(t("error_generic", "Something went wrong, please retry."));
        }
    }

    async function repairKey() {
        await busy(document.getElementById("btn-repair"), async () => {
            handleKeyResponse(await api("api/key/repair", { method: "POST" }),
                t("key_repaired", "Public key rebuilt"));
        });
    }

    // -----------------------------------------------------------------
    // URL & test
    // -----------------------------------------------------------------
    function updatePublicUrlDisplay() {
        const domain = document.getElementById("domain-input").value.trim();
        const path = INITIAL.well_known_path;
        const urlEl = document.getElementById("public-url");
        if (domain) {
            let d = domain.replace(/\/+$/, "");
            if (!/^https?:\/\//i.test(d)) d = "https://" + d;
            urlEl.textContent = d + path;
        } else {
            urlEl.textContent = path;
        }
        const origin = "https://" + (normaliseDomain(domain) || PROXY_DOMAIN) + "/";
        document.getElementById("developer-origin").textContent = origin;
        const link = document.getElementById("status-url");
        link.hidden = !effectiveDomain;
        link.textContent = effectiveDomain;
        link.href = effectiveDomain ? "https://" + normaliseDomain(effectiveDomain) + path : "#";
    }

    // Publication diagnostic (POST api/diagnostic, see diagnostic.py).
    const DIAG_ICONS = { ok: "✓", warn: "!", fail: "✗", skipped: "–" };
    // Result on screen: {domain, fingerprint, public_ok, steps: {id: status}}
    let lastDiag = null;
    let lastDiagData = null;  // full answer, to redraw it in another language

    function renderDiagnostic(data) {
        const list = document.getElementById("diag-steps");
        list.replaceChildren();
        data.steps.forEach(step => {
            const li = document.createElement("li");
            li.className = "is-" + step.status;
            const icon = document.createElement("span");
            icon.className = "tfk-diag__icon tfk-diag__icon--" + step.status;
            icon.textContent = DIAG_ICONS[step.status] || "?";
            icon.setAttribute("aria-hidden", "true");
            // The icon alone is not read: the status is said in words.
            const status = document.createElement("span");
            status.className = "tfk-sr-only";
            status.textContent = t("diag_status_" + step.status, step.status) + " ";
            const title = document.createElement("span");
            title.className = "tfk-diag__title";
            title.textContent = t("diag_step_" + step.id, step.id);
            li.append(icon, status, title);
            if (step.status !== "skipped") {
                // Server values (host, issuer, location…) only ever go through textContent.
                const detail = document.createElement("span");
                detail.className = "tfk-diag__detail";
                let text = fmt(t("diag_" + step.code, step.code), step.params);
                if (step.params && step.params.via === "cloudflare") {
                    text += " " + t("diag_via_cloudflare");
                }
                detail.textContent = text;
                li.append(detail);
            }
            list.append(li);
        });
        lastDiagData = data;
        document.getElementById("diag-stale").hidden = true;
        document.getElementById("diag").hidden = false;
    }

    // A result only describes the key and domain it was run with.
    function markDiagnosticStale() {
        if (lastDiag && !diagnosticIsCurrent()) {
            document.getElementById("diag-stale").hidden = false;
            showResult("test-result", null);
        }
        renderSteps();
    }

    // asked: the user ran this test, so its verdict is said in words too.
    function applyDiagnostic(domain, data, asked) {
        lastDiag = {
            domain, fingerprint: data.fingerprint || null, public_ok: data.public_ok,
            inconclusive: data.inconclusive === true,
            steps: Object.fromEntries(data.steps.map(step => [step.id, step.status])),
        };
        renderDiagnostic(data);
        if (!data.ok && !data.inconclusive) document.getElementById("diag").open = true;
        showResult("test-result", !asked ? null : data.ok ? "ok" : data.inconclusive ? "warn" : "err",
            "diag_verdict_" + data.verdict);
        renderSteps();
    }

    async function testUrl() {
        const domain = document.getElementById("domain-input").value.trim();
        const btn = document.getElementById("btn-test");

        if (!domain) {
            showResult("test-result", "warn", "test_fail_no_domain");
            return;
        }

        btn.disabled = true;
        btn.textContent = t("btn_testing", "Testing…");
        showResult("test-result", null);

        try {
            const resp = await fetch(apiBase() + "api/diagnostic", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ domain }),
            });
            const data = await resp.json();
            if (!Array.isArray(data.steps)) {
                showResult("test-result", "warn", data.reason === "busy" ? "diag_busy"
                    : data.reason === "no_domain" ? "test_fail_no_domain"
                    : "test_fail_unreachable");
                return;
            }
            applyDiagnostic(domain, data, true);
            // The key or the domain may have changed during the check: say so.
            markDiagnosticStale();
            loadMonitoring();
        } catch (e) {
            showResult("test-result", "err", "test_fail_unreachable");
        } finally {
            btn.disabled = false;
            // Label of the current language (it may have changed meanwhile).
            btn.textContent = t(btn.dataset.i18n, btn.textContent);
        }
    }

    // -----------------------------------------------------------------
    // Monitoring (GET api/monitoring, see monitoring.py)
    // -----------------------------------------------------------------
    let lastMonitoring = null;

    // Text of a diagnostic step, e.g. the cause of an outage.
    function stepText(id, code, params) {
        return t("diag_step_" + id, id) + " — " + fmt(t("diag_" + code, code), params);
    }

    // Certificate expiry dates have no time: no time zone shift.
    function formatDay(iso) {
        const date = new Date(iso + "T00:00:00Z");
        if (Number.isNaN(date.getTime())) return iso;
        return new Intl.DateTimeFormat(currentLang, { dateStyle: "medium", timeZone: "UTC" })
            .format(date);
    }

    function eventText(event) {
        const p = event.params;
        const shown = { ...p };
        if (p.since) shown.since = formatDate(p.since);
        if (p.expires) shown.expires = formatDay(p.expires);
        if (event.type === "outage") shown.cause = stepText(p.step, p.code, p);
        return fmt(t("mon_event_" + event.type, event.type), shown);
    }

    function monitoringStatus(data) {
        if (data.reason) return ["", t("mon_status_" + data.reason)];
        const since = { since: formatDate(data.since) };
        if (data.status === "down") return ["err", fmt(t("mon_status_down"), since)];
        if (data.failures) return ["warn", t("mon_status_suspect")];
        if (data.status === "ok") return ["ok", fmt(t("mon_status_ok"), since)];
        if (data.inconclusive) return ["warn", t("mon_status_inconclusive")];
        return ["", t(data.enabled ? "mon_status_unknown" : "mon_status_unknown_off")];
    }

    function renderMonitoring(data) {
        lastMonitoring = data;
        const [dot, text] = monitoringStatus(data);
        document.getElementById("dot-mon").className = "tfk-dot" + (dot ? " tfk-dot--" + dot : "");
        const status = document.getElementById("mon-status");
        // Live region: only touched when the text changes.
        if (status.textContent !== text) status.textContent = text;

        const problem = document.getElementById("mon-problem");
        problem.hidden = !data.problem || Boolean(data.reason);
        problem.textContent = data.problem
            ? stepText(data.problem.id, data.problem.code, data.problem.params) : "";

        document.getElementById("mon-last").textContent = formatDate(data.last_check_at);
        document.getElementById("mon-next").textContent = !data.enabled ? t("mon_off")
            : !data.next_check_at ? ""
            : new Date(data.next_check_at) <= new Date() ? t("mon_next_soon")
            : fmt(t("mon_next"), { date: formatDate(data.next_check_at) });
        const cert = data.certificate;
        document.getElementById("mon-cert").textContent = !cert ? "—"
            : fmt(t(cert.days_left < 0 ? "mon_cert_expired"
                : cert.warning ? "mon_cert_warning" : "mon_cert_ok"),
            { date: formatDay(cert.expires), days: cert.days_left });
        document.getElementById("dot-cert").className = "tfk-dot" + (!cert ? ""
            : cert.days_left < 0 ? " tfk-dot--err" : cert.warning ? " tfk-dot--warn" : " tfk-dot--ok");
        document.getElementById("tile-mqtt").hidden = data.mqtt === "off";
        document.getElementById("dot-mqtt").className = "tfk-dot tfk-dot--" +
            (data.mqtt === "connected" ? "ok" : "warn");
        document.getElementById("mon-mqtt").textContent = t("mon_mqtt_" + data.mqtt, data.mqtt);

        document.getElementById("mon-count").textContent = String(data.events.length);
        document.getElementById("mon-empty").hidden = data.events.length > 0;
        const list = document.getElementById("mon-events");
        list.replaceChildren(...data.events.map(event => {
            const li = document.createElement("li");
            const time = document.createElement("time");
            time.dateTime = event.at;
            time.textContent = formatDate(event.at);
            const what = document.createElement("span");
            what.textContent = eventText(event);
            li.append(time, what);
            return li;
        }));
    }

    // The last automatic result also fills the diagnostic, unless a test of
    // this page is already shown or another domain is being typed.
    function adoptMonitoringResult(data) {
        const result = data.last_result;
        if (!result || !domainIsSaved() || document.getElementById("btn-test").disabled ||
                (currentKey.fingerprint || null) !== (result.fingerprint || null)) return;
        if (diagnosticIsCurrent() && lastDiagData &&
                new Date(lastDiagData.checked_at) >= new Date(result.checked_at)) return;
        applyDiagnostic(document.getElementById("domain-input").value.trim(), result);
    }

    async function loadMonitoring() {
        try {
            const data = await api("api/monitoring");
            renderMonitoring(data);
            adoptMonitoringResult(data);
        } catch (e) {
            console.error("Could not load the monitoring state", e);
        }
    }

    // -----------------------------------------------------------------
    // Saved domain (preferences.json, see preferences.py)
    // -----------------------------------------------------------------
    let savedDomain = INITIAL.saved_domain || "";
    // Domain the server uses (saved domain, else the app option).
    let effectiveDomain = INITIAL.public_domain || "";

    function normaliseDomain(value) {
        return value.trim().toLowerCase().replace(/^https:\/\//, "").replace(/\/+$/, "")
            .replace(/\.$/, "");
    }

    function domainIsSaved() {
        const typed = normaliseDomain(document.getElementById("domain-input").value);
        return Boolean(typed) && typed === normaliseDomain(effectiveDomain);
    }

    // No other domain is being typed.
    function domainIsCurrent() {
        return domainIsSaved() || !effectiveDomain;
    }

    function renderDomainState() {
        const el = document.getElementById("domain-state");
        const typed = document.getElementById("domain-input").value.trim();
        if (!typed) {
            el.textContent = t("domain_state_empty", "Enter the public domain that serves the key.");
        } else if (domainIsSaved()) {
            el.textContent = savedDomain ? t("domain_state_saved", "Saved.")
                : t("domain_state_option", "From the app configuration.");
        } else {
            el.textContent = t("domain_state_unsaved", "Not saved yet.");
        }
    }

    async function saveDomain() {
        await busy(document.getElementById("btn-save-domain"), async () => {
            const domain = document.getElementById("domain-input").value.trim();
            const data = await api("api/preferences", {
                method: "PUT", body: JSON.stringify({ domain }),
            });
            if (data.ok === false) {
                toast(t("domain_err_" + data.reason, t("domain_err_invalid_domain")));
                return;
            }
            savedDomain = data.domain;
            effectiveDomain = data.effective_domain;
            document.getElementById("domain-input").value = data.effective_domain;
            updatePublicUrlDisplay();
            markDiagnosticStale();
            renderDomainState();
            renderSteps();
            loadMonitoring();
            renderProxyGuide();
            toast(t("domain_saved", "Domain saved"));
            setStepsDone((await api("api/status")).steps_done);
        });
    }

    // -----------------------------------------------------------------
    // DNS server of the check ("" = automatic, see domain_check.py)
    // -----------------------------------------------------------------
    let dnsServer = INITIAL.dns_server || "";

    function renderDnsState() {
        document.getElementById("dns-section-state").textContent = dnsServer || t("dns_auto");
    }

    async function saveDnsServer() {
        await busy(document.getElementById("btn-save-dns"), async () => {
            const input = document.getElementById("dns-input");
            const data = await api("api/preferences", {
                method: "PUT", body: JSON.stringify({ dns_server: input.value.trim() }),
            });
            if (data.ok === false) {
                toast(t("dns_err_invalid"));
                return;
            }
            dnsServer = data.dns_server;
            input.value = dnsServer;
            renderDnsState();
            toast(t("dns_saved"));
        });
    }

    // -----------------------------------------------------------------
    // Guided setup (step states)
    // -----------------------------------------------------------------
    function diagnosticIsCurrent() {
        if (!lastDiag) return false;
        const domain = document.getElementById("domain-input").value.trim();
        return domain === lastDiag.domain &&
            (currentKey.fingerprint || null) === lastDiag.fingerprint;
    }

    function stepStates() {
        const key = currentKey.state || (currentKey.exists ? "ok" : "missing");
        const diag = diagnosticIsCurrent() ? lastDiag : null;
        const reached = (id) => diag && diag.steps[id] && diag.steps[id] !== "fail" &&
            diag.steps[id] !== "skipped";
        return {
            key: key === "ok" ? "done" : (key === "missing" ? "todo" : "problem"),
            domain: domainIsSaved() ? "done" : "todo",
            developer: "todo",
            // Only the diagnostic tells whether the proxy forwards the path.
            proxy: !diag ? "todo" : (reached("http") ? "done"
                : diag.inconclusive ? "unverified" : "problem"),
            verify: !diag ? "todo" : (diag.public_ok ? "done"
                : diag.inconclusive ? "unverified" : "problem"),
            pair: currentTeslaRegistration() === "mismatch" ? "problem" : "todo",
        };
    }

    // Ticked by the user, for the current domain and key (preferences.py).
    let stepsDone = INITIAL.steps_done || [];

    function setStepsDone(steps) {
        stepsDone = steps;
        renderSteps();
    }

    async function tickStep(box) {
        const step = box.closest("[data-step]").dataset.step;
        const done = box.checked;
        await busy(box, async () => {
            const data = await api("api/steps/" + step, {
                method: "PUT", body: JSON.stringify({ done }),
            });
            setStepsDone(data.steps_done);
        });
        box.checked = stepsDone.includes(step);  // unchanged if it could not be saved
    }

    function renderSteps() {
        const states = stepStates();
        const advanced = advancedJourney();
        document.getElementById("key-step-text").textContent =
            t(advanced ? "key_step_standalone" : "key_step_ha");
        document.getElementById("pair-intro").textContent =
            t(advanced ? "pair_intro_standalone" : "pair_intro_ha");
        document.querySelectorAll("[data-ha-only]").forEach(node => {
            node.hidden = advanced;
        });
        let number = 0;
        document.querySelectorAll("#steps .tfk-steps__item").forEach(item => {
            if (item.hidden) return;
            item.querySelector(".tfk-steps__num").textContent = String(++number);
            const checked = states[item.dataset.step];  // what the app sees comes first
            const ticked = stepsDone.includes(item.dataset.step) && domainIsCurrent();
            const known = checked === "done" || checked === "problem";
            const state = !known && ticked ? "done" : checked;
            const box = item.querySelector(".tfk-tick");
            if (box) {
                box.hidden = known;
                const input = box.querySelector("input");
                if (!input.disabled) input.checked = ticked;
            }
            item.dataset.state = state;
            const label = item.querySelector(".tfk-steps__state");
            label.dataset.state = state;
            label.textContent = t("step_state_" + state, state);
        });
        renderPairing();
        renderHaError();
    }

    // Only the step to do next is unfolded.
    function openNextStep() {
        const items = Array.from(document.querySelectorAll("#steps .tfk-steps__item"));
        if (items.some(item => item.open)) return;
        const next = items.find(item =>
            !item.hidden && item.dataset.state !== "done");
        if (next) next.open = true;
    }

    // -----------------------------------------------------------------
    // Vehicle pairing link (pairing.py builds it; api/pairing, api/qr/pairing)
    // -----------------------------------------------------------------
    const VIN_RE = /^[A-HJ-NPR-Z0-9]{17}$/;
    let pairingShown = null;  // "domain|vin" currently displayed

    function currentVin() {
        return document.getElementById("pair-vin").value.trim().toUpperCase();
    }

    // Known prerequisites that are not met: no link rather than a link that
    // cannot work.
    function pairingBlockReason() {
        if ((currentKey.state || "missing") !== "ok") return "key";
        if (!normaliseDomain(effectiveDomain)) return "domain";
        if (!domainIsSaved()) return "unsaved";
        if (currentTeslaRegistration() === "mismatch") return "mismatch";
        const vin = currentVin();
        if (vin && !VIN_RE.test(vin)) return "vin";
        return "";
    }

    async function renderPairing() {
        document.getElementById("pair-qr").alt = t("pair_qr_alt");
        const blocked = document.getElementById("pair-blocked");
        const ready = document.getElementById("pair-ready");
        const reason = pairingBlockReason();
        if (reason) {
            blocked.textContent = t("pair_blocked_" + reason);
            blocked.classList.add("show");
            ready.hidden = true;
            pairingShown = null;
            return;
        }
        const vin = currentVin();
        const shownKey = effectiveDomain + "|" + vin;
        if (pairingShown === shownKey) return;
        pairingShown = shownKey;
        try {
            const query = vin ? "?vin=" + encodeURIComponent(vin) : "";
            const data = await api("api/pairing" + query);
            if (data.ok === false) throw new Error(data.reason);
            if (pairingShown !== shownKey) return;  // changed meanwhile
            const link = document.getElementById("pair-link");
            link.href = data.link;
            link.textContent = data.link;
            const qr = document.getElementById("pair-qr");
            qr.src = apiBase() + "api/qr/pairing" + query + (query ? "&" : "?") + "_=" + Date.now();
            blocked.classList.remove("show");
            ready.hidden = false;
        } catch (e) {
            console.error(e);
            pairingShown = null;
            blocked.textContent = t("pair_blocked_error");
            blocked.classList.add("show");
            ready.hidden = true;
        }
    }

    function getCurrentPublicUrl() {
        return document.getElementById("public-url").textContent.trim();
    }

    // -----------------------------------------------------------------
    // Proxy guide with the user's own values (the examples stay the tested files)
    // -----------------------------------------------------------------
    const PROXY_HOST = "192.168.1.10";
    const PROXY_DOMAIN = "tesla-key.example.com";
    const proxyExamples = new Map();

    // Opened through its local address, Home Assistant tells its own IP.
    function guessProxyHost() {
        const host = window.location.hostname;
        return /^(10|192\.168|172\.(1[6-9]|2\d|3[01]))(\.\d{1,3})+$/.test(host) ? host : "";
    }

    function setupProxyGuide() {
        document.querySelectorAll("#proxy-section .tfk-code").forEach(pre =>
            proxyExamples.set(pre, pre.textContent));
        document.getElementById("proxy-host").value = guessProxyHost();
        renderProxyGuide();
    }

    function renderProxyGuide() {
        const typed = document.getElementById("proxy-host").value.trim();
        // Host name or IPv4 address: nothing that could change the configuration.
        const host = /^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$/.test(typed) ? typed : "";
        const saved = normaliseDomain(effectiveDomain);
        const domain = /^[a-z0-9.-]+$/.test(saved) ? saved : "";
        proxyExamples.forEach((example, pre) => {
            pre.textContent = example.split("\n")
                // "Replace…" comments whose values are all filled in.
                .filter(line => !line.startsWith("# Replace ") ||
                    (line.includes(PROXY_HOST) && !host) || (line.includes(PROXY_DOMAIN) && !domain))
                .join("\n")
                .replaceAll(PROXY_HOST, host || PROXY_HOST)
                .replaceAll(PROXY_DOMAIN, domain || PROXY_DOMAIN);
        });
        document.getElementById("proxy-state").textContent =
            typed && !host ? t("proxy_state_invalid")
                : host && domain ? t("proxy_state_ready")
                : !domain ? t("proxy_state_no_domain") : t("proxy_state_no_host");
    }

    // -----------------------------------------------------------------
    // Help with the errors of Home Assistant's config flow
    // -----------------------------------------------------------------
    function renderHaError() {
        const error = document.getElementById("ha-error-select").value;
        document.getElementById("ha-error-help").textContent = t({
            public_key_not_found: "ha_error_pem",
            public_key_mismatch: "ha_error_mismatch",
            precondition_failed: "ha_error_precondition",
            invalid_response: "ha_error_region",
            invalid_domain: "ha_error_origin",
            redirect_uri: "ha_error_redirect",
        }[error] || "ha_error_other");
        const live = document.getElementById("ha-error-live");
        if (error !== "public_key_not_found" && error !== "public_key_mismatch") {
            live.textContent = "";
        } else if (!diagnosticIsCurrent() || !lastDiagData || lastDiag.inconclusive) {
            live.textContent = t("ha_live_unknown");
        } else {
            const failed = lastDiagData.steps.find(s => s.status === "fail");
            live.textContent = lastDiag.public_ok
                ? fmt(t("ha_live_ok"), { date: formatDate(lastDiagData.checked_at) })
                : fmt(t("ha_live_failed"), {
                    cause: failed ? stepText(failed.id, failed.code, failed.params) : "" });
        }
    }

    // -----------------------------------------------------------------
    // Anonymous report (report.py)
    // -----------------------------------------------------------------
    async function showReport() {
        await busy(document.getElementById("btn-report"), async () => {
            const resp = await fetch(apiBase() + "api/report");
            if (!resp.ok) throw new Error("API " + resp.status);
            document.getElementById("report-text").textContent = await resp.text();
            document.getElementById("report").hidden = false;
        });
    }

    // -----------------------------------------------------------------
    // Tabs
    // -----------------------------------------------------------------
    function setupTabs() {
        document.querySelectorAll(".tfk-tab").forEach(tab => {
            tab.addEventListener("click", () => {
                document.querySelectorAll(".tfk-tab").forEach(t => t.classList.remove("active"));
                document.querySelectorAll(".tfk-tab-panel").forEach(p => p.classList.remove("active"));
                tab.classList.add("active");
                document.getElementById("tab-" + tab.dataset.tab).classList.add("active");
            });
        });
    }

    // -----------------------------------------------------------------
    // Boot
    // -----------------------------------------------------------------
    function bindEvents() {
        document.getElementById("key-source-mode").addEventListener("change", chooseKeySource);
        document.getElementById("btn-ack-ha-change").addEventListener("click", acknowledgeHaChange);
        document.getElementById("btn-generate").addEventListener("click", generateKey);
        document.getElementById("btn-repair").addEventListener("click", repairKey);

        document.getElementById("btn-regenerate").addEventListener("click", openRegenModal);
        document.getElementById("regen-confirm-input").addEventListener("input", (e) => {
            const typed = e.target.value.trim().toUpperCase();
            document.getElementById("btn-regen-confirm").disabled =
                typed !== expectedRegenPhrase().toUpperCase();
        });
        document.getElementById("btn-backup-now").addEventListener("click", backupNow);
        document.getElementById("tesla-region").addEventListener("change", () => {
            updateTeslaButton();
            invalidateTeslaCheck();
        });
        document.getElementById("tesla-token").addEventListener("input", updateTeslaButton);
        document.getElementById("btn-tesla-check").addEventListener("click", checkTeslaRegistration);
        document.getElementById("btn-import").addEventListener("click", openImportModal);
        document.getElementById("btn-import-cancel").addEventListener("click", closeImportModal);
        document.getElementById("btn-import-confirm").addEventListener("click", importKey);
        ["import-private", "import-public"].forEach(id =>
            document.getElementById(id).addEventListener("change", updateImportButton));
        document.getElementById("import-confirm-input").addEventListener("input", updateImportButton);
        document.getElementById("btn-regen-cancel").addEventListener("click", () => {
            closeModal("modal-regen");
        });
        document.getElementById("btn-regen-confirm").addEventListener("click", async () => {
            const btn = document.getElementById("btn-regen-confirm");
            if (btn.disabled) return;
            closeModal("modal-regen");
            await busy(btn, regenerateKey);
        });

        document.getElementById("btn-copy-pem").addEventListener("click", () => {
            const pem = document.getElementById("pem-content").textContent;
            copyToClipboard(pem);
        });
        document.getElementById("btn-copy-url").addEventListener("click", () => {
            copyToClipboard(getCurrentPublicUrl());
        });

        document.getElementById("btn-test").addEventListener("click", testUrl);
        document.getElementById("proxy-host").addEventListener("input", renderProxyGuide);
        document.getElementById("btn-copy-proxy").addEventListener("click", () => {
            copyToClipboard(document.querySelector(".tfk-tab-panel.active .tfk-code").textContent);
        });
        document.getElementById("ha-error-select").addEventListener("change", renderHaError);
        document.getElementById("btn-report").addEventListener("click", showReport);
        document.getElementById("btn-copy-report").addEventListener("click", () => {
            copyToClipboard(document.getElementById("report-text").textContent);
        });

        document.getElementById("btn-save-domain").addEventListener("click", saveDomain);
        document.getElementById("pair-vin").addEventListener("input", renderPairing);
        document.getElementById("btn-copy-pair").addEventListener("click", () => {
            copyToClipboard(document.getElementById("pair-link").href);
        });
        document.getElementById("domain-input").addEventListener("keydown", (e) => {
            if (e.key === "Enter") saveDomain();
        });
        document.getElementById("domain-input").addEventListener("input", () => {
            invalidateTeslaCheck();
            renderDomainState();
            renderSourceDecision();
            markDiagnosticStale();
            updatePublicUrlDisplay();
        });
        document.querySelectorAll(".tfk-tick input").forEach(box =>
            box.addEventListener("change", () => tickStep(box)));
        document.getElementById("btn-save-dns").addEventListener("click", saveDnsServer);
        document.getElementById("dns-input").addEventListener("keydown", (e) => {
            if (e.key === "Enter") saveDnsServer();
        });

        // Close modals on backdrop click
        document.querySelectorAll(".tfk-modal").forEach(m => {
            m.addEventListener("click", (e) => {
                if (e.target !== m) return;
                if (m.id === "modal-import") closeImportModal();
                else closeModal(m.id);
            });
        });

        document.addEventListener("keydown", onModalKeydown);

        // Language switcher
        document.querySelectorAll("#lang-switch button").forEach(b => {
            b.addEventListener("click", () => switchLanguage(b.dataset.lang));
        });

        setupTabs();
    }

    document.addEventListener("DOMContentLoaded", () => {
        bindEvents();
        renderKeyState(currentKey);  // dates in the page language
        renderDomainState();
        loadBackups();
        updatePublicUrlDisplay();
        applyTranslations();
        setupProxyGuide();
        renderDnsState();
        loadMonitoring().then(openNextStep);
        setInterval(loadMonitoring, 60000);
        setInterval(async () => {
            try {
                const data = await api("api/status");
                stepsDone = data.steps_done;
                renderKeyState(data.key);
            } catch (e) {
                console.error("Could not refresh key status", e);
            }
        }, 10000);
    });
})();
