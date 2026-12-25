"use strict";

(function (global) {
  const I = global.MD_I18N;
  const C = global.MD_CORE;
  const { el, setChildren, svgIcon, api, errorBox, callout, loadingBlock, externalLink, pathDisplay, toast, ensureJobFollow, isJobActive } = C;

  const STEP_ORDER = ["database", "tools", "model", "checker", "backups", "try"];

  function statusBadge(state, { isActive = false, stepName = "" } = {}) {
    if (state === "open") {
      if (!isActive) return null;
      return el("span", { className: "badge badge-accent", textContent: I.t("status_current_step") });
    }
    if (state === "skipped") {
      const srKey = stepName === "checker" ? "status_skipped_checker_sr" : "status_skipped_sr";
      return el("span", { className: "badge badge-skipped", "aria-label": I.t(srKey), textContent: I.t("status_skipped") });
    }
    const map = {
      done: { cls: "badge-success", key: "status_done" },
      failed: { cls: "badge-danger", key: "status_failed" },
      running: { cls: "badge-accent", key: "status_running" },
    };
    const info = map[state];
    if (!info) return null;
    return el("span", { className: `badge ${info.cls}`, textContent: I.t(info.key) });
  }

  // ------------------------------------------------------------------ Step 1: Database
  function renderDatabasePanel({ mode = "setup", onDone = null } = {}) {
    const wrap = el("div", { className: "panel-stack", id: "panel-database" });
    const planSlot = el("div", { className: "plan-slot" });
    const errSlot = el("div", { className: "error-slot" });
    const pathInput = el("input", {
      type: "text",
      id: "db-path-input",
      name: "path",
      className: "input mono",
      autocomplete: "off",
      spellcheck: false,
    });
    const storageList = el("div", { className: "storage-grid", role: "radiogroup", "aria-label": I.t("db_storage_type") });

    let currentPlan = null;
    let editingPath = false;
    let busy = false;

    function renderStorages(storages) {
      storageList.replaceChildren();
      for (const s of storages || [{ id: "personal", available: true }, { id: "team", available: false, reason: "not_built_yet" }]) {
        const isTeam = s.id === "team";
        const card = el("div", {
          className: `storage-option ${s.available ? "is-selected" : "is-disabled"}`,
          role: "radio",
          "aria-checked": s.available ? "true" : "false",
          "aria-disabled": s.available ? "false" : "true",
        },
          el("div", { className: "storage-option-head" },
            el("span", { className: "storage-option-title", textContent: I.t(isTeam ? "db_team_title" : "db_personal_title") }),
            !s.available ? el("span", { className: "badge badge-neutral", textContent: I.t("db_team_badge") }) : el("span", { className: "badge badge-success", textContent: I.t("edition_personal") })
          ),
          el("p", {
            className: "storage-option-desc",
            textContent: isTeam ? I.formatReason(s.reason || "not_built_yet") : I.t("db_personal_desc"),
          })
        );
        storageList.append(card);
      }
    }

    const pathFieldErr = el("p", { id: "db-path-error", className: "field-error", role: "alert", hidden: true });
    const pathForm = el("div", { className: "field-group", hidden: true },
      el("label", { className: "field-label", for: "db-path-input", textContent: I.t("db_path_label") }),
      el("div", { className: "input-row" },
        pathInput,
        el("button", {
          type: "button",
          className: "btn btn-secondary",
          id: "db-check-path-btn",
          textContent: I.t("db_check_path"),
          onclick: () => loadPlan(pathInput.value.trim() || null),
        })
      ),
      pathFieldErr,
      el("p", { className: "field-help", textContent: I.t("db_path_help") })
    );

    function setPathFieldError(msg) {
      if (msg) {
        pathFieldErr.textContent = msg;
        pathFieldErr.hidden = false;
        pathInput.classList.add("is-invalid");
        pathInput.setAttribute("aria-invalid", "true");
        pathInput.setAttribute("aria-describedby", "db-path-error");
      } else {
        pathFieldErr.textContent = "";
        pathFieldErr.hidden = true;
        pathInput.classList.remove("is-invalid");
        pathInput.removeAttribute("aria-invalid");
        pathInput.removeAttribute("aria-describedby");
      }
    }

    pathInput.addEventListener("input", () => setPathFieldError(""));

    function renderPlan(plan) {
      currentPlan = plan;
      renderStorages(plan.storages);
      pathInput.value = plan.path;
      pathForm.hidden = !editingPath;

      const isCurrentInSettings = mode === "settings" && plan.state === "current";
      const stateText = plan.state === "new" ? I.t("db_state_new")
        : plan.state === "there" ? I.t("db_state_there")
        : I.t("db_state_current");

      const resetBtn = editingPath && plan.usual && plan.path !== plan.usual
        ? el("button", {
            type: "button",
            className: "btn btn-ghost btn-sm",
            textContent: I.t("db_use_default"),
            onclick: () => {
              pathInput.value = plan.usual;
              loadPlan(plan.usual);
            },
          })
        : null;

      const actions = el("div", { className: "plan-actions" });
      if (!isCurrentInSettings) {
        actions.append(el("button", {
          type: "button",
          className: "btn btn-primary",
          id: "db-apply-btn",
          textContent: plan.state === "current" && mode === "setup" ? I.t("db_keep_cta") : I.t("db_apply_cta"),
          onclick: () => applyDatabase(),
        }));
      }

      if (!editingPath) {
        actions.append(el("button", {
          type: "button",
          className: "btn btn-secondary btn-sm",
          id: "db-edit-btn",
          textContent: I.t("db_change_location"),
          onclick: () => {
            editingPath = true;
            renderPlan(currentPlan);
            pathInput.focus();
          },
        }));
      } else {
        actions.append(el("button", {
          type: "button",
          className: "btn btn-ghost btn-sm",
          textContent: I.t("action_cancel"),
          onclick: () => {
            editingPath = false;
            loadPlan(null);
          },
        }));
      }

      planSlot.replaceChildren(
        el("div", { className: "plan-box" },
          el("div", { className: "plan-box-head" },
            el("div", { className: "memory-badges" },
              el("strong", { textContent: isCurrentInSettings ? I.t("db_path_label") : I.t("db_plan_title") }),
              isCurrentInSettings ? el("span", { className: "badge badge-success", textContent: I.t("db_in_use_badge") }) : null
            ),
            resetBtn
          ),
          el("p", { className: "plan-summary", textContent: stateText }),
          el("div", { className: "kv-row" },
            el("span", { className: "kv-key", textContent: I.t("db_path_label") }),
            el("div", { className: "kv-val" }, pathDisplay(plan.path))
          ),
          plan.leaves ? callout("warn", null, I.t("db_leaves_warning", { leaves: plan.leaves })) : null,
          plan.warning ? callout("warn", null, I.formatReason(plan.warning)) : null,
          actions
        )
      );
    }

    function handlePathError(err, retryFn) {
      if (C.state.over) return;
      if (err && err.answer && err.answer.reason === "argument_wrong" && err.answer.values && err.answer.values.argument === "path") {
        editingPath = true;
        pathForm.hidden = false;
        setPathFieldError(I.t("db_path_invalid"));
        errSlot.replaceChildren();
        pathInput.focus();
        return;
      }
      setPathFieldError("");
      errSlot.replaceChildren(errorBox(err, { onRetry: retryFn }));
    }

    async function loadPlan(pathArg, { keepError = false } = {}) {
      if (!keepError) errSlot.replaceChildren();
      setPathFieldError("");
      planSlot.replaceChildren(loadingBlock());
      try {
        const args = pathArg ? { path: pathArg } : {};
        const plan = await api("database.plan", args);
        renderPlan(plan);
      } catch (err) {
        planSlot.replaceChildren();
        handlePathError(err, () => loadPlan(pathArg));
      }
    }

    async function applyDatabase() {
      if (!currentPlan || busy) return;
      busy = true;
      errSlot.replaceChildren();
      setPathFieldError("");
      const btn = wrap.querySelector("#db-apply-btn");
      if (btn) btn.disabled = true;
      try {
        const res = await api("database.use", { path: currentPlan.path, approval: currentPlan.approval });
        editingPath = false;
        toast(I.t("db_saved_toast", { notes: res.notes, trashed: res.trashed }), { tone: "success" });
        if (onDone) await onDone(res);
        else await loadPlan(res.path);
      } catch (err) {
        if (C.state.over) return;
        if (err.answer && err.answer.code === "changed") {
          errSlot.replaceChildren(callout("warn", null, I.t("plan_changed_notice")));
          await loadPlan(pathInput.value.trim() || null, { keepError: true });
        } else {
          handlePathError(err, () => loadPlan(pathInput.value.trim() || null));
        }
      } finally {
        busy = false;
        if (btn && btn.isConnected) btn.disabled = false;
      }
    }

    pathInput.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") {
        ev.preventDefault();
        loadPlan(pathInput.value.trim() || null);
      }
    });

    wrap.append(
      el("div", { className: "field-group" },
        el("div", { className: "field-label", textContent: I.t("db_storage_type") }),
        storageList
      ),
      pathForm,
      errSlot,
      planSlot
    );

    loadPlan(null);
    return wrap;
  }

  // ------------------------------------------------------------------ Step 2: AI Tools & Notes
  function renderToolsPanel({ mode = "setup", onToolsChanged = null } = {}) {
    const wrap = el("div", { className: "panel-stack", id: "panel-tools" });
    const noticeSlot = el("div", { className: "notice-slot" });
    const listSlot = el("div", { className: "tools-list" });
    let lastRestartTool = null;

    function toolStateInfo(st) {
      const map = {
        ours: { cls: "badge-success", key: "tools_state_ours" },
        none: { cls: "badge-neutral", key: "tools_state_none" },
        old: { cls: "badge-warn", key: "tools_state_old" },
        taken: { cls: "badge-warn", key: "tools_state_taken" },
        unreadable: { cls: "badge-danger", key: "tools_state_unreadable" },
      };
      return map[st] || map.none;
    }

    function noteStateInfo(st) {
      const map = {
        on: { cls: "badge-success", key: "tools_note_state_on" },
        off: { cls: "badge-neutral", key: "tools_note_state_off" },
        old: { cls: "badge-warn", key: "tools_note_state_old" },
        unreadable: { cls: "badge-danger", key: "tools_note_state_unreadable" },
      };
      return map[st] || map.off;
    }

    function renderToolCard(tool) {
      const st = toolStateInfo(tool.state);
      const card = el("article", { className: "tool-card", dataset: { toolId: tool.id } });
      const planSlot = el("div", { className: "plan-slot" });
      const notePlanSlot = el("div", { className: "plan-slot" });
      const errSlot = el("div", { className: "error-slot" });

      async function previewTool(on, replace = false, { keepError = false } = {}) {
        if (!keepError) errSlot.replaceChildren();
        notePlanSlot.replaceChildren();
        planSlot.replaceChildren(loadingBlock());
        try {
          const p = await api("tool.plan", { tool: tool.id, on, replace });
          showToolPlan(p, on, replace);
        } catch (err) {
          planSlot.replaceChildren();
          if (!C.state.over) errSlot.replaceChildren(errorBox(err));
        }
      }

      function showToolPlan(p, on, replace) {
        const box = el("div", { className: `plan-box ${replace || !on ? "plan-box-caution" : ""}` });
        const summaryKey = p.action === "add" ? "tools_plan_add"
          : p.action === "replace" ? "tools_plan_replace"
          : p.action === "remove" ? "tools_plan_remove"
          : (p.reason === "taken" || p.reason === "edited") ? "tools_plan_needs_replace"
          : "tools_plan_nothing";

        box.append(el("p", { className: "plan-summary", textContent: I.t(summaryKey) }));

        if (p.action === "nothing" && p.reason) {
          box.append(callout("warn", null, I.t(`tool_nothing_${p.reason}`)));
        }
        if (p.file) {
          box.append(el("div", { className: "kv-row" },
            el("span", { className: "kv-key", textContent: I.t("tools_file_label") }),
            el("div", { className: "kv-val" }, pathDisplay(p.file))
          ));
        }
        if (p.command) {
          box.append(el("div", { className: "kv-row" },
            el("span", { className: "kv-key", textContent: I.t("tools_plan_command") }),
            el("code", { className: "kv-val mono-wrap", textContent: p.command })
          ));
        }
        if (p.registered && (p.action === "replace" || p.reason === "taken" || p.reason === "edited")) {
          box.append(callout("warn", null, [
            el("p", { textContent: I.t("tools_plan_replace_warn", { registered: p.registered }) }),
            p.added && p.added.length ? el("p", { textContent: I.t("tools_plan_added_warn", { added: p.added.join(", ") }) }) : null,
          ]));
        }
        if (p.note && p.note.action === "remove") {
          box.append(el("p", { className: "muted-text", textContent: I.t("tools_plan_note_also_removed") }));
        }
        if (p.undo && p.action !== "nothing") {
          box.append(el("div", { className: "kv-row" },
            el("span", { className: "kv-key", textContent: I.t("tools_plan_undo") }),
            el("div", { className: "kv-val" },
              el("span", { className: "muted-text", textContent: I.t("tools_plan_undo_hint") + " " }),
              el("code", { className: "mono-inline", textContent: p.undo })
            )
          ));
        }
        if (p.by_hand) {
          box.append(el("div", { className: "kv-row" },
            el("span", { className: "kv-key", textContent: I.t("tools_plan_by_hand") }),
            el("code", { className: "kv-val mono-wrap", textContent: p.by_hand })
          ));
        }

        const actions = el("div", { className: "plan-actions" });
        if (p.action !== "nothing") {
          const confirmKey = p.action === "remove" ? "tools_plan_confirm_remove"
            : p.action === "replace" ? "tools_plan_confirm_replace"
            : "tools_plan_confirm_add";
          actions.append(el("button", {
            type: "button",
            className: `btn ${p.action === "remove" || p.action === "replace" ? "btn-danger" : "btn-primary"}`,
            dataset: { action: "tool-confirm", toolId: tool.id },
            textContent: I.t(confirmKey),
            onclick: () => executeTool(on, replace, p.approval),
          }));
        } else if (on && (p.reason === "taken" || p.reason === "edited") && !replace) {
          actions.append(el("button", {
            type: "button",
            className: "btn btn-secondary",
            dataset: { action: "tool-ask-replace", toolId: tool.id },
            textContent: I.t("tools_plan_ask_replace"),
            onclick: () => previewTool(true, true),
          }));
        }
        actions.append(el("button", {
          type: "button",
          className: "btn btn-ghost",
          textContent: I.t("action_cancel"),
          onclick: () => planSlot.replaceChildren(),
        }));
        box.append(actions);
        planSlot.replaceChildren(box);
      }

      async function executeTool(on, replace, approval) {
        errSlot.replaceChildren();
        planSlot.replaceChildren(loadingBlock());
        try {
          const updated = await api("tool.do", { tool: tool.id, on, replace, approval });
          lastRestartTool = on ? tool.name : null;
          renderToolsData(updated);
          if (onToolsChanged) await onToolsChanged(updated);
        } catch (err) {
          planSlot.replaceChildren();
          if (C.state.over) return;
          if (err.answer && err.answer.code === "changed") {
            errSlot.replaceChildren(callout("warn", null, I.t("plan_changed_notice")));
            await previewTool(on, replace, { keepError: true });
          } else {
            errSlot.replaceChildren(errorBox(err, { onRetry: () => previewTool(on, replace) }));
          }
        }
      }

      async function previewNote(on, decisions, { keepError = false } = {}) {
        if (!keepError) errSlot.replaceChildren();
        planSlot.replaceChildren();
        notePlanSlot.replaceChildren(loadingBlock());
        try {
          const args = { tool: tool.id, on };
          if (decisions !== undefined) args.decisions = decisions;
          const p = await api("note.plan", args);
          showNotePlan(p, on, decisions);
        } catch (err) {
          notePlanSlot.replaceChildren();
          if (!C.state.over) errSlot.replaceChildren(errorBox(err));
        }
      }

      function showNotePlan(p, on, decisions) {
        const box = el("div", { className: "plan-box" });
        const summaryKey = p.action === "add" ? "tools_note_plan_add"
          : p.action === "remove" ? "tools_note_plan_remove"
          : "tools_plan_nothing";
        box.append(el("p", { className: "plan-summary", textContent: I.t(summaryKey) }));
        if (p.action === "nothing" && p.reason) {
          box.append(callout("info", null, I.t(`note_nothing_${p.reason}`)));
        }
        if (p.file) {
          box.append(el("div", { className: "kv-row" },
            el("span", { className: "kv-key", textContent: I.t("tools_file_label") }),
            el("div", { className: "kv-val" }, pathDisplay(p.file))
          ));
        }
        if (p.decisions && p.sends) {
          box.append(callout("warn", null, I.t("tools_note_decisions_warn", { newest: p.sends.newest, characters: p.sends.characters })));
        }
        if (p.to_trust) {
          box.append(callout("info", null, I.t("tools_note_codex_trust")));
        }
        const actions = el("div", { className: "plan-actions" });
        if (p.action !== "nothing") {
          actions.append(el("button", {
            type: "button",
            className: "btn btn-primary btn-sm",
            textContent: I.t(on ? "tools_note_confirm_on" : "tools_note_confirm_off"),
            onclick: () => executeNote(on, decisions, p.approval),
          }));
        }
        actions.append(el("button", {
          type: "button",
          className: "btn btn-ghost btn-sm",
          textContent: I.t("action_cancel"),
          onclick: () => notePlanSlot.replaceChildren(),
        }));
        box.append(actions);
        notePlanSlot.replaceChildren(box);
      }

      async function executeNote(on, decisions, approval) {
        errSlot.replaceChildren();
        notePlanSlot.replaceChildren(loadingBlock());
        try {
          const args = { tool: tool.id, on, approval };
          if (decisions !== undefined) args.decisions = decisions;
          const updated = await api("note.do", args);
          renderToolsData(updated);
          if (onToolsChanged) await onToolsChanged(updated);
        } catch (err) {
          notePlanSlot.replaceChildren();
          if (C.state.over) return;
          if (err.answer && err.answer.code === "changed") {
            errSlot.replaceChildren(callout("warn", null, I.t("plan_changed_notice")));
            await previewNote(on, decisions, { keepError: true });
          } else {
            errSlot.replaceChildren(errorBox(err, { onRetry: () => previewNote(on, decisions) }));
          }
        }
      }

      const headBtns = el("div", { className: "tool-card-actions" });
      if (tool.state === "none") {
        headBtns.append(el("button", {
          type: "button",
          className: "btn btn-primary btn-sm",
          dataset: { action: "tool-connect", toolId: tool.id },
          textContent: I.t("tools_connect_btn"),
          onclick: () => previewTool(true, false),
        }));
      } else if (tool.state === "old") {
        headBtns.append(
          el("button", {
            type: "button",
            className: "btn btn-primary btn-sm",
            dataset: { action: "tool-connect", toolId: tool.id },
            textContent: I.t("tools_reconnect_btn"),
            onclick: () => previewTool(true, false),
          }),
          el("button", {
            type: "button",
            className: "btn btn-ghost btn-sm",
            dataset: { action: "tool-disconnect", toolId: tool.id },
            textContent: I.t("tools_disconnect_btn"),
            onclick: () => previewTool(false, false),
          })
        );
      } else if (tool.state === "ours") {
        headBtns.append(el("button", {
          type: "button",
          className: "btn btn-ghost btn-sm",
          dataset: { action: "tool-disconnect", toolId: tool.id },
          textContent: I.t("tools_disconnect_btn"),
          onclick: () => previewTool(false, false),
        }));
      } else if (tool.state === "taken") {
        headBtns.append(el("button", {
          type: "button",
          className: "btn btn-secondary btn-sm",
          dataset: { action: "tool-connect", toolId: tool.id },
          textContent: I.t("tools_replace_btn"),
          onclick: () => previewTool(true, false),
        }));
      }

      card.append(
        el("div", { className: "tool-card-head" },
          el("div", { className: "tool-card-title-row" },
            el("h3", { className: "tool-name", textContent: tool.name }),
            el("span", { className: `badge ${st.cls}`, textContent: I.t(st.key) })
          ),
          headBtns
        ),
        el("div", { className: "tool-meta" },
          el("div", { className: "kv-row" },
            el("span", { className: "kv-key", textContent: I.t("tools_file_label") }),
            el("div", { className: "kv-val" }, pathDisplay(tool.file))
          ),
          tool.registered
            ? el("div", { className: "kv-row" },
                el("span", { className: "kv-key", textContent: I.t("tools_registered_label") }),
                el("code", { className: "kv-val mono-wrap", textContent: tool.registered })
              )
            : null,
          tool.added && tool.added.length
            ? el("div", { className: "kv-row" },
                el("span", { className: "kv-key", textContent: I.t("tools_added_label") }),
                el("span", { className: "kv-val", textContent: tool.added.join(", ") })
              )
            : null,
          tool.others && tool.others.length
            ? el("div", { className: "kv-row" },
                el("span", { className: "kv-key", textContent: I.t("tools_others_label") }),
                el("span", { className: "kv-val", textContent: tool.others.join(", ") })
              )
            : null
        ),
        errSlot,
        planSlot
      );

      // Session-start note sub-panel (only relevant when connected or already on)
      if (tool.state === "ours" || tool.state === "old" || tool.note === "on" || tool.note === "old") {
        const nst = noteStateInfo(tool.note);
        const noteBtns = el("div", { className: "tool-note-actions" });
        if (tool.note === "off" || tool.note === "old") {
          noteBtns.append(el("button", {
            type: "button",
            className: "btn btn-secondary btn-sm",
            textContent: I.t("tools_note_turn_on"),
            onclick: () => previewNote(true, false),
          }));
        }
        if (tool.note === "on" || tool.note === "old") {
          noteBtns.append(el("button", {
            type: "button",
            className: "btn btn-ghost btn-sm",
            textContent: I.t("tools_note_turn_off"),
            onclick: () => previewNote(false, false),
          }));
          noteBtns.append(el("button", {
            type: "button",
            className: "btn btn-ghost btn-sm",
            textContent: I.t(tool.decisions ? "tools_note_decisions_btn_off" : "tools_note_decisions_btn_on"),
            onclick: () => previewNote(true, !tool.decisions),
          }));
        }

        card.append(
          el("div", { className: "tool-note-box" },
            el("div", { className: "tool-note-head" },
              el("div", {},
                el("div", { className: "tool-note-title-row" },
                  el("strong", { textContent: I.t("tools_note_section") }),
                  el("span", { className: `badge ${nst.cls}`, textContent: I.t(nst.key) }),
                  tool.note === "on"
                    ? el("span", { className: "badge badge-neutral", textContent: I.t(tool.decisions ? "tools_note_decisions_on" : "tools_note_decisions_off") })
                    : null
                ),
                el("p", { className: "muted-text", textContent: I.t("tools_note_desc") })
              ),
              noteBtns
            ),
            tool.other_note ? el("p", { className: "muted-text", textContent: I.t("tools_note_other_warn") }) : null,
            notePlanSlot
          )
        );
      }

      return card;
    }

    function renderToolsData(data) {
      noticeSlot.replaceChildren();
      if (data.put_back) {
        noticeSlot.append(callout("info", null, I.t("tools_put_back_notice", { tool: data.put_back })));
      }
      if (data.trouble) {
        noticeSlot.append(errorBox(data.trouble));
      }
      if (lastRestartTool) {
        noticeSlot.append(callout("success", null, I.t("tools_restart_notice")));
      }

      listSlot.replaceChildren();
      if (!data.tools || data.tools.length === 0) {
        listSlot.append(callout("info", I.t("tools_no_tools_title"), I.t("tools_no_tools_body")));
      } else {
        for (const tool of data.tools) {
          listSlot.append(renderToolCard(tool));
        }
      }

      if (data.missing && data.missing.length > 0) {
        listSlot.append(
          el("div", { className: "missing-tools-box" },
            el("div", { className: "missing-tools-title", textContent: I.t("tools_missing_title") }),
            el("p", { className: "muted-text", textContent: I.t("tools_missing_desc") }),
            el("div", { className: "chip-row" },
              ...data.missing.map((m) => el("span", { className: "chip", textContent: m.name }))
            )
          )
        );
      }
    }

    async function load() {
      listSlot.replaceChildren(loadingBlock());
      try {
        const data = await api("tools");
        renderToolsData(data);
        if (onToolsChanged) await onToolsChanged(data);
      } catch (err) {
        listSlot.replaceChildren();
        if (!C.state.over) noticeSlot.replaceChildren(errorBox(err, { onRetry: load }));
      }
    }

    wrap.append(noticeSlot, listSlot);
    load();
    return wrap;
  }

  // ------------------------------------------------------------------ Step 3: Local Model
  function renderModelPanel({ mode = "setup", onDone = null, onStatusChange = null } = {}) {
    const wrap = el("div", { className: "panel-stack", id: "panel-model" });
    const errSlot = el("div", { className: "error-slot" });
    const bodySlot = el("div", { className: "model-slot" });
    let wantSecond = null;
    let currentPlan = null;
    let unsub = null;

    function renderJobProgress(job) {
      const done = job.progress ? job.progress.done : 0;
      const all = job.progress ? job.progress.all : 0;
      const pct = all > 0 ? Math.min(100, Math.round((done / all) * 100)) : 0;
      const fill = el("div", { className: "progress-fill" });
      fill.style.width = `${pct}%`;

      const statusText = job.state === "cancelling"
        ? I.t("model_cancelling")
        : (all > 0 && done >= all)
          ? I.t("model_verifying")
          : `${I.formatBytes(done)} / ${all > 0 ? I.formatBytes(all) : "…"} (${pct}%)`;

      const cancelBtn = job.can_cancel && job.state === "running"
        ? el("button", {
            type: "button",
            className: "btn btn-secondary",
            id: "model-cancel-btn",
            textContent: I.t("model_cancel_cta"),
            onclick: async () => {
              cancelBtn.disabled = true;
              try {
                const res = await api("job.cancel", { id: job.id });
                if (res.job) C.notifyJob(res.job);
              } catch (err) {
                if (!C.state.over) errSlot.replaceChildren(errorBox(err));
              }
            },
          })
        : null;

      bodySlot.replaceChildren(
        el("div", { className: "plan-box" },
          el("div", { className: "progress-header" },
            el("strong", { textContent: I.t("model_progress_label") }),
            el("span", { className: "mono-inline", textContent: `${pct}%` })
          ),
          el("div", {
            className: "progress-track",
            role: "progressbar",
            "aria-label": I.t("model_progress_label"),
            "aria-valuemin": "0",
            "aria-valuemax": "100",
            "aria-valuenow": String(pct),
          }, fill),
          el("p", { className: "muted-text", role: "status", "aria-live": "polite", textContent: statusText }),
          cancelBtn ? el("div", { className: "plan-actions" }, cancelBtn) : null
        )
      );
    }

    function renderPlan(plan) {
      currentPlan = plan;
      const alreadyDone = !plan.files || plan.files.length === 0;
      const isResume = !alreadyDone && plan.bytes < plan.all_bytes;
      const downloadedSoFar = Math.max(0, plan.all_bytes - plan.bytes);

      const secondCheck = el("input", {
        type: "checkbox",
        id: "model-second-check",
        checked: Boolean(plan.second),
        onchange: () => {
          wantSecond = secondCheck.checked;
          loadPlan();
        },
      });

      const advanced = el("details", { className: "subtle-details" },
        el("summary", { textContent: I.t("model_second_toggle") }),
        el("div", { className: "subtle-details-body" },
          el("label", { className: "check-label" },
            secondCheck,
            el("span", { textContent: I.t("model_second_toggle") })
          ),
          el("p", { className: "muted-text", textContent: I.t("model_second_desc") })
        )
      );

      if (alreadyDone) {
        bodySlot.replaceChildren(
          callout("success", I.t("model_already_ready"), [
            plan.there && plan.there.length
              ? el("div", { className: "kv-row" },
                  el("span", { className: "kv-key", textContent: I.t("model_installed_list") }),
                  el("span", { className: "kv-val", textContent: plan.there.join(", ") })
                )
              : null,
            el("div", { className: "kv-row" },
              el("span", { className: "kv-key", textContent: I.t("model_folder_label") }),
              el("div", { className: "kv-val" }, pathDisplay(plan.folder))
            ),
          ]),
          advanced
        );
        return;
      }

      const licensesText = (plan.models || []).map((m) => `${m.name} (${m.license})`).join(", ");
      const sizeText = isResume
        ? I.t("model_resume_info", { done: I.formatBytes(downloadedSoFar), left: I.formatBytes(plan.bytes), total: I.formatBytes(plan.all_bytes) })
        : I.formatBytes(plan.all_bytes);

      const ctaLabel = isResume ? I.t("model_resume_cta") : I.t("model_download_cta");

      bodySlot.replaceChildren(
        el("div", { className: "plan-box" },
          el("strong", { textContent: I.t("model_plan_title") }),
          el("div", { className: "kv-list" },
            el("div", { className: "kv-row" },
              el("span", { className: "kv-key", textContent: I.t("model_size_label") }),
              el("span", { className: "kv-val", textContent: sizeText })
            ),
            el("div", { className: "kv-row" },
              el("span", { className: "kv-key", textContent: I.t("model_license_label") }),
              el("span", { className: "kv-val", textContent: licensesText })
            ),
            el("div", { className: "kv-row" },
              el("span", { className: "kv-key", textContent: I.t("model_source_label") }),
              el("code", { className: "kv-val mono-wrap", textContent: plan.from })
            ),
            el("div", { className: "kv-row" },
              el("span", { className: "kv-key", textContent: I.t("model_folder_label") }),
              el("div", { className: "kv-val" }, pathDisplay(plan.folder))
            )
          ),
          el("p", { className: "muted-text", textContent: I.t("model_privacy_note") }),
          el("div", { className: "plan-actions" },
            el("button", {
              type: "button",
              className: "btn btn-primary",
              id: "model-download-btn",
              textContent: ctaLabel,
              onclick: () => startDownload(),
            })
          )
        ),
        advanced
      );
    }

    async function loadPlan({ keepError = false } = {}) {
      if (!keepError) errSlot.replaceChildren();
      if (isJobActive(C.state.activeJob) && C.state.activeJob.kind === "model") {
        renderJobProgress(C.state.activeJob);
        return;
      }
      bodySlot.replaceChildren(loadingBlock());
      try {
        const args = wantSecond === null ? {} : { second: wantSecond };
        const plan = await api("model.plan", args);
        renderPlan(plan);
      } catch (err) {
        bodySlot.replaceChildren();
        if (!C.state.over) errSlot.replaceChildren(errorBox(err, { onRetry: () => loadPlan() }));
      }
    }

    async function startDownload() {
      if (!currentPlan) return;
      errSlot.replaceChildren();
      try {
        const args = { approval: currentPlan.approval };
        if (wantSecond !== null) args.second = wantSecond;
        const res = await api("model.get", args);
        if (res.job) {
          renderJobProgress(res.job);
          ensureJobFollow(res.job);
        }
      } catch (err) {
        if (C.state.over) return;
        if (err.answer && err.answer.code === "changed") {
          errSlot.replaceChildren(callout("warn", null, I.t("plan_changed_notice")));
          await loadPlan({ keepError: true });
        } else {
          errSlot.replaceChildren(errorBox(err, { onRetry: () => loadPlan() }));
        }
      }
    }

    unsub = C.onJob((job) => {
      if (!wrap.isConnected) {
        if (unsub) unsub();
        return;
      }
      if (!job || job.kind !== "model") return;
      if (isJobActive(job)) {
        errSlot.replaceChildren();
        renderJobProgress(job);
      } else if (job.state === "done") {
        toast(I.t("model_done_toast"), { tone: "success" });
        loadPlan();
        if (onDone) onDone(job.result);
      } else if (job.state === "cancelled") {
        errSlot.replaceChildren(callout("info", null, I.t("model_cancelled_notice")));
        loadPlan({ keepError: true });
      } else if (job.state === "failed") {
        errSlot.replaceChildren(errorBox(job.error));
        loadPlan({ keepError: true });
        if (onStatusChange) onStatusChange();
      }
    });

    wrap.append(errSlot, bodySlot);
    loadPlan();
    return wrap;
  }

  // ------------------------------------------------------------------ Step 4: External Checker
  function renderCheckerPanel({ mode = "setup", onDone = null, onStateKnown = null } = {}) {
    const wrap = el("div", { className: "panel-stack", id: "panel-checker" });
    const errSlot = el("div", { className: "error-slot" });
    const bodySlot = el("div", { className: "checker-slot" });
    let showEnableForm = false;
    let customUrl = "";
    let customModel = "";
    let advancedOpen = false;
    let draftKey = ""; // kept only in memory across plan refreshes, never persisted or rendered as text
    let savingChecker = false;
    let currentOnPlan = null;
    let currentOffPlan = null;

    function buildDisclosure(plan, isOn) {
      const box = el("div", { className: "disclosure-box" },
        el("strong", { textContent: I.t(isOn ? "checker_disclosure_title_on" : "checker_disclosure_title") }),
        el("div", { className: "disclosure-item" },
          el("div", { className: "disclosure-label", textContent: I.t("checker_sends_title") }),
          el("p", {
            textContent: I.t("checker_sends_body", {
              pieces: plan.sends.pieces,
              pieces_at_most: plan.sends.pieces_at_most,
              name: plan.service.name,
              host: plan.service.host,
              surroundings: plan.sends.memories_with_surroundings,
              chars: plan.sends.characters_of_one,
            }),
          })
        )
      );
      if (plan.cost) {
        const links = el("div", { className: "inline-links" });
        if (plan.cost.look) links.append(externalLink(plan.cost.look, I.t("checker_cost_link")));
        if (plan.keys_at) links.append(externalLink(plan.keys_at, I.t("checker_keys_link")));
        box.append(
          el("div", { className: "disclosure-item" },
            el("div", { className: "disclosure-label", textContent: I.t("checker_cost_title") }),
            el("p", {
              textContent: I.t("checker_cost_body", {
                tokens: plan.cost.tokens.toLocaleString(),
                searches: plan.cost.searches.toLocaleString(),
                dollars: plan.cost.dollars,
                later: plan.cost.later,
                dollars_later: plan.cost.dollars_later,
              }),
            }),
            links.childElementCount ? links : null
          )
        );
      }
      return box;
    }

    function render(plan) {
      currentOnPlan = plan;
      const isOn = Boolean(plan.now);
      if (onStateKnown) onStateKnown(isOn);
      bodySlot.replaceChildren();

      // Current status summary
      bodySlot.append(
        el("div", { className: "status-strip" },
          el("span", { className: `badge ${isOn ? "badge-accent" : "badge-neutral"}`, textContent: I.t(isOn ? "checker_current_on" : "checker_off_default_badge") }),
          isOn
            ? el("div", { className: "kv-list" },
                el("div", { className: "kv-row" },
                  el("span", { className: "kv-key", textContent: I.t("checker_service_label") }),
                  el("span", { className: "kv-val", textContent: `${plan.now.name} (${plan.now.host})` })
                ),
                el("div", { className: "kv-row" },
                  el("span", { className: "kv-key", textContent: I.t("checker_model_label") }),
                  el("code", { className: "kv-val mono-inline", textContent: plan.now.model })
                ),
                el("div", { className: "kv-row" },
                  el("span", { className: "kv-key", textContent: I.t("checker_key_label") }),
                  el("span", { className: "kv-val", textContent: I.t(plan.now.ready ? "checker_key_status_ready" : "checker_key_status_missing") })
                )
              )
            : null
        )
      );

      // Always show transparent disclosure
      bodySlot.append(buildDisclosure(plan, isOn));

      // Turn-off preview slot (when currently ON)
      const offSlot = el("div", { className: "plan-slot" });
      if (isOn) {
        const turnOffBtn = el("button", {
          type: "button",
          className: "btn btn-secondary",
          textContent: I.t("checker_turn_off_btn"),
          onclick: async () => {
            errSlot.replaceChildren();
            offSlot.replaceChildren(loadingBlock());
            try {
              const offPlan = await api("checker.plan", { on: false });
              currentOffPlan = offPlan;
              offSlot.replaceChildren(
                el("div", { className: "plan-box plan-box-caution" },
                  el("p", { className: "plan-summary", textContent: I.t("checker_off_plan_note") }),
                  el("div", { className: "plan-actions" },
                    el("button", {
                      type: "button",
                      className: "btn btn-danger",
                      textContent: I.t("checker_confirm_off_btn"),
                      onclick: async () => {
                        if (savingChecker) return;
                        savingChecker = true;
                        errSlot.replaceChildren();
                        try {
                          await api("checker.set", { on: false, approval: currentOffPlan.approval });
                          showEnableForm = false;
                          draftKey = "";
                          toast(I.t("checker_saved_off_toast"), { tone: "success" });
                          await load();
                          if (onDone) await onDone({ on: false });
                        } catch (err) {
                          if (C.state.over) return;
                          if (err.answer && err.answer.code === "changed") {
                            errSlot.replaceChildren(callout("warn", null, I.t("plan_changed_notice")));
                            offSlot.replaceChildren();
                          } else {
                            errSlot.replaceChildren(errorBox(err));
                          }
                        } finally {
                          savingChecker = false;
                        }
                      },
                    }),
                    el("button", {
                      type: "button",
                      className: "btn btn-ghost",
                      textContent: I.t("action_cancel"),
                      onclick: () => offSlot.replaceChildren(),
                    })
                  )
                )
              );
            } catch (err) {
              offSlot.replaceChildren();
              if (!C.state.over) errSlot.replaceChildren(errorBox(err));
            }
          },
        });
        bodySlot.append(el("div", { className: "action-row" }, turnOffBtn), offSlot);
      }

      // Opt-in toggle (off unless chosen)
      if (!isOn && !showEnableForm) {
        bodySlot.append(
          el("div", { className: "action-row" },
            el("button", {
              type: "button",
              className: "btn btn-secondary",
              id: "checker-open-enable-btn",
              textContent: I.t("checker_enable_choice"),
              onclick: () => {
                showEnableForm = true;
                render(plan);
              },
            })
          )
        );
        return;
      }

      // Enable / update form (key input is type="password" and cleared immediately on send - Rule 6)
      const keyInput = el("input", {
        type: "password",
        id: "checker-key-input",
        name: "key",
        className: "input mono",
        autocomplete: "off",
        placeholder: I.t("checker_key_placeholder"),
      });
      if (draftKey) {
        keyInput.value = draftKey;
        draftKey = "";
      }

      const urlInput = el("input", {
        type: "url",
        id: "checker-url-input",
        name: "url",
        className: "input mono",
        value: customUrl,
        placeholder: plan.service.url,
      });

      const modelInput = el("input", {
        type: "text",
        id: "checker-model-input",
        name: "model",
        className: "input mono",
        value: customModel,
        placeholder: plan.service.model,
      });

      const advDetails = el("details", { className: "subtle-details", open: advancedOpen || Boolean(customUrl || customModel) },
        el("summary", { textContent: I.t("checker_advanced_toggle") }),
        el("div", { className: "subtle-details-body" },
          el("div", { className: "field-group" },
            el("label", { className: "field-label", for: "checker-url-input", textContent: I.t("checker_url_label") }),
            urlInput
          ),
          el("div", { className: "field-group" },
            el("label", { className: "field-label", for: "checker-model-input", textContent: I.t("checker_model_input_label") }),
            modelInput
          ),
          el("button", {
            type: "button",
            className: "btn btn-secondary btn-sm",
            id: "checker-plan-on-btn",
            textContent: I.t("checker_plan_on_btn"),
            onclick: () => {
              advancedOpen = true;
              draftKey = keyInput.value;
              customUrl = urlInput.value.trim();
              customModel = modelInput.value.trim();
              load();
            },
          })
        )
      );

      const saveBtn = el("button", {
        type: "button",
        className: "btn btn-primary",
        id: "checker-save-on-btn",
        textContent: I.t(isOn ? "checker_update_on_btn" : "checker_save_on_btn"),
        onclick: async () => {
          if (savingChecker) return;
          const typedUrl = urlInput.value.trim();
          const typedModel = modelInput.value.trim();
          // I4: Never send checker.set if typed address/model differ from the reviewed plan on screen.
          if (typedUrl !== customUrl || typedModel !== customModel) {
            advancedOpen = true;
            draftKey = keyInput.value;
            customUrl = typedUrl;
            customModel = typedModel;
            errSlot.replaceChildren(callout("warn", null, I.t("checker_plan_refreshed_notice")));
            await load({ keepError: true });
            return;
          }
          savingChecker = true;
          saveBtn.disabled = true;
          errSlot.replaceChildren();
          const rawKey = keyInput.value;
          keyInput.value = ""; // Rule 6: clear immediately on send
          draftKey = "";
          const args = { on: true, approval: currentOnPlan.approval };
          if (customUrl) args.url = customUrl;
          if (customModel) args.model = customModel;
          if (rawKey) args.key = rawKey;
          try {
            await api("checker.set", args);
            toast(I.t(mode === "settings" ? "checker_saved_on_settings_toast" : "checker_saved_on_toast"), { tone: "success" });
            await load();
            if (onDone) await onDone({ on: true });
          } catch (err) {
            if (C.state.over) return;
            if (err.answer && err.answer.code === "changed") {
              errSlot.replaceChildren(callout("warn", null, I.t("plan_changed_notice")));
              await load({ keepError: true });
            } else {
              errSlot.replaceChildren(errorBox(err));
            }
          } finally {
            savingChecker = false;
            if (saveBtn.isConnected) saveBtn.disabled = false;
          }
        },
      });

      const formBox = el("div", { className: "plan-box" },
        el("div", { className: "field-group" },
          el("label", { className: "field-label", for: "checker-key-input", textContent: I.t("checker_key_label") }),
          keyInput,
          el("p", { className: "field-help", textContent: plan.key ? I.t("checker_key_keep_hint") : I.t("checker_key_security_note") })
        ),
        advDetails,
        el("div", { className: "plan-actions" },
          saveBtn,
          !isOn
            ? el("button", {
                type: "button",
                className: "btn btn-ghost",
                textContent: I.t("action_cancel"),
                onclick: () => {
                  keyInput.value = "";
                  draftKey = "";
                  showEnableForm = false;
                  render(plan);
                },
              })
            : null
        )
      );

      bodySlot.append(formBox);
    }

    async function load({ keepError = false } = {}) {
      if (!keepError) errSlot.replaceChildren();
      bodySlot.replaceChildren(loadingBlock());
      try {
        const args = { on: true };
        if (customUrl) args.url = customUrl;
        if (customModel) args.model = customModel;
        const plan = await api("checker.plan", args);
        render(plan);
      } catch (err) {
        bodySlot.replaceChildren();
        if (!C.state.over) errSlot.replaceChildren(errorBox(err, { onRetry: () => load() }));
      }
    }

    wrap.append(errSlot, bodySlot);
    load();
    return wrap;
  }

  // ------------------------------------------------------------------ Step 5: Backups Info (Setup)
  function renderBackupsInfoPanel() {
    const wrap = el("div", { className: "panel-stack", id: "panel-backups-info" });
    const bodySlot = el("div", { className: "backups-slot" });

    async function load() {
      bodySlot.replaceChildren(loadingBlock());
      try {
        const data = await api("backups");
        if (typeof data.keep === "number") C.state.backupKeep = data.keep;
        setChildren(bodySlot,
          data.trouble ? errorBox(data.trouble) : null,
          el("div", { className: "plan-box" },
            el("div", { className: "kv-list" },
              data.folder
                ? el("div", { className: "kv-row" },
                    el("span", { className: "kv-key", textContent: I.t("backups_folder_label") }),
                    el("div", { className: "kv-val" }, pathDisplay(data.folder))
                  )
                : null,
              el("div", { className: "kv-row" },
                el("span", { className: "kv-key", textContent: I.t("backups_keep_label") }),
                el("span", { className: "kv-val", textContent: I.t("backups_keep_value", { keep: data.keep }) })
              )
            ),
            el("p", {
              className: "plan-summary",
              textContent: data.days && data.days.length
                ? I.t("backups_current_count", { days: data.days.length })
                : I.t("backups_none_yet"),
            }),
            data.not_counted && data.not_counted.length
              ? callout("warn", null, I.t("backups_not_counted_warn", { count: data.not_counted.length, files: data.not_counted.join(", ") }))
              : null,
            el("p", { className: "muted-text", textContent: I.t("backups_policy_note", { keep: data.keep }) })
          )
        );
      } catch (err) {
        bodySlot.replaceChildren();
        if (!C.state.over) bodySlot.replaceChildren(errorBox(err, { onRetry: load }));
      }
    }

    wrap.append(bodySlot);
    load();
    return wrap;
  }

  // ------------------------------------------------------------------ Step 6: Try / System Check
  function renderCheckPanel({ stepInfo = null, onJumpStep = null, onFinished = null, onGoAdmin = null } = {}) {
    const wrap = el("div", { className: "panel-stack", id: "panel-check" });
    const errSlot = el("div", { className: "error-slot" });
    const actionSlot = el("div", { className: "action-row" });
    const resultSlot = el("div", { className: "check-results" });
    let unsub = null;

    function renderEventRow(ev) {
      const badgeCls = ev.ok === true ? "badge-success" : ev.ok === false ? "badge-danger" : "badge-warn";
      const badgeKey = ev.ok === true ? "try_event_ok" : ev.ok === false ? "try_event_fail" : "try_event_warn";
      const label = I.t(`check_ev_${ev.what}`) + (ev.tool ? ` (${I.formatToolActor(ev.tool)})` : "");

      return el("li", { className: `check-event ${ev.ok === false ? "is-failed" : ""}` },
        el("div", { className: "check-event-head" },
          el("span", { className: `badge ${badgeCls}`, textContent: I.t(badgeKey) }),
          el("span", { className: "check-event-name", textContent: label }),
          ev.ok === false && ev.step && onJumpStep
            ? el("button", {
                type: "button",
                className: "btn btn-secondary btn-sm",
                textContent: I.t("try_fix_step_cta", { step: I.t(`setup_step_${ev.step}`) }),
                onclick: () => onJumpStep(ev.step),
              })
            : null
        ),
        ev.said ? el("p", { className: "check-event-msg", textContent: I.formatReason(ev.said) }) : null,
        ev.ok === false && ev.fix
          ? el("div", { className: "kv-row" },
              el("span", { className: "kv-key", textContent: I.t("try_fix_cmd_label") }),
              el("code", { className: "kv-val mono-wrap", textContent: ev.fix })
            )
          : null
      );
    }

    function renderPromptBox() {
      return el("div", { className: "prompt-guide" },
        el("h3", { className: "prompt-guide-title", textContent: I.t("try_prompt_box_title") }),
        el("p", { className: "muted-text", textContent: I.t("try_prompt_box_desc") }),
        el("div", { className: "prompt-examples" },
          el("div", { className: "prompt-example" },
            el("span", { className: "prompt-label", textContent: I.t("try_prompt_1_label") }),
            el("blockquote", { className: "prompt-quote", textContent: I.t("try_prompt_1_text") })
          ),
          el("div", { className: "prompt-example" },
            el("span", { className: "prompt-label", textContent: I.t("try_prompt_2_label") }),
            el("blockquote", { className: "prompt-quote", textContent: I.t("try_prompt_2_text") })
          )
        )
      );
    }

    function renderJob(job) {
      actionSlot.replaceChildren();
      resultSlot.replaceChildren();

      if (isJobActive(job)) {
        actionSlot.append(
          el("button", {
            type: "button",
            className: "btn btn-secondary",
            textContent: I.t("try_cancel_cta"),
            onclick: async () => {
              try {
                const r = await api("job.cancel", { id: job.id });
                if (r.job) C.notifyJob(r.job);
              } catch (err) {
                if (!C.state.over) errSlot.replaceChildren(errorBox(err));
              }
            },
          })
        );
        resultSlot.append(loadingBlock(I.t("try_running_title")));
      } else {
        actionSlot.append(
          el("button", {
            type: "button",
            className: `btn ${job.result && job.result.ok ? "btn-secondary" : "btn-primary"}`,
            id: "check-run-btn",
            textContent: I.t("try_rerun_cta"),
            onclick: startCheck,
          })
        );
      }

      if (job.state === "failed" && job.error) {
        errSlot.replaceChildren(errorBox(job.error, { onRetry: startCheck }));
      } else if (job.state === "done" && job.result) {
        if (job.result.ok) {
          resultSlot.append(
            callout("success", I.t("try_all_ok_title"), [
              el("p", { textContent: I.t("try_all_ok_body") }),
              onGoAdmin
                ? el("div", { className: "callout-actions" },
                    el("button", { type: "button", className: "btn btn-primary", textContent: I.t("action_go_admin"), onclick: onGoAdmin })
                  )
                : null,
            ]),
            renderPromptBox()
          );
        } else {
          const backTo = job.result.back_to || (job.result.wrong && job.result.wrong[0]);
          resultSlot.append(
            callout("danger", I.t("try_failed_title"), [
              el("p", { textContent: I.t("try_failed_body") }),
              backTo && onJumpStep
                ? el("div", { className: "callout-actions" },
                    el("button", {
                      type: "button",
                      className: "btn btn-primary",
                      id: "check-fix-btn",
                      textContent: I.t("try_fix_step_cta", { step: I.t(`setup_step_${backTo}`) }),
                      onclick: () => onJumpStep(backTo),
                    })
                  )
                : null,
            ])
          );
        }
      }

      if (job.events && job.events.length) {
        resultSlot.append(el("ul", { className: "check-events-list" }, ...job.events.map(renderEventRow)));
      }
    }

    function renderInitial() {
      actionSlot.replaceChildren();
      resultSlot.replaceChildren();

      if (isJobActive(C.state.activeJob) && C.state.activeJob.kind === "check") {
        renderJob(C.state.activeJob);
        return;
      }
      if (C.state.activeJob && C.state.activeJob.kind === "check" && C.state.activeJob.events && C.state.activeJob.events.length) {
        renderJob(C.state.activeJob);
        return;
      }

      if (stepInfo && stepInfo.state === "failed") {
        const wrongList = stepInfo.wrong || [];
        const firstWrong = wrongList[0];
        const stepNames = wrongList.map((s) => I.t(`setup_step_${s}`)).join(", ");
        const savedEvents = stepInfo.events || [];
        if (stepInfo.error) {
          errSlot.replaceChildren(errorBox(stepInfo.error, { onRetry: startCheck }));
        }
        resultSlot.append(
          callout("danger", I.t("try_failed_title"), [
            el("p", {
              textContent: wrongList.length
                ? I.t("try_prev_failed_notice", { steps: stepNames })
                : I.t("try_failed_body"),
            }),
            firstWrong && onJumpStep
              ? el("div", { className: "callout-actions" },
                  el("button", {
                    type: "button",
                    className: "btn btn-primary",
                    id: "check-fix-btn",
                    textContent: I.t("try_fix_step_cta", { step: I.t(`setup_step_${firstWrong}`) }),
                    onclick: () => onJumpStep(firstWrong),
                  })
                )
              : null,
          ])
        );
        if (savedEvents.length) {
          resultSlot.append(el("ul", { className: "check-events-list", id: "saved-check-events" }, ...savedEvents.map(renderEventRow)));
        }
        actionSlot.append(
          el("button", {
            type: "button",
            className: "btn btn-secondary",
            id: "check-run-btn",
            textContent: I.t("try_rerun_cta"),
            onclick: startCheck,
          })
        );
      } else if (stepInfo && stepInfo.state === "done") {
        const savedEvents = stepInfo.events || [];
        resultSlot.append(
          callout("success", I.t("try_all_ok_title"), [
            el("p", { textContent: I.t("try_all_ok_body") }),
            onGoAdmin
              ? el("div", { className: "callout-actions" },
                  el("button", { type: "button", className: "btn btn-primary", textContent: I.t("action_go_admin"), onclick: onGoAdmin })
                )
              : null,
          ]),
          renderPromptBox()
        );
        if (savedEvents.length) {
          resultSlot.append(
            el("details", { className: "subtle-details" },
              el("summary", { textContent: I.t("ov_check_details") }),
              el("div", { className: "subtle-details-body" },
                el("ul", { className: "check-events-list" }, ...savedEvents.map(renderEventRow))
              )
            )
          );
        }
        actionSlot.append(
          el("button", {
            type: "button",
            className: "btn btn-secondary",
            id: "check-run-btn",
            textContent: I.t("try_rerun_cta"),
            onclick: startCheck,
          })
        );
      } else {
        actionSlot.append(
          el("button", {
            type: "button",
            className: "btn btn-primary",
            id: "check-run-btn",
            textContent: I.t("try_run_cta"),
            onclick: startCheck,
          })
        );
      }
    }

    async function startCheck() {
      errSlot.replaceChildren();
      try {
        const res = await api("check");
        if (res.job) {
          renderJob(res.job);
          ensureJobFollow(res.job);
        }
      } catch (err) {
        if (!C.state.over) errSlot.replaceChildren(errorBox(err, { onRetry: startCheck }));
      }
    }

    unsub = C.onJob((job) => {
      if (!wrap.isConnected) {
        if (unsub) unsub();
        return;
      }
      if (!job || job.kind !== "check") return;
      renderJob(job);
      if (job.state === "done" && onFinished) {
        onFinished(job.result);
      }
    });

    wrap.append(errSlot, actionSlot, resultSlot);
    renderInitial();
    return wrap;
  }

  // ------------------------------------------------------------------ Full 6-Step Setup Wizard
  async function renderSetupView(container, { onGoAdmin }) {
    container.replaceChildren(loadingBlock());
    let setupData;
    try {
      setupData = await api("setup");
    } catch (err) {
      if (C.state.view !== "setup") return;
      container.replaceChildren();
      if (!C.state.over) container.append(errorBox(err, { onRetry: () => renderSetupView(container, { onGoAdmin }) }));
      return;
    }
    if (C.state.view !== "setup") return;

    if (!C.state.setupStep || !STEP_ORDER.includes(C.state.setupStep)) {
      C.state.setupStep = setupData.next || "try";
    }

    let latestToolsData = null;

    const shell = el("div", { className: "setup-shell", id: "setup-shell" });
    const stepperNav = el("nav", { className: "stepper", "aria-label": I.t("setup_progress_aria") });
    const cardHost = el("div", { className: "setup-card-host" });
    const footerErr = el("div", { className: "error-slot" });

    async function refreshSetup(jumpToNext = false, focusHeading = true) {
      try {
        setupData = await api("setup");
        if (C.state.hello) C.state.hello.finished = setupData.finished;
        if (jumpToNext) {
          const idx = STEP_ORDER.indexOf(C.state.setupStep);
          if (idx >= 0 && idx < STEP_ORDER.length - 1) {
            C.state.setupStep = STEP_ORDER[idx + 1];
          }
        }
        drawStepper();
        drawCurrentStep(focusHeading);
      } catch (_) {}
    }

    function selectStep(stepName) {
      C.state.setupStep = stepName;
      footerErr.replaceChildren();
      drawStepper();
      drawCurrentStep(true);
    }

    function drawStepper() {
      const list = el("ol", { className: "stepper-list" });
      setupData.steps.forEach((s, idx) => {
        const active = s.step === C.state.setupStep;
        const srStatus = s.state === "skipped"
          ? I.t(s.step === "checker" ? "status_skipped_checker_sr" : "status_skipped_sr")
          : s.state === "open" && active
            ? I.t("status_current_step")
            : I.t(`status_${s.state}`);
        const markText = s.state === "done" ? "✓" : s.state === "skipped" ? "–" : String(idx + 1);
        const btn = el("button", {
          type: "button",
          className: `stepper-btn state-${s.state} ${active ? "is-active" : ""}`,
          id: `step-nav-${s.step}`,
          "aria-current": active ? "step" : null,
          onclick: () => selectStep(s.step),
        },
          el("span", { className: "stepper-num", "aria-hidden": "true", textContent: markText }),
          el("span", { className: "stepper-label", textContent: I.t(`setup_step_${s.step}`) }),
          el("span", { className: "sr-only", textContent: ` (${srStatus})` })
        );
        list.append(el("li", { className: "stepper-item" }, btn));
      });
      stepperNav.replaceChildren(list);
    }

    function drawCurrentStep(focusHeading = false) {
      const stepName = C.state.setupStep;
      const stepIdx = STEP_ORDER.indexOf(stepName);
      const stepObj = setupData.steps.find((s) => s.step === stepName) || { step: stepName, state: "open", optional: false };

      const headingMap = {
        database: ["db_heading", "db_desc"],
        tools: ["tools_heading", "tools_desc"],
        model: ["model_heading", "model_desc"],
        checker: ["checker_heading", "checker_desc"],
        backups: ["backups_heading", "backups_desc"],
        try: ["try_heading", "try_desc"],
      };
      const [hKey, dKey] = headingMap[stepName];
      const descText = stepName === "backups" ? I.t(dKey, { keep: C.state.backupKeep || 7 }) : I.t(dKey);

      const bannerSlot = el("div", { className: "panel-stack", id: "step-status-banner" });
      const headerBadgeSlot = el("span", { id: "step-header-badge" });

      function renderBannerAndBadge(obj) {
        const badge = statusBadge(obj.state, { isActive: true, stepName });
        setChildren(headerBadgeSlot, badge);
        if (obj.state === "done" && stepName !== "try") {
          setChildren(bannerSlot, callout("success", null, I.t("setup_done_banner")));
        } else if (obj.state === "skipped") {
          setChildren(bannerSlot, callout("info", null, I.t("setup_skipped_banner")));
        } else if (obj.state === "failed" && obj.error) {
          setChildren(bannerSlot, callout("danger", I.t("setup_failed_banner"), I.formatReason(obj.error)));
        } else {
          bannerSlot.replaceChildren();
        }
      }
      renderBannerAndBadge(stepObj);

      const footerNextSlot = el("div", { className: "step-footer-right" });
      const skipSlot = el("div", { className: "step-skip-slot" });
      let contentPanel;

      function updateCheckerFooter(isOn) {
        if (stepName !== "checker") return;
        if (isOn) {
          setChildren(skipSlot,
            el("div", { className: "skip-row", id: "checker-keep-on-row" },
              el("p", { className: "muted-text", textContent: I.t("checker_keep_on_note") })
            )
          );
          setChildren(footerNextSlot,
            el("button", {
              type: "button",
              className: "btn btn-primary",
              id: "checker-keep-on-btn",
              textContent: I.t("checker_keep_on_cta"),
              onclick: () => selectStep(STEP_ORDER[stepIdx + 1]),
            })
          );
        } else {
          setChildren(skipSlot,
            el("div", { className: "skip-row" },
              el("p", { className: "muted-text", textContent: I.t("checker_skip_note") }),
              el("button", {
                type: "button",
                className: "btn btn-primary",
                id: "step-skip-checker",
                textContent: I.t("checker_keep_off_choice"),
                onclick: () => markStep("skipped"),
              })
            )
          );
          footerNextSlot.replaceChildren();
        }
      }

      function updateToolsNextBtn() {
        if (stepName !== "tools") return;
        const hasConnected = Boolean(latestToolsData && latestToolsData.tools && latestToolsData.tools.some((t) => t.state === "ours"));
        const nextBtn = footerNextSlot.querySelector("#tools-done-btn");
        const hintEl = cardHost.querySelector("#tools-need-one-hint");
        if (nextBtn) nextBtn.disabled = !hasConnected;
        if (hintEl) hintEl.hidden = hasConnected;
      }

      if (stepName === "database") {
        contentPanel = renderDatabasePanel({
          mode: "setup",
          onDone: () => refreshSetup(true),
        });
      } else if (stepName === "tools") {
        contentPanel = renderToolsPanel({
          mode: "setup",
          onToolsChanged: async (data) => {
            latestToolsData = data;
            try {
              setupData = await api("setup");
              drawStepper();
              const latest = setupData.steps.find((s) => s.step === "tools");
              if (latest) renderBannerAndBadge(latest);
            } catch (_) {}
            updateToolsNextBtn();
          },
        });
      } else if (stepName === "model") {
        contentPanel = renderModelPanel({
          mode: "setup",
          onDone: async () => {
            await refreshSetup(false, false);
          },
          onStatusChange: async () => {
            try {
              setupData = await api("setup");
              drawStepper();
              const latest = setupData.steps.find((s) => s.step === "model");
              if (latest) setChildren(headerBadgeSlot, statusBadge(latest.state, { isActive: true, stepName }));
            } catch (_) {}
          },
        });
      } else if (stepName === "checker") {
        contentPanel = renderCheckerPanel({
          mode: "setup",
          onDone: async (res) => {
            await refreshSetup(Boolean(res && res.on), true);
          },
          onStateKnown: (isOn) => updateCheckerFooter(isOn),
        });
      } else if (stepName === "backups") {
        contentPanel = renderBackupsInfoPanel();
      } else {
        contentPanel = renderCheckPanel({
          stepInfo: stepObj,
          onJumpStep: (target) => selectStep(target),
          onFinished: async () => {
            try {
              setupData = await api("setup");
              if (C.state.hello) C.state.hello.finished = setupData.finished;
              drawStepper();
            } catch (_) {}
          },
          onGoAdmin,
        });
      }

      async function markStep(asState) {
        footerErr.replaceChildren();
        try {
          setupData = await api("setup.mark", { step: stepName, as: asState });
          if (C.state.hello) C.state.hello.finished = setupData.finished;
          if (stepIdx < STEP_ORDER.length - 1) {
            C.state.setupStep = STEP_ORDER[stepIdx + 1];
          }
          drawStepper();
          drawCurrentStep(true);
        } catch (err) {
          if (!C.state.over) footerErr.replaceChildren(errorBox(err));
        }
      }

      // Skip area with explicit consequence (I5: when checker is already ON, never offer "끄고 계속하기")
      if (stepName === "checker") {
        if (stepObj.state === "done") updateCheckerFooter(true);
      } else if (stepObj.optional) {
        const skipNoteKey = stepName === "tools" ? "tools_skip_note" : "model_skip_note";
        setChildren(skipSlot,
          el("div", { className: "skip-row" },
            el("p", { className: "muted-text", textContent: I.t(skipNoteKey) }),
            el("button", {
              type: "button",
              className: "btn btn-ghost",
              id: `step-skip-${stepName}`,
              textContent: I.t("action_skip"),
              onclick: () => markStep("skipped"),
            })
          )
        );
      }

      // Footer navigation (omit entirely when empty so step 1 has no trailing blank strip)
      const backBtn = stepIdx > 0
        ? el("button", {
            type: "button",
            className: "btn btn-ghost",
            textContent: I.t("action_back"),
            onclick: () => selectStep(STEP_ORDER[stepIdx - 1]),
          })
        : null;

      if (stepName === "tools") {
        footerNextSlot.append(
          el("button", {
            type: "button",
            className: "btn btn-primary",
            id: "tools-done-btn",
            disabled: true,
            textContent: I.t("action_next"),
            onclick: () => markStep("done"),
          })
        );
      } else if (stepName === "backups") {
        footerNextSlot.append(
          el("button", {
            type: "button",
            className: "btn btn-primary",
            id: "backups-done-btn",
            textContent: I.t("backups_next_cta"),
            onclick: () => markStep("done"),
          })
        );
      } else if ((stepName === "model" || stepName === "database") && stepObj.state === "done") {
        footerNextSlot.append(
          el("button", {
            type: "button",
            className: "btn btn-primary",
            textContent: I.t("action_next"),
            onclick: () => selectStep(STEP_ORDER[stepIdx + 1]),
          })
        );
      }

      const showFooter = Boolean(backBtn) || footerNextSlot.childElementCount > 0 || stepName === "checker";
      const stepHeadingEl = el("h2", { id: `step-heading-${stepName}`, className: "step-heading", tabindex: "-1", textContent: I.t(hKey) });
      const card = el("section", {
        className: "step-card",
        id: `step-${stepName}`,
        "aria-labelledby": `step-heading-${stepName}`,
      },
        el("div", { className: "step-card-header" },
          el("div", { className: "step-kicker-row" },
            el("span", { className: "step-kicker", textContent: I.t("setup_step_of", { current: stepIdx + 1, total: STEP_ORDER.length }) }),
            headerBadgeSlot
          ),
          stepHeadingEl,
          el("p", { className: "step-desc", textContent: descText })
        ),
        bannerSlot,
        el("div", { className: "step-body" }, contentPanel),
        stepName === "tools"
          ? el("p", { id: "tools-need-one-hint", className: "muted-text step-hint", textContent: I.t("tools_need_one_hint") })
          : null,
        skipSlot,
        footerErr,
        showFooter ? el("div", { className: "step-footer" }, backBtn || el("span"), footerNextSlot) : null
      );

      cardHost.replaceChildren(card);
      updateToolsNextBtn();
      if (focusHeading) {
        requestAnimationFrame(() => {
          if (stepHeadingEl.isConnected) stepHeadingEl.focus();
        });
      }
    }

    shell.append(
      el("div", { className: "setup-intro" },
        el("p", { className: "setup-subtitle", textContent: I.t("setup_subtitle") })
      ),
      stepperNav,
      cardHost
    );
    container.replaceChildren(shell);
    drawStepper();
    drawCurrentStep();
  }

  global.MD_SETUP = {
    STEP_ORDER,
    statusBadge,
    renderDatabasePanel,
    renderToolsPanel,
    renderModelPanel,
    renderCheckerPanel,
    renderBackupsInfoPanel,
    renderCheckPanel,
    renderSetupView,
  };
})(window);
