"use strict";

(function (global) {
  const I = global.MD_I18N;
  const SVG_NS = "http://www.w3.org/2000/svg";

  function readStoredTheme() {
    try {
      const saved = sessionStorage.getItem("memdepot_theme");
      if (saved === "light" || saved === "dark") return saved;
    } catch (_) {}
    return null;
  }

  const state = {
    hello: null,
    view: "admin",
    adminTab: "overview",
    setupStep: null,
    idleSeconds: 900,
    lastActivity: Date.now(),
    over: false,
    overReason: null,
    theme: readStoredTheme(), // null = follow prefers-color-scheme, "light" | "dark"
    menuOpen: false,
    activeJob: null,
    jobFollowing: false,
    jobListeners: new Set(),
    modalPrevFocus: null,
    modalLocked: false,
    modalOnClose: null,
    modalGuardClose: null,
    backupKeep: 7,
    keepaliveInFlight: false,
    onRedraw: null,
  };

  function byId(id) {
    return document.getElementById(id);
  }

  function setChildren(parent, ...nodes) {
    const clean = [];
    for (const item of nodes) {
      if (item === null || item === undefined || item === false) continue;
      if (Array.isArray(item)) {
        for (const sub of item) {
          if (sub !== null && sub !== undefined && sub !== false) clean.push(sub);
        }
      } else {
        clean.push(item);
      }
    }
    parent.replaceChildren(...clean);
  }

  function el(tag, props, ...children) {
    const node = document.createElement(tag);
    if (props) {
      for (const [k, v] of Object.entries(props)) {
        if (v === undefined || v === null || v === false) continue;
        if (k === "className") node.className = v;
        else if (k === "textContent") node.textContent = String(v);
        else if (k === "dataset") {
          for (const [dk, dv] of Object.entries(v)) {
            if (dv !== undefined && dv !== null) node.dataset[dk] = String(dv);
          }
        } else if (k.startsWith("on") && typeof v === "function") {
          node.addEventListener(k.slice(2).toLowerCase(), v);
        } else if (k.startsWith("aria-") || k === "role" || k === "for" || k === "tabindex" || k === "list") {
          node.setAttribute(k, String(v));
        } else if (v === true) {
          node.setAttribute(k, "");
          if (k in node) node[k] = true;
        } else if (k in node && k !== "type") {
          node[k] = v;
        } else {
          node.setAttribute(k, String(v));
        }
      }
    }
    for (const child of children) {
      if (child === null || child === undefined || child === false) continue;
      if (Array.isArray(child)) {
        for (const c of child) {
          if (c !== null && c !== undefined && c !== false) {
            node.append(typeof c === "string" || typeof c === "number" ? document.createTextNode(String(c)) : c);
          }
        }
      } else {
        node.append(typeof child === "string" || typeof child === "number" ? document.createTextNode(String(child)) : child);
      }
    }
    return node;
  }

  const ICON_PATHS = {
    brand: [
      { tag: "rect", x: "3", y: "4", width: "18", height: "16", rx: "3" },
      { tag: "line", x1: "3", y1: "9.5", x2: "21", y2: "9.5" },
      { tag: "line", x1: "8", y1: "14", x2: "16", y2: "14" },
    ],
    check: [{ tag: "polyline", points: "20 6 9 17 4 12" }],
    x: [
      { tag: "line", x1: "18", y1: "6", x2: "6", y2: "18" },
      { tag: "line", x1: "6", y1: "6", x2: "18", y2: "18" },
    ],
    alert: [
      { tag: "path", d: "M10.3 3.9 1.8 18.5a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z" },
      { tag: "line", x1: "12", y1: "9.5", x2: "12", y2: "14" },
      { tag: "circle", cx: "12", cy: "17.5", r: "0.7" },
    ],
    search: [
      { tag: "circle", cx: "11", cy: "11", r: "7" },
      { tag: "line", x1: "21", y1: "21", x2: "16.65", y2: "16.65" },
    ],
    plus: [
      { tag: "line", x1: "12", y1: "5", x2: "12", y2: "19" },
      { tag: "line", x1: "5", y1: "12", x2: "19", y2: "12" },
    ],
    sun: [
      { tag: "circle", cx: "12", cy: "12", r: "4" },
      { tag: "line", x1: "12", y1: "2", x2: "12", y2: "5" },
      { tag: "line", x1: "12", y1: "19", x2: "12", y2: "22" },
      { tag: "line", x1: "4.9", y1: "4.9", x2: "7", y2: "7" },
      { tag: "line", x1: "17", y1: "17", x2: "19.1", y2: "19.1" },
      { tag: "line", x1: "2", y1: "12", x2: "5", y2: "12" },
      { tag: "line", x1: "19", y1: "12", x2: "22", y2: "12" },
      { tag: "line", x1: "4.9", y1: "19.1", x2: "7", y2: "17" },
      { tag: "line", x1: "17", y1: "7", x2: "19.1", y2: "4.9" },
    ],
    moon: [
      { tag: "path", d: "M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z" },
    ],
    trash: [
      { tag: "polyline", points: "3 6 5 6 21 6" },
      { tag: "path", d: "M8 6V4a1 1 0 0 1 1-1h6a1 1 0 0 1 1 1v2" },
      { tag: "path", d: "M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6" },
    ],
    archive: [
      { tag: "rect", x: "3", y: "4", width: "18", height: "4", rx: "1" },
      { tag: "path", d: "M5 8v11a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8" },
      { tag: "line", x1: "10", y1: "12", x2: "14", y2: "12" },
    ],
    sliders: [
      { tag: "line", x1: "4", y1: "7", x2: "20", y2: "7" },
      { tag: "line", x1: "4", y1: "17", x2: "20", y2: "17" },
      { tag: "circle", cx: "9", cy: "7", r: "2" },
      { tag: "circle", cx: "15", cy: "17", r: "2" },
    ],
    home: [
      { tag: "path", d: "M3 10.5 12 3l9 7.5" },
      { tag: "path", d: "M5 9.5V20a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V9.5" },
    ],
    book: [
      { tag: "path", d: "M4 5.5A2.5 2.5 0 0 1 6.5 3H20v18H6.5A2.5 2.5 0 0 1 4 18.5z" },
      { tag: "line", x1: "8", y1: "7.5", x2: "16", y2: "7.5" },
      { tag: "line", x1: "8", y1: "11.5", x2: "14", y2: "11.5" },
    ],
    external: [
      { tag: "path", d: "M14 3h7v7" },
      { tag: "line", x1: "10", y1: "14", x2: "21", y2: "3" },
      { tag: "path", d: "M19 14v5a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2h5" },
    ],
    menu: [
      { tag: "circle", cx: "5", cy: "12", r: "1.5" },
      { tag: "circle", cx: "12", cy: "12", r: "1.5" },
      { tag: "circle", cx: "19", cy: "12", r: "1.5" },
    ],
    copy: [
      { tag: "rect", x: "9", y: "9", width: "13", height: "13", rx: "2" },
      { tag: "path", d: "M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" },
    ],
  };

  function svgIcon(name, size = 18) {
    const svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("width", String(size));
    svg.setAttribute("height", String(size));
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "1.8");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    svg.classList.add("icon");
    for (const spec of ICON_PATHS[name] || []) {
      const child = document.createElementNS(SVG_NS, spec.tag);
      for (const [k, v] of Object.entries(spec)) {
        if (k !== "tag") child.setAttribute(k, v);
      }
      svg.appendChild(child);
    }
    return svg;
  }

  function externalLink(address, label) {
    const a = el("a", {
      className: "ext-link",
      rel: "noopener noreferrer",
      target: "_blank",
    }, label, svgIcon("external", 14));
    if (typeof address === "string" && /^https?:\/\//i.test(address)) {
      a.setAttribute("href", address);
    }
    return a;
  }

  function announce(message) {
    const live = byId("sr-live");
    if (!live) return;
    live.textContent = "";
    requestAnimationFrame(() => {
      live.textContent = message;
    });
  }

  function effectiveTheme() {
    if (state.theme === "light" || state.theme === "dark") return state.theme;
    return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }

  function applyTheme(next) {
    state.theme = next;
    try {
      if (next === "light" || next === "dark") sessionStorage.setItem("memdepot_theme", next);
      else sessionStorage.removeItem("memdepot_theme");
    } catch (_) {}
    if (next === "light" || next === "dark") {
      document.documentElement.dataset.theme = next;
    } else {
      delete document.documentElement.dataset.theme;
    }
  }

  function shortenPath(fullPath, maxLen = 42) {
    const raw = String(fullPath || "");
    if (raw.length <= maxLen) return { text: raw, shortened: false };
    const sep = raw.includes("\\") && !raw.includes("/") ? "\\" : "/";
    const parts = raw.split(sep).filter((p, idx) => p !== "" || idx === 0);
    if (parts.length <= 2) {
      return { text: `${raw.slice(0, 14)}…${raw.slice(-(maxLen - 15))}`, shortened: true };
    }
    const prefix = parts[0] === "" ? `${sep}${parts[1] || ""}` : parts[0];
    const tail = parts.slice(-2).join(sep);
    let candidate = `${prefix}${sep}…${sep}${tail}`;
    if (candidate.length > maxLen + 8) {
      candidate = `…${sep}${tail}`;
    }
    if (candidate.length >= raw.length - 3) {
      return { text: raw, shortened: false };
    }
    return { text: candidate, shortened: true };
  }

  async function copyText(text) {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      try {
        await navigator.clipboard.writeText(text);
        return true;
      } catch (_) {}
    }
    try {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.className = "sr-only";
      document.body.append(ta);
      ta.select();
      const ok = document.execCommand("copy");
      ta.remove();
      return ok;
    } catch (_) {
      return false;
    }
  }

  function pathDisplay(fullPath) {
    const raw = String(fullPath || "");
    const { text: shortText, shortened } = shortenPath(raw);
    let expanded = false;

    const codeEl = el("code", { className: "path-code mono-wrap", title: raw, textContent: shortText });
    const actions = el("span", { className: "path-actions" });

    if (shortened) {
      const toggleBtn = el("button", {
        type: "button",
        className: "btn-inline-chip",
        "aria-expanded": "false",
        textContent: I.t("path_show_full"),
        onclick: () => {
          expanded = !expanded;
          codeEl.textContent = expanded ? raw : shortText;
          toggleBtn.textContent = I.t(expanded ? "path_show_short" : "path_show_full");
          toggleBtn.setAttribute("aria-expanded", expanded ? "true" : "false");
        },
      });
      actions.append(toggleBtn);
    }

    const copyBtn = el("button", {
      type: "button",
      className: "btn-inline-chip",
      "aria-label": `${I.t("path_copy")}: ${raw}`,
      onclick: async () => {
        const ok = await copyText(raw);
        if (ok) {
          copyBtn.replaceChildren(svgIcon("check", 13), el("span", { textContent: I.t("path_copied") }));
          setTimeout(() => {
            if (copyBtn.isConnected) {
              copyBtn.replaceChildren(svgIcon("copy", 13), el("span", { textContent: I.t("path_copy") }));
            }
          }, 1800);
        }
      },
    }, svgIcon("copy", 13), el("span", { textContent: I.t("path_copy") }));
    actions.append(copyBtn);

    return el("div", { className: "path-display" }, codeEl, actions);
  }

  function toggleTheme() {
    applyTheme(effectiveTheme() === "dark" ? "light" : "dark");
    if (state.onRedraw) state.onRedraw(true);
  }

  // Rule 3 & 4: once closed/failed/idle, stop all future requests and empty the page.
  function shutdown(why) {
    if (state.over) return;
    state.over = true;
    state.overReason = why || "closed";
    state.jobFollowing = false;
    closeModal(true);

    const modeNav = byId("mode-nav");
    const utilNav = byId("utility-nav");
    const toasts = byId("toast-region");
    if (modeNav) modeNav.replaceChildren();
    if (utilNav) utilNav.replaceChildren();
    if (toasts) toasts.replaceChildren();

    renderClosedScreen();
  }

  function commandCopyRow(label, command) {
    const copyBtn = el("button", {
      type: "button",
      className: "btn-inline-chip",
      "aria-label": `${I.t("path_copy")}: ${command}`,
      onclick: async () => {
        const ok = await copyText(command);
        if (ok) {
          copyBtn.replaceChildren(svgIcon("check", 13), el("span", { textContent: I.t("path_copied") }));
          setTimeout(() => {
            if (copyBtn.isConnected) {
              copyBtn.replaceChildren(svgIcon("copy", 13), el("span", { textContent: I.t("path_copy") }));
            }
          }, 1800);
        }
      },
    }, svgIcon("copy", 13), el("span", { textContent: I.t("path_copy") }));

    return el("div", { className: "closed-cmd-row" },
      el("span", { className: "closed-cmd-label", textContent: label }),
      el("code", { className: "closed-cmd-code mono", textContent: command }),
      copyBtn
    );
  }

  function renderClosedScreen() {
    const main = byId("main");
    if (!main) return;
    const why = state.overReason || "closed";
    const titleKey = why === "idle" ? "idle_title" : why === "ended_by_user" ? "ended_by_user_title" : "closed_title";
    const bodyKey = why === "idle" ? "idle_body" : why === "ended_by_user" ? "ended_by_user_body" : "closed_body";

    const card = el("section", { className: "closed-card", "aria-labelledby": "closed-heading" },
      el("div", { className: "closed-icon" }, svgIcon(why === "ended_by_user" ? "check" : "alert", 28)),
      el("h2", { id: "closed-heading", className: "closed-title", textContent: I.t(titleKey) }),
      el("p", { className: "closed-body", textContent: I.t(bodyKey) }),
      why !== "ended_by_user"
        ? el("p", { className: "muted-text closed-terminal-help", textContent: I.t("closed_terminal_help") })
        : null,
      why !== "ended_by_user"
        ? el("div", { className: "closed-commands" },
            commandCopyRow(I.t("closed_label_setup"), I.t("closed_cmd_setup")),
            commandCopyRow(I.t("closed_label_admin"), I.t("closed_cmd_admin")))
        : null
    );
    main.replaceChildren(card);
    announce(I.t(titleKey));
  }

  async function api(name, args = {}) {
    if (state.over) {
      const err = new Error("page_closed");
      err.closed = true;
      throw err;
    }
    if (name !== "job") {
      state.lastActivity = Date.now();
    }
    let response;
    let payload;
    try {
      response = await fetch(`api/${name}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(args),
      });
      const ct = (response.headers.get("Content-Type") || "").toLowerCase();
      if (!ct.startsWith("application/json")) {
        throw new Error("non_json_response");
      }
      payload = await response.json();
    } catch (err) {
      shutdown("closed");
      throw err;
    }
    if (!payload || typeof payload !== "object") {
      shutdown("closed");
      throw new Error("invalid_payload");
    }
    if (payload.error) {
      const e = new Error(payload.error.reason || payload.error.code || "error");
      e.answer = payload.error;
      throw e;
    }
    return payload.ok;
  }

  // Rule 10: Single long-poll job follower across the entire page.
  function isJobActive(job) {
    return Boolean(job && (job.state === "running" || job.state === "cancelling"));
  }

  function onJob(fn) {
    state.jobListeners.add(fn);
    return () => state.jobListeners.delete(fn);
  }

  function notifyJob(job) {
    state.activeJob = job;
    for (const fn of [...state.jobListeners]) {
      try {
        fn(job);
      } catch (_) {
        // Keep other listeners running
      }
    }
  }

  async function ensureJobFollow(initialJob) {
    if (initialJob) {
      notifyJob(initialJob);
    }
    if (state.jobFollowing || state.over) return;
    if (!isJobActive(state.activeJob)) return;

    state.jobFollowing = true;
    try {
      let current = state.activeJob;
      while (!state.over && isJobActive(current)) {
        const res = await api("job", { after: current.revision, wait: true });
        current = res.job;
        notifyJob(current);
      }
    } catch (_) {
      // If server closed, api() already called shutdown()
    } finally {
      state.jobFollowing = false;
    }
  }

  async function checkRunningJob() {
    if (state.over) return null;
    try {
      const res = await api("job");
      if (res.job) {
        notifyJob(res.job);
        if (isJobActive(res.job)) {
          ensureJobFollow(res.job);
        }
      }
      return res.job;
    } catch (_) {
      return null;
    }
  }

  // I7: Active text editing counts as use — send a light hello at most once a minute (or half idle_seconds when short).
  document.addEventListener("input", (ev) => {
    if (state.over || state.keepaliveInFlight) return;
    const target = ev.target;
    if (!target || (target.tagName !== "TEXTAREA" && target.tagName !== "INPUT")) return;
    const intervalMs = Math.min(60000, Math.max(2000, Math.floor(state.idleSeconds * 1000 * 0.45)));
    if (Date.now() - state.lastActivity < intervalMs) return;
    state.keepaliveInFlight = true;
    api("hello").catch(() => {}).finally(() => {
      state.keepaliveInFlight = false;
    });
  });

  // Rule 4: Idle monitor
  setInterval(async () => {
    if (state.over) return;
    if (Date.now() - state.lastActivity < state.idleSeconds * 1000) return;
    if (isJobActive(state.activeJob)) {
      state.lastActivity = Date.now();
      return;
    }
    try {
      const res = await api("job");
      if (isJobActive(res.job)) {
        state.lastActivity = Date.now();
        ensureJobFollow(res.job);
      } else {
        shutdown("idle");
      }
    } catch (_) {
      // api() already shut down
    }
  }, 5000);

  // Toast notifications
  let toastSeq = 0;
  function toast(message, { tone = "info", actionLabel = null, onAction = null, duration = 6000 } = {}) {
    const region = byId("toast-region");
    if (!region || state.over) return;
    toastSeq += 1;
    const item = el("div", { className: `toast toast-${tone}`, role: tone === "danger" ? "alert" : "status" },
      el("span", { className: "toast-text", textContent: message }),
      actionLabel && onAction
        ? el("button", {
            type: "button",
            className: "btn btn-sm btn-ghost toast-action",
            textContent: actionLabel,
            onclick: async () => {
              item.remove();
              await onAction();
            },
          })
        : null,
      el("button", {
        type: "button",
        className: "toast-close",
        "aria-label": I.t("action_close"),
        onclick: () => item.remove(),
      }, svgIcon("x", 15))
    );
    region.append(item);
    announce(message);
    if (duration > 0) {
      setTimeout(() => {
        if (item.isConnected) item.remove();
      }, duration);
    }
    return item;
  }

  function getModalFocusables(dialog) {
    if (!dialog) return [];
    const sel = "a[href], button:not([disabled]), input:not([disabled]), textarea:not([disabled]), select:not([disabled]), summary, [tabindex]:not([tabindex='-1'])";
    return [...dialog.querySelectorAll(sel)].filter((node) => {
      if (node.hidden) return false;
      const rect = node.getBoundingClientRect();
      return rect.width > 0 && rect.height > 0;
    });
  }

  function setBackgroundInert(flag) {
    for (const id of ["topbar", "main", "skip-link"]) {
      const node = byId(id);
      if (node) node.inert = Boolean(flag);
    }
  }

  function requestModalClose() {
    if (state.modalLocked) return;
    if (state.modalGuardClose && !state.modalGuardClose()) return;
    closeModal();
  }

  // Accessible modal dialog
  function openModal({ title, body, footer = null, tone = "default", wide = false, locked = false, initialFocus = null, guardClose = null, onClose = null }) {
    const root = byId("modal-root");
    if (!root || state.over) return;
    if (!state.modalPrevFocus) {
      state.modalPrevFocus = document.activeElement;
    }
    state.modalLocked = Boolean(locked);
    state.modalOnClose = onClose;
    state.modalGuardClose = guardClose;

    const titleId = `modal-title-${Date.now()}`;
    const dialog = el("div", {
      className: `modal-dialog ${wide ? "modal-wide" : ""} ${tone === "danger" ? "modal-danger" : ""}`,
      role: "dialog",
      "aria-modal": "true",
      "aria-labelledby": titleId,
      tabindex: "-1",
    },
      el("div", { className: "modal-header" },
        el("h2", { id: titleId, className: "modal-title", textContent: title }),
        !locked
          ? el("button", {
              type: "button",
              className: "icon-btn modal-x",
              "aria-label": I.t("action_close"),
              onclick: () => requestModalClose(),
            }, svgIcon("x", 18))
          : null
      ),
      el("div", { className: "modal-body" }, body),
      footer ? el("div", { className: "modal-footer" }, footer) : null
    );

    const backdrop = el("div", {
      className: "modal-backdrop",
      onclick: (ev) => {
        if (ev.target === backdrop && !state.modalLocked) {
          requestModalClose();
        }
      },
    }, dialog);

    root.replaceChildren(backdrop);
    root.hidden = false;
    document.body.classList.add("has-modal");
    setBackgroundInert(true);
    requestAnimationFrame(() => {
      let target = null;
      if (initialFocus && typeof initialFocus.focus === "function" && initialFocus.isConnected) {
        target = initialFocus;
      } else if (typeof initialFocus === "string") {
        target = dialog.querySelector(initialFocus);
      }
      if (!target) {
        const list = getModalFocusables(dialog);
        target = list[0] || dialog;
      }
      target.focus();
    });
    return dialog;
  }

  function closeModal(force = false) {
    if (state.modalLocked && !force) return;
    const root = byId("modal-root");
    if (root) {
      root.replaceChildren();
      root.hidden = true;
    }
    document.body.classList.remove("has-modal");
    setBackgroundInert(false);
    const cb = state.modalOnClose;
    state.modalOnClose = null;
    state.modalGuardClose = null;
    state.modalLocked = false;
    const prev = state.modalPrevFocus;
    state.modalPrevFocus = null;
    if (cb && !force) {
      try { cb(); } catch (_) {}
    }
    if (prev && typeof prev.focus === "function" && prev.isConnected) {
      prev.focus();
    }
  }

  document.addEventListener("keydown", (ev) => {
    const root = byId("modal-root");
    if (!root || root.hidden) return;
    if (ev.key === "Escape" && !state.modalLocked) {
      ev.preventDefault();
      requestModalClose();
      return;
    }
    if (ev.key === "Tab") {
      const dialog = root.querySelector(".modal-dialog");
      const items = getModalFocusables(dialog);
      if (items.length === 0) {
        ev.preventDefault();
        if (dialog) dialog.focus();
        return;
      }
      const first = items[0];
      const last = items[items.length - 1];
      if (ev.shiftKey) {
        if (document.activeElement === first || !dialog.contains(document.activeElement)) {
          ev.preventDefault();
          last.focus();
        }
      } else if (document.activeElement === last || !dialog.contains(document.activeElement)) {
        ev.preventDefault();
        first.focus();
      }
    }
  });

  // Reusable callout & error box
  function callout(tone, title, bodyNodes) {
    return el("div", { className: `callout callout-${tone}`, role: tone === "danger" ? "alert" : "note" },
      title ? el("div", { className: "callout-title", textContent: title }) : null,
      el("div", { className: "callout-body" }, ...(Array.isArray(bodyNodes) ? bodyNodes : [bodyNodes]))
    );
  }

  function errorBox(err, { onRetry = null } = {}) {
    const answer = err && err.answer ? err.answer : (err && typeof err === "object" && (err.reason || err.code) ? err : null);
    const message = answer ? I.formatReason(answer) : I.t("unknown_error");
    const detailParts = [];
    if (answer) {
      if (answer.text) detailParts.push(answer.text);
      const meta = [answer.code, answer.reason].filter(Boolean).join(" / ");
      if (meta) detailParts.push(`[${meta}]`);
    } else if (err && err.message) {
      detailParts.push(String(err.message));
    }

    const detailsNode = detailParts.length
      ? el("details", { className: "error-details" },
          el("summary", { textContent: I.t("action_details") }),
          el("pre", { className: "code-block", textContent: detailParts.join("\n") })
        )
      : null;

    return el("div", { className: "callout callout-danger", role: "alert" },
      el("p", { className: "callout-msg", textContent: message }),
      detailsNode,
      onRetry
        ? el("div", { className: "callout-actions" },
            el("button", { type: "button", className: "btn btn-secondary btn-sm", textContent: I.t("action_retry"), onclick: onRetry })
          )
        : null
    );
  }

  function loadingBlock(label) {
    return el("div", { className: "loading-block", role: "status" },
      el("span", { className: "spinner", "aria-hidden": "true" }),
      el("span", { textContent: label || I.t("loading_section") })
    );
  }

  function emptyState(title, body, actionNode = null) {
    return el("div", { className: "empty-state" },
      el("h3", { className: "empty-title", textContent: title }),
      el("p", { className: "empty-body", textContent: body }),
      actionNode ? el("div", { className: "empty-actions" }, actionNode) : null
    );
  }

  global.MD_CORE = {
    state,
    byId,
    setChildren,
    el,
    svgIcon,
    externalLink,
    pathDisplay,
    shortenPath,
    announce,
    effectiveTheme,
    applyTheme,
    toggleTheme,
    shutdown,
    renderClosedScreen,
    api,
    isJobActive,
    onJob,
    notifyJob,
    ensureJobFollow,
    checkRunningJob,
    toast,
    openModal,
    closeModal,
    requestModalClose,
    callout,
    errorBox,
    loadingBlock,
    emptyState,
  };
})(window);
