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
            });
        } catch (e) {
            console.error("Failed to load language", lang, e);
        }
    }

    function applyTranslations() {
        document.querySelectorAll("[data-i18n]").forEach(el => {
            const key = el.dataset.i18n;
            if (translations[key]) el.textContent = translations[key];
        });
    }

    // -----------------------------------------------------------------
    // Key management
    // -----------------------------------------------------------------
    function renderKeyState(info) {
        const state = (info && info.state) || (info && info.exists ? "ok" : "missing");
        const hasKey = state === "ok";
        const show = (id, visible, display) => {
            document.getElementById(id).style.display = visible ? (display || "inline-flex") : "none";
        };
        document.getElementById("key-section").dataset.keyState = state;
        show("key-meta", hasKey, "grid");
        show("pem-box", hasKey, "block");
        show("key-empty", state === "missing", "block");
        show("btn-generate", state === "missing");
        show("btn-repair", Boolean(info && info.repairable));
        show("btn-regenerate", state !== "missing");
        show("btn-copy-pem", hasKey);
        show("btn-download", hasKey);

        const problem = document.getElementById("key-problem");
        const hasProblem = state !== "ok" && state !== "missing";
        problem.textContent = hasProblem ? t("key_state_" + state) : "";
        problem.classList.toggle("show", hasProblem);

        const dotKey = document.getElementById("dot-key");
        const statusKey = document.getElementById("status-key");
        if (hasKey) {
            dotKey.className = "tfk-dot tfk-dot--ok";
            statusKey.textContent = t("status_key_ok", "Key generated");
            document.getElementById("key-fingerprint").textContent = info.fingerprint || "—";
            document.getElementById("key-created").textContent = info.created_at || "—";
            document.getElementById("pem-content").textContent = info.public_pem || "";
        } else if (state === "missing") {
            dotKey.className = "tfk-dot tfk-dot--warn";
            statusKey.textContent = t("status_key_missing", "No key yet");
        } else {
            dotKey.className = "tfk-dot tfk-dot--err";
            statusKey.textContent = t("status_key_problem", "Key needs attention");
        }
    }

    // Key endpoints answer the key info, or {ok: false, reason, key} (409).
    function handleKeyResponse(data, successMessage) {
        const info = data && data.ok === false ? data.key : data;
        renderKeyState(info);
        toast(data && data.ok === false ? t("key_state_" + data.reason) : successMessage);
        refreshQr();
    }

    async function generateKey() {
        const btn = document.getElementById("btn-generate");
        btn.disabled = true;
        try {
            handleKeyResponse(await api("api/key/generate", { method: "POST" }),
                t("status_key_ok", "Key generated"));
        } finally {
            btn.disabled = false;
        }
    }

    async function regenerateKey() {
        handleKeyResponse(await api("api/key/regenerate", { method: "POST" }),
            t("status_key_ok", "Key generated"));
    }

    async function repairKey() {
        const btn = document.getElementById("btn-repair");
        btn.disabled = true;
        try {
            handleKeyResponse(await api("api/key/repair", { method: "POST" }),
                t("key_repaired", "Public key rebuilt"));
        } finally {
            btn.disabled = false;
        }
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
    }

    // Reason codes returned by /api/test (see domain_check.py).
    const TEST_FAILURE_KEYS = {
        no_domain: "test_fail_no_domain",
        no_key: "status_key_missing",
        invalid_domain: "test_fail_invalid_domain",
        forbidden_address: "test_fail_forbidden_address",
        dns_error: "test_fail_dns",
        redirect: "test_fail_redirect",
        timeout: "test_fail_timeout",
        too_large: "test_fail_wrong_content",
        wrong_content: "test_fail_wrong_content",
    };

    function failureMessage(data) {
        const key = TEST_FAILURE_KEYS[data.reason] || "test_fail_unreachable";
        let message = t(key);
        if (data.status_code && data.reason !== "match") {
            message += " (HTTP " + Number(data.status_code) + ")";
        }
        return message;
    }

    async function testUrl() {
        const domain = document.getElementById("domain-input").value.trim();
        const resultEl = document.getElementById("test-result");
        const btn = document.getElementById("btn-test");

        if (!domain) {
            resultEl.className = "tfk-test-result show tfk-test-result--warn";
            resultEl.textContent = t("test_fail_no_domain");
            return;
        }

        btn.disabled = true;
        const originalText = btn.textContent;
        btn.textContent = t("btn_testing", "Testing…");
        resultEl.className = "tfk-test-result";

        try {
            const data = await api("api/test", {
                method: "POST",
                body: JSON.stringify({ domain }),
            });

            const dotUrl = document.getElementById("dot-url");
            const statusUrl = document.getElementById("status-url");

            if (data.ok) {
                resultEl.className = "tfk-test-result show tfk-test-result--ok";
                resultEl.textContent = t("test_success");
                dotUrl.className = "tfk-dot tfk-dot--ok";
                statusUrl.textContent = t("status_url_ok");
            } else if (data.reason === "wrong_content") {
                resultEl.className = "tfk-test-result show tfk-test-result--err";
                resultEl.textContent = t("test_fail_wrong_content");
                dotUrl.className = "tfk-dot tfk-dot--err";
                statusUrl.textContent = t("status_url_error");
            } else {
                resultEl.className = "tfk-test-result show tfk-test-result--err";
                resultEl.textContent = failureMessage(data);
                dotUrl.className = "tfk-dot tfk-dot--err";
                statusUrl.textContent = t("status_url_error");
            }
        } catch (e) {
            resultEl.className = "tfk-test-result show tfk-test-result--err";
            resultEl.textContent = t("test_fail_unreachable");
        } finally {
            btn.disabled = false;
            btn.textContent = originalText;
        }
    }

    // -----------------------------------------------------------------
    // QR code
    // -----------------------------------------------------------------
    function refreshQr() {
        const img = document.getElementById("qr-image");
        img.src = apiBase() + "api/qr?payload=" + encodeURIComponent(getCurrentPublicUrl()) + "&_=" + Date.now();
    }

    function getCurrentPublicUrl() {
        return document.getElementById("public-url").textContent.trim();
    }

    function showQrLarge() {
        const modal = document.getElementById("modal-qr");
        const img = document.getElementById("qr-large");
        img.src = apiBase() + "api/qr?payload=" + encodeURIComponent(getCurrentPublicUrl()) + "&size=large&_=" + Date.now();
        modal.classList.add("show");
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
        document.getElementById("btn-generate").addEventListener("click", generateKey);
        document.getElementById("btn-repair").addEventListener("click", repairKey);

        document.getElementById("btn-regenerate").addEventListener("click", () => {
            document.getElementById("modal-regen").classList.add("show");
        });
        document.getElementById("btn-regen-cancel").addEventListener("click", () => {
            document.getElementById("modal-regen").classList.remove("show");
        });
        document.getElementById("btn-regen-confirm").addEventListener("click", async () => {
            document.getElementById("modal-regen").classList.remove("show");
            await regenerateKey();
        });

        document.getElementById("btn-copy-pem").addEventListener("click", () => {
            const pem = document.getElementById("pem-content").textContent;
            copyToClipboard(pem);
        });
        document.getElementById("btn-copy-url").addEventListener("click", () => {
            copyToClipboard(getCurrentPublicUrl());
        });
        document.getElementById("btn-copy-link").addEventListener("click", () => {
            copyToClipboard(getCurrentPublicUrl());
        });

        document.getElementById("btn-test").addEventListener("click", testUrl);

        document.getElementById("domain-input").addEventListener("input", () => {
            updatePublicUrlDisplay();
            refreshQr();
        });

        document.getElementById("btn-qr-large").addEventListener("click", showQrLarge);
        document.getElementById("btn-qr-close").addEventListener("click", () => {
            document.getElementById("modal-qr").classList.remove("show");
        });

        // Close modals on backdrop click
        document.querySelectorAll(".tfk-modal").forEach(m => {
            m.addEventListener("click", (e) => {
                if (e.target === m) m.classList.remove("show");
            });
        });

        // Language switcher
        document.querySelectorAll("#lang-switch button").forEach(b => {
            b.addEventListener("click", () => switchLanguage(b.dataset.lang));
        });

        setupTabs();
    }

    document.addEventListener("DOMContentLoaded", () => {
        bindEvents();
        updatePublicUrlDisplay();
        applyTranslations();
    });
})();