"use strict";

(function (global) {
  const I = global.MD_I18N;
  const C = global.MD_CORE;
  const S = global.MD_SETUP;
  const A = global.MD_ADMIN;
  const { byId, el, svgIcon, api, loadingBlock, pathDisplay, errorBox, toast } = C;

  function hasStartupTrouble() {
    return Boolean(C.state.hello && C.state.hello.trouble);
  }

  async function doClosePage() {
    C.state.menuOpen = false;
    try {
      await api("bye");
      C.shutdown("ended_by_user");
    } catch (err) {
      if (!C.state.over && err.answer && err.answer.reason === "job_running") {
        toast(I.t("close_busy"), { tone: "warn" });
      }
    }
  }

  function renderTroubleScreen(main) {
    const trouble = C.state.hello.trouble;
    const affectedFile = trouble && trouble.values && trouble.values.file ? trouble.values.file : null;
    const homeDir = C.state.hello.home || null;

    const card = el("section", { className: "trouble-card", id: "hello-trouble-card", "aria-labelledby": "trouble-heading" },
      el("div", { className: "trouble-icon" }, svgIcon("alert", 28)),
      el("h2", { id: "trouble-heading", className: "closed-title", textContent: I.t("trouble_heading") }),
      errorBox(trouble),
      el("div", { className: "plan-box" },
        el("p", { className: "plan-summary", textContent: I.t("trouble_action_guide") }),
        el("p", { className: "muted-text", textContent: I.t("trouble_remove_guide") }),
        affectedFile
          ? el("div", { className: "kv-row" },
              el("span", { className: "kv-key", textContent: I.t("trouble_file_label") }),
              el("div", { className: "kv-val" }, pathDisplay(affectedFile))
            )
          : null,
        homeDir
          ? el("div", { className: "kv-row" },
              el("span", { className: "kv-key", textContent: I.t("trouble_home_label") }),
              el("div", { className: "kv-val" }, pathDisplay(homeDir))
            )
          : null
      ),
      el("div", { className: "plan-actions" },
        el("button", {
          type: "button",
          className: "btn btn-primary",
          id: "trouble-close-btn",
          textContent: I.t("close_page"),
          onclick: doClosePage,
        })
      )
    );
    main.replaceChildren(card);
  }

  function renderHeader() {
    const skip = byId("skip-link");
    if (skip) skip.textContent = I.t("skip_to_main");

    const brandMark = byId("brand-mark");
    if (brandMark && !brandMark.childElementCount) {
      brandMark.append(svgIcon("brand", 18));
    }

    const modeNav = byId("mode-nav");
    const utilNav = byId("utility-nav");
    if (C.state.over) {
      if (modeNav) modeNav.replaceChildren();
      if (utilNav) utilNav.replaceChildren();
      return;
    }

    if (modeNav) {
      if (hasStartupTrouble()) {
        modeNav.replaceChildren();
      } else {
        modeNav.setAttribute("aria-label", I.t("nav_mode_label"));
        modeNav.replaceChildren(
          el("button", {
            type: "button",
            className: `mode-btn ${C.state.view === "setup" ? "is-active" : ""}`,
            id: "nav-mode-setup",
            "aria-current": C.state.view === "setup" ? "page" : null,
            textContent: I.t("mode_setup"),
            onclick: () => {
              C.state.view = "setup";
              redraw();
            },
          }),
          el("button", {
            type: "button",
            className: `mode-btn ${C.state.view === "admin" ? "is-active" : ""}`,
            id: "nav-mode-admin",
            "aria-current": C.state.view === "admin" ? "page" : null,
            textContent: I.t("mode_admin"),
            onclick: () => {
              C.state.view = "admin";
              redraw();
            },
          })
        );
      }
    }

    if (utilNav) {
      const dark = C.effectiveTheme() === "dark";
      const menuWrap = el("div", { className: `utility-menu ${C.state.menuOpen ? "is-open" : ""}`, id: "utility-menu" },
        el("button", {
          type: "button",
          className: "btn btn-ghost btn-sm",
          id: "nav-lang-btn",
          "aria-label": I.t("lang_switch_aria"),
          textContent: I.t("lang_switch"),
          onclick: () => {
            C.state.menuOpen = false;
            I.setLang(I.getLang() === "ko" ? "en" : "ko");
            redraw();
          },
        }),
        el("button", {
          type: "button",
          className: "btn btn-ghost btn-sm",
          id: "nav-theme-btn",
          "aria-label": I.t(dark ? "theme_switch_to_light" : "theme_switch_to_dark"),
          onclick: () => {
            C.state.menuOpen = false;
            C.toggleTheme();
          },
        }, svgIcon(dark ? "sun" : "moon", 15), el("span", { textContent: I.t(dark ? "theme_light" : "theme_dark") })),
        el("button", {
          type: "button",
          className: "btn btn-secondary btn-sm",
          id: "nav-close-btn",
          title: I.t("close_page_title"),
          textContent: I.t("close_page"),
          onclick: doClosePage,
        })
      );

      const menuToggle = el("button", {
        type: "button",
        className: "icon-btn utility-menu-toggle",
        id: "nav-menu-btn",
        "aria-label": I.t("nav_menu_label"),
        "aria-haspopup": "menu",
        "aria-expanded": C.state.menuOpen ? "true" : "false",
        onclick: (ev) => {
          ev.stopPropagation();
          C.state.menuOpen = !C.state.menuOpen;
          renderHeader();
        },
      }, svgIcon("menu", 18));

      utilNav.replaceChildren(menuToggle, menuWrap);
    }
  }

  document.addEventListener("click", (ev) => {
    if (!C.state.menuOpen) return;
    const util = byId("utility-nav");
    if (util && !util.contains(ev.target)) {
      C.state.menuOpen = false;
      renderHeader();
    }
  });

  async function redraw(headerOnly = false) {
    document.documentElement.lang = I.getLang();
    renderHeader();
    if (headerOnly) return;
    if (C.state.over) {
      C.renderClosedScreen();
      return;
    }
    const main = byId("main");
    if (!main) return;
    if (hasStartupTrouble()) {
      renderTroubleScreen(main);
      return;
    }
    if (C.state.view === "setup") {
      await S.renderSetupView(main, {
        onGoAdmin: () => {
          C.state.view = "admin";
          C.state.adminTab = "overview";
          redraw();
        },
      });
    } else {
      await A.renderAdminView(main, {
        onGoSetup: () => {
          C.state.view = "setup";
          redraw();
        },
      });
    }
  }

  C.state.onRedraw = redraw;

  async function boot() {
    I.setLang(I.getLang());
    C.applyTheme(C.state.theme);
    const main = byId("main");
    if (main) main.replaceChildren(loadingBlock(I.t("loading_app")));
    try {
      const hello = await api("hello");
      C.state.hello = hello;
      C.state.view = hello.view || "admin";
      C.state.idleSeconds = hello.idle_seconds || 900;
      if (!hello.trouble) {
        await C.checkRunningJob();
      }
      await redraw();
    } catch (_) {
      // api() already rendered the closed screen
    }
  }

  boot();
})(window);
