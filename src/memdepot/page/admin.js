"use strict";

(function (global) {
  const I = global.MD_I18N;
  const C = global.MD_CORE;
  const S = global.MD_SETUP;
  const { el, setChildren, svgIcon, api, errorBox, callout, loadingBlock, emptyState, pathDisplay, toast, openModal, closeModal, requestModalClose, ensureJobFollow, isJobActive } = C;

  const ADMIN_TABS = [
    { id: "overview", icon: "home", key: "admin_tab_overview" },
    { id: "memories", icon: "book", key: "admin_tab_memories" },
    { id: "trash", icon: "trash", key: "admin_tab_trash" },
    { id: "backups", icon: "archive", key: "admin_tab_backups" },
    { id: "settings", icon: "sliders", key: "admin_tab_settings" },
  ];

  function isDatabaseNotReady(err) {
    return Boolean(err && err.answer && err.answer.reason === "not_done_yet" && err.answer.values && err.answer.values.step === "database");
  }

  function renderNeedsSetupCard(container, onGoSetup) {
    container.replaceChildren(
      el("section", { className: "empty-state setup-needed-card", id: "admin-needs-setup" },
        el("h2", { className: "empty-title", textContent: I.t("admin_needs_setup_title") }),
        el("p", { className: "empty-body", textContent: I.t("admin_needs_setup_body") }),
        el("div", { className: "empty-actions" },
          el("button", {
            type: "button",
            className: "btn btn-primary",
            id: "admin-go-setup-btn",
            textContent: I.t("admin_needs_setup_cta"),
            onclick: () => {
              C.state.setupStep = "database";
              if (onGoSetup) onGoSetup();
            },
          })
        )
      )
    );
  }

  // ------------------------------------------------------------------ Save Memory Modal
  function openSaveModal({ project = "", decisionKey = "", projects = [], onSaved = null, onOpenMemory = null } = {}) {
    const limits = (C.state.hello && C.state.hello.limits) || { text: 200000, source_ref: 1000, project: 200, decision_key: 200 };
    // Rule 7: one request_id per save draft; reused on retry of the same save.
    let requestId = crypto.randomUUID();
    let saving = false;
    let savedDone = false;

    const errSlot = el("div", { className: "error-slot" });
    const discardSlot = el("div", { className: "discard-slot" });
    const resultSlot = el("div", { className: "panel-stack" });

    const textArea = el("textarea", {
      id: "save-text-input",
      name: "text",
      className: "textarea",
      rows: 5,
      maxLength: limits.text,
      placeholder: I.t("save_text_placeholder"),
    });
    const charCounter = el("span", { className: "muted-text", textContent: I.t("save_chars_count", { n: 0, max: limits.text.toLocaleString() }) });
    textArea.addEventListener("input", () => {
      charCounter.textContent = I.t("save_chars_count", { n: textArea.value.length.toLocaleString(), max: limits.text.toLocaleString() });
    });

    const dlId = `proj-list-${Date.now()}`;
    const datalist = el("datalist", { id: dlId },
      ...projects.filter((p) => p.name).map((p) => el("option", { value: p.name }))
    );

    const projectInput = el("input", {
      type: "text",
      id: "save-project-input",
      name: "project",
      className: "input",
      maxLength: limits.project,
      list: dlId,
      value: project,
      placeholder: I.t("save_project_placeholder"),
    });

    const decisionInput = el("input", {
      type: "text",
      id: "save-decision-input",
      name: "decision_key",
      className: "input mono",
      maxLength: limits.decision_key,
      value: decisionKey,
      placeholder: I.t("save_decision_placeholder"),
    });

    const sourceInput = el("input", {
      type: "text",
      id: "save-source-input",
      name: "source_ref",
      className: "input",
      maxLength: limits.source_ref,
      value: "web",
      placeholder: "web",
    });

    const formWrap = el("div", { className: "panel-stack" },
      el("p", { className: "muted-text", textContent: I.t("save_desc") }),
      el("div", { className: "field-group" },
        el("div", { className: "plan-box-head" },
          el("label", { className: "field-label", for: "save-text-input", textContent: I.t("save_text_label") }),
          charCounter
        ),
        textArea
      ),
      el("div", { className: "card-grid" },
        el("div", { className: "field-group" },
          el("label", { className: "field-label", for: "save-project-input", textContent: I.t("save_project_label") }),
          projectInput,
          datalist
        ),
        el("div", { className: "field-group" },
          el("label", { className: "field-label", for: "save-source-input", textContent: I.t("save_source_label") }),
          sourceInput,
          el("p", { className: "field-help", textContent: I.t("save_source_help") })
        )
      ),
      el("div", { className: "field-group" },
        el("label", { className: "field-label", for: "save-decision-input", textContent: I.t("save_decision_label") }),
        decisionInput,
        el("p", { className: "field-help", textContent: I.t("save_decision_help") })
      )
    );

    const submitBtn = el("button", {
      type: "button",
      className: "btn btn-primary",
      id: "save-submit-btn",
      textContent: I.t("save_submit_btn"),
      onclick: doSave,
    });
    const cancelBtn = el("button", {
      type: "button",
      className: "btn btn-ghost",
      textContent: I.t("action_cancel"),
      onclick: () => requestModalClose(),
    });
    const footer = el("div", { className: "action-row" }, cancelBtn, submitBtn);

    function showDiscardPrompt() {
      const keepBtn = el("button", {
        type: "button",
        className: "btn btn-secondary btn-sm",
        id: "save-discard-keep-btn",
        textContent: I.t("save_discard_keep"),
        onclick: () => {
          discardSlot.replaceChildren();
          textArea.focus();
        },
      });
      const discardBtn = el("button", {
        type: "button",
        className: "btn btn-danger btn-sm",
        id: "save-discard-yes-btn",
        textContent: I.t("save_discard_yes"),
        onclick: () => {
          savedDone = true;
          closeModal();
        },
      });
      discardSlot.replaceChildren(
        el("div", { className: "callout callout-warn discard-bar", id: "save-discard-confirm", role: "alert" },
          el("p", { className: "callout-msg", textContent: I.t("save_discard_prompt") }),
          el("div", { className: "callout-actions" }, keepBtn, discardBtn)
        )
      );
      keepBtn.focus();
    }

    textArea.addEventListener("input", () => {
      if (discardSlot.childElementCount) discardSlot.replaceChildren();
    });

    async function doSave() {
      if (saving) return;
      errSlot.replaceChildren();
      const text = textArea.value.trim();
      if (!text) {
        errSlot.replaceChildren(callout("warn", null, I.formatReason({ reason: "field_missing", values: { field: I.t("save_text_label") } })));
        textArea.focus();
        return;
      }
      saving = true;
      submitBtn.disabled = true;
      submitBtn.textContent = I.t("save_saving_btn");
      try {
        const args = {
          text,
          source_ref: sourceInput.value.trim() || "web",
          project: projectInput.value.trim(),
          request_id: requestId,
        };
        const dk = decisionInput.value.trim();
        if (dk) args.decision_key = dk;
        const res = await api("save", args);
        savedDone = true;
        discardSlot.replaceChildren();
        const msgKey = res.created ? "save_done_toast" : "save_duplicate_toast";
        toast(I.t(msgKey, { short: res.short }), { tone: "success" });
        if (onSaved) await onSaved(res);

        const hasExtras = (res.redacted && res.redacted.length) || res.meaning === "pending" || (res.similar && res.similar.length);
        if (!hasExtras) {
          closeModal();
          return;
        }
        // Show post-save notices (redaction, pending embedding, similar memories)
        formWrap.hidden = true;
        submitBtn.hidden = true;
        cancelBtn.textContent = I.t("action_close");

        resultSlot.replaceChildren(
          callout("success", I.t(msgKey, { short: res.short }), [
            res.meaning === "pending" ? el("p", { textContent: I.t("save_pending_note") }) : null,
            onOpenMemory
              ? el("div", { className: "callout-actions" },
                  el("button", {
                    type: "button",
                    className: "btn btn-primary btn-sm",
                    textContent: I.t("save_open_saved"),
                    onclick: () => {
                      closeModal();
                      onOpenMemory(res.id);
                    },
                  })
                )
              : null,
          ])
        );
        if (res.redacted && res.redacted.length) {
          const detailStr = res.redacted.map((r) => `${r.kind} (line ${r.line})`).join(", ");
          resultSlot.append(callout("warn", null, I.t("save_redacted_warn", { details: detailStr })));
        }
        if (res.similar && res.similar.length) {
          resultSlot.append(
            el("div", { className: "plan-box" },
              el("strong", { textContent: I.t("save_similar_title") }),
              el("p", { className: "muted-text", textContent: I.t("save_similar_desc") }),
              el("ul", { className: "fact-list" },
                ...res.similar.map((sim) =>
                  el("li", { className: "fact-row" },
                    el("span", { textContent: sim.text }),
                    onOpenMemory && sim.note_id
                      ? el("button", {
                          type: "button",
                          className: "btn btn-ghost btn-sm",
                          textContent: I.t("detail_title"),
                          onclick: () => {
                            closeModal();
                            onOpenMemory(sim.note_id);
                          },
                        })
                      : null
                  )
                )
              )
            )
          );
        }
      } catch (err) {
        if (C.state.over) return;
        if (err.answer && err.answer.code === "request_conflict") {
          requestId = crypto.randomUUID();
        }
        errSlot.replaceChildren(errorBox(err));
      } finally {
        saving = false;
        if (submitBtn.isConnected) {
          submitBtn.disabled = false;
          submitBtn.textContent = I.t("save_submit_btn");
        }
      }
    }

    const body = el("div", { className: "panel-stack" }, discardSlot, errSlot, formWrap, resultSlot);
    openModal({
      title: decisionKey ? I.t("save_title_decision") : I.t("save_title"),
      body,
      footer,
      initialFocus: textArea,
      guardClose: () => {
        if (!savedDone && textArea.value.trim().length > 0) {
          showDiscardPrompt();
          return false;
        }
        return true;
      },
    });
  }

  // ------------------------------------------------------------------ Forget Preview Modal
  function openForgetModal(note, { onForgotten = null } = {}) {
    let versionOnly = false;
    let wholeText = false;
    let currentPlan = null;

    const errSlot = el("div", { className: "error-slot" });
    const planSlot = el("div", { className: "panel-stack" });
    const confirmBtn = el("button", {
      type: "button",
      className: "btn btn-danger",
      id: "forget-confirm-btn",
      disabled: true,
      textContent: I.t("forget_confirm_btn"),
      onclick: executeForget,
    });

    const scopeSlot = el("div", { className: "panel-stack" });
    if (note.decision_key) {
      const radioAll = el("input", { type: "radio", name: "forget-scope", checked: true, onchange: () => { versionOnly = false; loadPlan(); } });
      const radioOne = el("input", { type: "radio", name: "forget-scope", onchange: () => { versionOnly = true; loadPlan(); } });
      scopeSlot.append(
        el("div", { className: "field-label", textContent: I.t("forget_decision_scope") }),
        el("label", { className: "check-label" }, radioAll, el("span", { textContent: I.t("forget_scope_all") })),
        el("label", { className: "check-label" }, radioOne, el("span", { textContent: I.t("forget_scope_one") }))
      );
    }

    async function loadPlan({ keepError = false } = {}) {
      if (!keepError) errSlot.replaceChildren();
      confirmBtn.disabled = true;
      planSlot.replaceChildren(loadingBlock());
      try {
        const p = await api("forget.plan", { id: note.id, version: versionOnly, whole: wholeText });
        currentPlan = p;
        confirmBtn.disabled = false;

        const hasTruncated = !wholeText && (
          (p.facts || []).some((f) => (f.text || "").endsWith("…")) ||
          (p.becomes_current && (p.becomes_current.text || "").endsWith("…")) ||
          (p.facts_back || []).some((f) => (f.text || "").endsWith("…"))
        );

        planSlot.replaceChildren(
          el("div", { className: "plan-box plan-box-caution" },
            el("p", { className: "plan-summary", textContent: I.t("forget_affects_notes", { n: (p.notes || []).length }) }),
            p.facts && p.facts.length
              ? el("ul", { className: "fact-list" },
                  ...p.facts.slice(0, 12).map((f) => el("li", { className: "fact-row", textContent: f.text }))
                )
              : null,
            p.becomes_current
              ? callout("info", I.t("forget_becomes_current"), p.becomes_current.text)
              : null,
            p.facts_back && p.facts_back.length
              ? callout("info", I.t("forget_facts_back", { n: p.facts_back.length }),
                  el("ul", { className: "fact-list" },
                    ...p.facts_back.slice(0, 8).map((f) => el("li", { className: "fact-row", textContent: f.text }))
                  )
                )
              : null,
            p.also_in && p.also_in.length
              ? el("p", { className: "muted-text", textContent: I.t("forget_also_in", { n: p.also_in.length }) })
              : null,
            hasTruncated
              ? el("div", { className: "plan-actions" },
                  el("button", {
                    type: "button",
                    className: "btn btn-ghost btn-sm",
                    textContent: I.t("forget_show_whole"),
                    onclick: () => { wholeText = true; loadPlan(); },
                  })
                )
              : null
          )
        );
      } catch (err) {
        planSlot.replaceChildren();
        if (!C.state.over) errSlot.replaceChildren(errorBox(err, { onRetry: loadPlan }));
      }
    }

    async function executeForget() {
      if (!currentPlan) return;
      errSlot.replaceChildren();
      confirmBtn.disabled = true;
      try {
        const res = await api("forget", { id: note.id, version: versionOnly, approval: currentPlan.approval });
        closeModal();
        toast(I.t("forget_done_toast", { n: (res.notes || []).length }), {
          tone: "info",
          duration: 10000,
          actionLabel: I.t("forget_undo_btn"),
          onAction: async () => {
            try {
              const back = await api("unforget", { id: note.id });
              toast(I.t("trash_restored_toast", { n: (back.notes || []).length }), { tone: "success" });
              if (onForgotten) await onForgotten();
            } catch (e) {
              if (!C.state.over) toast(I.formatReason(e.answer || e), { tone: "danger" });
            }
          },
        });
        if (onForgotten) await onForgotten();
      } catch (err) {
        if (C.state.over) return;
        if (err.answer && err.answer.code === "changed") {
          errSlot.replaceChildren(callout("warn", null, I.t("plan_changed_notice")));
          await loadPlan({ keepError: true });
        } else {
          errSlot.replaceChildren(errorBox(err));
          confirmBtn.disabled = false;
        }
      }
    }

    const body = el("div", { className: "panel-stack" },
      el("p", { className: "muted-text", textContent: I.t("forget_desc", { days: 30 }) }),
      scopeSlot,
      errSlot,
      planSlot
    );
    const footer = el("div", { className: "action-row" },
      el("button", { type: "button", className: "btn btn-ghost", textContent: I.t("action_cancel"), onclick: () => closeModal() }),
      confirmBtn
    );

    openModal({ title: I.t("forget_title"), body, footer });
    loadPlan();
  }

  // ------------------------------------------------------------------ Memory Detail Modal
  function openMemoryDetail(id, { projects = [], onMutated = null } = {}) {
    const content = el("div", { className: "panel-stack", id: "memory-detail-body" }, loadingBlock());
    const footer = el("div", { className: "action-row" });

    openModal({ title: I.t("detail_title"), body: content, footer, wide: true });

    let currentNote = null;
    let factsListEl = null;
    let factsMoreWrap = null;
    let versionsListEl = null;
    let versionsMoreWrap = null;

    function renderFactItem(f) {
      return el("li", { className: "fact-row" },
        f.context ? el("span", { className: "search-fact-ctx", textContent: f.context }) : null,
        el("span", { textContent: f.text }),
        f.until
          ? el("span", { className: "muted-text", textContent: I.t("detail_fact_replaced", { until: I.formatDate(f.until) }) })
          : null
      );
    }

    function renderVersionItem(v) {
      const isViewing = currentNote && v.id === currentNote.id;
      const isCurrent = !v.until;
      return el("li", { className: `version-row ${isCurrent ? "is-current" : ""}` },
        el("div", { className: "version-row-head" },
          el("div", { className: "memory-badges" },
            el("span", { className: "memory-date", textContent: I.formatDateTime(v.since) }),
            isCurrent ? el("span", { className: "badge badge-success", textContent: I.t("detail_version_current") }) : null,
            isViewing ? el("span", { className: "badge badge-accent", textContent: I.t("detail_version_this") }) : null
          ),
          !isViewing
            ? el("button", {
                type: "button",
                className: "btn btn-ghost btn-sm",
                textContent: I.t("detail_title"),
                onclick: () => loadNote(v.id),
              })
            : null
        ),
        el("p", { textContent: v.text })
      );
    }

    async function loadMoreFacts(fromSeq) {
      if (!currentNote || !factsMoreWrap) return;
      factsMoreWrap.replaceChildren(loadingBlock());
      try {
        const more = await api("memory", { id: currentNote.id, facts_from: fromSeq });
        const frag = document.createDocumentFragment();
        for (const f of more.facts || []) frag.append(renderFactItem(f));
        factsListEl.append(frag);
        factsMoreWrap.replaceChildren();
        if (more.more_facts !== null && more.more_facts !== undefined) {
          factsMoreWrap.append(el("button", {
            type: "button",
            className: "btn btn-secondary btn-sm",
            textContent: I.t("detail_facts_more"),
            onclick: () => loadMoreFacts(more.more_facts),
          }));
        }
      } catch (err) {
        if (!C.state.over) factsMoreWrap.replaceChildren(errorBox(err));
      }
    }

    async function loadOlderVersions(beforeCursor) {
      if (!currentNote || !versionsMoreWrap) return;
      versionsMoreWrap.replaceChildren(loadingBlock());
      try {
        const more = await api("memory", { id: currentNote.id, before: beforeCursor });
        const frag = document.createDocumentFragment();
        for (const v of more.versions || []) frag.append(renderVersionItem(v));
        versionsListEl.prepend(frag);
        versionsMoreWrap.replaceChildren();
        if (more.older) {
          versionsMoreWrap.append(el("button", {
            type: "button",
            className: "btn btn-secondary btn-sm",
            textContent: I.t("detail_versions_older"),
            onclick: () => loadOlderVersions(more.older),
          }));
        }
      } catch (err) {
        if (!C.state.over) versionsMoreWrap.replaceChildren(errorBox(err));
      }
    }

    async function loadNote(targetId) {
      content.replaceChildren(loadingBlock());
      footer.replaceChildren();
      try {
        const note = await api("memory", { id: targetId });
        currentNote = note;

        const metaRows = [
          [I.t("detail_meta_id"), el("code", { className: "mono-inline", textContent: note.short })],
          [I.t("detail_meta_date"), I.formatDateTime(note.created_at)],
          [I.t("detail_meta_made_by"), I.formatToolActor(note.made_by)],
          [I.t("detail_meta_source"), note.source_ref || "-"],
          [I.t("detail_meta_project"), note.project || I.t("mem_filter_no_project")],
        ];
        if (note.decision_key) {
          metaRows.push([I.t("detail_meta_decision"), el("code", { className: "mono-inline", textContent: note.decision_key })]);
        }
        if (note.valid_from) {
          metaRows.push([I.t("detail_meta_valid_from"), I.formatDateTime(note.valid_from)]);
        }

        const metaGrid = el("div", { className: "plan-box" },
          el("div", { className: "kv-list" },
            ...metaRows.map(([k, v]) => el("div", { className: "kv-row" },
              el("span", { className: "kv-key", textContent: k }),
              el("span", { className: "kv-val" }, v)
            ))
          )
        );

        const bodySection = el("div", { className: "detail-section" },
          el("h3", { className: "detail-section-title", textContent: I.t("detail_body_heading") }),
          // Rule 1: strictly textContent, never HTML or Markdown rendering
          el("div", { className: "detail-body-text", id: "memory-detail-text", textContent: note.text })
        );

        factsListEl = el("ul", { className: "fact-list" }, ...(note.facts || []).map(renderFactItem));
        factsMoreWrap = el("div");
        if (note.more_facts !== null && note.more_facts !== undefined) {
          factsMoreWrap.append(el("button", {
            type: "button",
            className: "btn btn-secondary btn-sm",
            textContent: I.t("detail_facts_more"),
            onclick: () => loadMoreFacts(note.more_facts),
          }));
        }
        const factsSection = note.facts && note.facts.length
          ? el("div", { className: "detail-section" },
              el("h3", { className: "detail-section-title", textContent: I.t("detail_facts_heading") }),
              el("p", { className: "muted-text", textContent: I.t("detail_facts_help") }),
              factsListEl,
              factsMoreWrap
            )
          : null;

        let versionsSection = null;
        if (note.versions && note.versions.length) {
          versionsListEl = el("ul", { className: "version-list" }, ...note.versions.map(renderVersionItem));
          versionsMoreWrap = el("div");
          if (note.older) {
            versionsMoreWrap.append(el("button", {
              type: "button",
              className: "btn btn-secondary btn-sm",
              textContent: I.t("detail_versions_older"),
              onclick: () => loadOlderVersions(note.older),
            }));
          }
          versionsSection = el("div", { className: "detail-section" },
            el("h3", { className: "detail-section-title", textContent: I.t("detail_versions_heading") }),
            versionsMoreWrap,
            versionsListEl
          );
        }

        setChildren(content, bodySection, metaGrid, factsSection, versionsSection);

        setChildren(footer,
          el("button", {
            type: "button",
            className: "btn btn-danger-outline",
            id: "detail-forget-btn",
            textContent: I.t("detail_forget_btn"),
            onclick: () => openForgetModal(note, { onForgotten: onMutated }),
          }),
          note.decision_key
            ? el("button", {
                type: "button",
                className: "btn btn-secondary",
                textContent: I.t("detail_new_version_btn"),
                onclick: () => openSaveModal({
                  project: note.project || "",
                  decisionKey: note.decision_key,
                  projects,
                  onSaved: onMutated,
                  onOpenMemory: (newId) => openMemoryDetail(newId, { projects, onMutated }),
                }),
              })
            : null,
          el("button", {
            type: "button",
            className: "btn btn-primary",
            textContent: I.t("action_close"),
            onclick: () => closeModal(),
          })
        );
      } catch (err) {
        content.replaceChildren();
        if (!C.state.over) content.append(errorBox(err, { onRetry: () => loadNote(targetId) }));
      }
    }

    loadNote(id);
  }

  // ------------------------------------------------------------------ Admin Tab 1: Overview
  async function renderOverviewTab(container, { goTab, updateTrashBadge, onGoSetup, isStale = () => false }) {
    container.replaceChildren(loadingBlock());
    let data;
    try {
      data = await api("overview");
    } catch (err) {
      if (isStale()) return;
      if (isDatabaseNotReady(err)) {
        renderNeedsSetupCard(container, onGoSetup);
        return;
      }
      container.replaceChildren();
      if (!C.state.over) container.append(errorBox(err, { onRetry: () => renderOverviewTab(container, { goTab, updateTrashBadge, onGoSetup, isStale }) }));
      return;
    }
    if (isStale()) return;

    updateTrashBadge(data.memories.trashed);

    const header = el("div", { className: "page-header" },
      el("div", {},
        el("h2", { className: "page-title", textContent: I.t("ov_title") }),
        el("p", { className: "page-subtitle", textContent: I.t("ov_subtitle") })
      ),
      el("div", { className: "action-row" },
        el("button", {
          type: "button",
          className: "btn btn-primary",
          id: "ov-save-btn",
          onclick: () => openSaveModal({
            onSaved: () => renderOverviewTab(container, { goTab, updateTrashBadge, onGoSetup, isStale }),
            onOpenMemory: (id) => openMemoryDetail(id, { onMutated: () => renderOverviewTab(container, { goTab, updateTrashBadge, onGoSetup, isStale }) }),
          }),
        }, svgIcon("plus", 16), I.t("ov_save_cta")),
        el("button", {
          type: "button",
          className: "btn btn-secondary",
          textContent: I.t("ov_browse_cta"),
          onclick: () => goTab("memories"),
        })
      )
    );

    const statGrid = el("div", { className: "stat-grid stat-grid-3" },
      el("button", { type: "button", className: "stat-card stat-card-clickable", onclick: () => goTab("memories") },
        el("span", { className: "stat-label", textContent: I.t("ov_stat_notes") }),
        el("span", { className: "stat-value", textContent: I.t("ov_unit_items", { n: data.memories.notes.toLocaleString() }) })
      ),
      el("button", { type: "button", className: "stat-card stat-card-clickable", onclick: () => goTab("trash") },
        el("span", { className: "stat-label", textContent: I.t("ov_stat_trash") }),
        el("span", { className: "stat-value", textContent: I.t("ov_unit_items", { n: data.memories.trashed.toLocaleString() }) })
      ),
      el("button", { type: "button", className: "stat-card stat-card-clickable", onclick: () => goTab("backups") },
        el("span", { className: "stat-label", textContent: I.t("ov_stat_backups") }),
        el("span", { className: "stat-value", textContent: I.t("ov_unit_days", { n: data.backups.days }) }),
        el("span", { className: "stat-sub", textContent: data.backups.last ? I.t("ov_last_backup", { day: data.backups.last }) : I.t("ov_no_backup") })
      )
    );

    // Tools summary
    const toolsList = (data.tools && data.tools.tools) || [];
    const connectedCount = toolsList.filter((t) => t.state === "ours").length;
    const toolsCard = el("section", { className: "card" },
      el("div", { className: "card-head" },
        el("h3", { className: "card-title", textContent: I.t("ov_card_tools") }),
        el("span", { className: `badge ${connectedCount > 0 ? "badge-success" : "badge-neutral"}`, textContent: connectedCount > 0 ? I.t("ov_tools_connected_count", { connected: connectedCount }) : I.t("ov_tools_none_connected") })
      ),
      toolsList.length
        ? el("div", { className: "chip-row" },
            ...toolsList.map((tool) => el("span", {
              className: `badge ${tool.state === "ours" ? "badge-success" : tool.state === "none" ? "badge-neutral" : "badge-warn"}`,
              textContent: `${tool.name}: ${I.t(`tools_state_${tool.state}`)}`,
            }))
          )
        : el("p", { className: "muted-text", textContent: I.t("tools_no_tools_title") }),
      el("div", { className: "plan-actions" },
        el("button", { type: "button", className: "btn btn-secondary btn-sm", textContent: I.t("ov_manage_in_settings"), onclick: () => goTab("settings") })
      )
    );

    // Local model summary
    const m = data.model || { state: "none", unread: 0, words_only: true };
    const mBadgeCls = m.state === "works" ? "badge-success" : m.state === "fails" ? "badge-danger" : m.state === "untried" ? "badge-accent" : "badge-neutral";
    const modelCard = el("section", { className: "card" },
      el("div", { className: "card-head" },
        el("h3", { className: "card-title", textContent: I.t("ov_card_model") }),
        el("span", { className: `badge ${mBadgeCls}`, textContent: I.t(`ov_model_${m.state}`) })
      ),
      m.state === "fails" && (m.reason || m.why)
        ? callout("danger", null, m.reason ? I.formatReason({ reason: m.reason, text: m.why }) : m.why)
        : null,
      m.unread > 0 ? el("p", { className: "muted-text", textContent: I.t("ov_model_unread", { n: m.unread.toLocaleString() }) }) : null,
      m.words_only && m.state !== "none" ? el("p", { className: "muted-text", textContent: I.t("ov_model_words_only") }) : null,
      el("div", { className: "plan-actions" },
        el("button", { type: "button", className: "btn btn-secondary btn-sm", textContent: I.t("ov_manage_in_settings"), onclick: () => goTab("settings") })
      )
    );

    // External checker summary
    const ch = data.checker;
    const chBadgeCls = !ch ? "badge-neutral" : ch.state === "works" ? "badge-success" : ch.state === "untried" ? "badge-accent" : "badge-warn";
    const checkerCard = el("section", { className: "card" },
      el("div", { className: "card-head" },
        el("h3", { className: "card-title", textContent: I.t("ov_card_checker") }),
        el("span", { className: `badge ${chBadgeCls}`, textContent: ch ? `${ch.name} (${ch.model})` : I.t("tools_note_state_off") })
      ),
      ch
        ? el("div", { className: "panel-stack" },
            el("p", { className: "muted-text", textContent: I.formatCheckerState(ch.state) }),
            ch.paused ? callout("warn", null, I.t("ov_checker_paused")) : null,
            ch.missed ? el("p", { className: "muted-text", textContent: I.t("ov_checker_missed", { reason: I.formatCheckerState(ch.missed) }) }) : null
          )
        : el("p", { className: "muted-text", textContent: I.t("ov_checker_off") }),
      el("div", { className: "plan-actions" },
        el("button", { type: "button", className: "btn btn-secondary btn-sm", textContent: I.t("ov_manage_in_settings"), onclick: () => goTab("settings") })
      )
    );

    // Storage & Last check summary
    const lc = data.last_check;
    const checkModalOpen = () => {
      openModal({
        title: I.t("try_heading"),
        body: S.renderCheckPanel({
          onJumpStep: (step) => {
            closeModal();
            C.state.setupStep = step;
            C.state.view = "setup";
            if (C.state.onRedraw) C.state.onRedraw();
          },
          onFinished: () => renderOverviewTab(container, { goTab, updateTrashBadge, onGoSetup, isStale }),
        }),
        wide: true,
      });
    };

    const lcFailedEvents = lc && Array.isArray(lc.events) ? lc.events.filter((e) => e.ok === false) : [];
    const lcSummaryNodes = [];
    if (!lc) {
      lcSummaryNodes.push(el("p", { className: "muted-text", textContent: I.t("ov_check_never") }));
    } else if (lc.ok) {
      lcSummaryNodes.push(el("p", { className: "muted-text", textContent: I.t("ov_check_ok", { at: I.formatDateTime(lc.at) }) }));
    } else {
      lcSummaryNodes.push(
        callout("danger", I.t("ov_check_fail", { at: I.formatDateTime(lc.at), steps: (lc.wrong || []).map((w) => I.t(`setup_step_${w}`)).join(", ") || "-" }), [
          lc.error ? el("p", { textContent: I.formatReason(lc.error) }) : null,
          lcFailedEvents.length
            ? el("ul", { className: "fact-list", id: "ov-last-check-reasons" },
                ...lcFailedEvents.map((ev) =>
                  el("li", { className: "fact-row" },
                    el("strong", { textContent: I.t(`check_ev_${ev.what}`) + (ev.tool ? ` (${I.formatToolActor(ev.tool)})` : "") }),
                    ev.said ? el("span", { textContent: I.formatReason(ev.said) }) : null
                  )
                )
              )
            : null,
        ])
      );
    }

    const dbCard = el("section", { className: "card" },
      el("div", { className: "card-head" },
        el("h3", { className: "card-title", textContent: I.t("ov_card_db") }),
        el("span", { className: "badge badge-neutral", textContent: I.t("ov_server_meta", { version: data.server.version }) })
      ),
      pathDisplay(data.database.path),
      el("p", { className: "muted-text", textContent: I.t("ov_db_size", { size: I.formatBytes(data.database.bytes) }) }),
      data.database.warning ? callout("warn", null, I.formatReason(data.database.warning)) : null,
      ...lcSummaryNodes,
      el("div", { className: "plan-actions" },
        el("button", { type: "button", className: "btn btn-secondary btn-sm", textContent: I.t("ov_run_check"), onclick: checkModalOpen })
      )
    );

    const backupAlerts = el("div", { className: "panel-stack" });
    if (data.backups.trouble) backupAlerts.append(errorBox(data.backups.trouble));
    if (data.backups.not_counted && data.backups.not_counted.length) {
      backupAlerts.append(callout("warn", null, [
        el("p", { textContent: I.t("backups_not_counted_warn", { count: data.backups.not_counted.length, files: data.backups.not_counted.join(", ") }) }),
        el("div", { className: "callout-actions" },
          el("button", { type: "button", className: "btn btn-secondary btn-sm", textContent: I.t("ov_open_backups"), onclick: () => goTab("backups") })
        ),
      ]));
    }

    setChildren(container,
      header,
      statGrid,
      backupAlerts.childElementCount ? backupAlerts : null,
      el("div", { className: "card-grid" }, toolsCard, modelCard, checkerCard, dbCard)
    );
  }

  // ------------------------------------------------------------------ Admin Tab 2: Memories (Browse & Search)
  async function renderMemoriesTab(container, { updateTrashBadge, onGoSetup, isStale = () => false }) {
    container.replaceChildren(loadingBlock());

    let groupsData = { projects: [], made_by: [], notes: 0, decisions: 0, first: null, last: null };
    try {
      groupsData = await api("groups");
    } catch (err) {
      if (isStale()) return;
      if (isDatabaseNotReady(err)) {
        renderNeedsSetupCard(container, onGoSetup);
        return;
      }
      container.replaceChildren();
      if (!C.state.over) container.append(errorBox(err, { onRetry: () => renderMemoriesTab(container, { updateTrashBadge, onGoSetup, isStale }) }));
      return;
    }
    if (isStale()) return;

    const filters = { project: null, made_by: "", kind: "", state: "", since: "", until: "" };
    let searchMode = false;
    let browseCursor = null;
    let shownCount = 0;
    let browseSeq = 0;
    let loadingMore = false;

    const searchInput = el("input", {
      type: "search",
      id: "mem-search-input",
      className: "input",
      placeholder: I.t("mem_search_placeholder"),
      "aria-label": I.t("mem_search_btn"),
    });
    const asOfInput = el("input", { type: "date", id: "mem-asof-input", className: "input" });
    const kSelect = el("select", { id: "mem-k-select", className: "select" },
      ...[10, 20, 50].map((n) => el("option", { value: String(n), textContent: I.t("mem_k_option", { n }) }))
    );
    const clearSearchBtn = el("button", {
      type: "button",
      className: "btn btn-ghost",
      hidden: true,
      textContent: I.t("mem_search_clear"),
      onclick: () => {
        searchInput.value = "";
        asOfInput.value = "";
        searchMode = false;
        clearSearchBtn.hidden = true;
        filterWrap.hidden = false;
        loadBrowse(true);
      },
    });

    const projectSelect = el("select", { id: "flt-project", className: "select" },
      el("option", { value: "__ALL__", textContent: I.t("mem_filter_all") }),
      ...groupsData.projects.map((p) => el("option", {
        value: p.name === "" ? "__EMPTY__" : p.name,
        textContent: `${p.name === "" ? I.t("mem_filter_no_project") : p.name} (${p.notes})`,
      }))
    );
    const madeBySelect = el("select", { id: "flt-madeby", className: "select" },
      el("option", { value: "", textContent: I.t("mem_filter_all") }),
      ...groupsData.made_by.map((m) => el("option", {
        value: m.name,
        textContent: `${I.formatToolActor(m.name)} (${m.notes})`,
      }))
    );
    const kindSelect = el("select", { id: "flt-kind", className: "select" },
      el("option", { value: "", textContent: I.t("mem_filter_all") }),
      el("option", { value: "note", textContent: I.t("mem_kind_note") }),
      el("option", { value: "decision", textContent: I.t("mem_kind_decision") })
    );
    const stateSelect = el("select", { id: "flt-state", className: "select" },
      el("option", { value: "", textContent: I.t("mem_filter_all") }),
      el("option", { value: "current", textContent: I.t("mem_state_current") }),
      el("option", { value: "replaced", textContent: I.t("mem_state_replaced") }),
      el("option", { value: "later", textContent: I.t("mem_state_later") })
    );
    const sinceInput = el("input", { type: "date", id: "flt-since", className: "input" });
    const untilInput = el("input", { type: "date", id: "flt-until", className: "input" });

    function applyFilterChange() {
      filters.project = projectSelect.value === "__ALL__" ? null : (projectSelect.value === "__EMPTY__" ? "" : projectSelect.value);
      filters.made_by = madeBySelect.value;
      filters.kind = kindSelect.value;
      filters.state = stateSelect.value;
      filters.since = sinceInput.value;
      filters.until = untilInput.value;
      const activeCount = [filters.project !== null, filters.made_by, filters.kind, filters.state, filters.since, filters.until].filter(Boolean).length;
      filterSummary.textContent = activeCount > 0 ? `${I.t("mem_filters_toggle")} (${activeCount})` : I.t("mem_filters_toggle");
      loadBrowse(true);
    }

    for (const ctrl of [projectSelect, madeBySelect, kindSelect, stateSelect, sinceInput, untilInput]) {
      ctrl.addEventListener("change", applyFilterChange);
    }

    const filterSummary = el("summary", { textContent: I.t("mem_filters_toggle") });
    const filterWrap = el("details", { className: "subtle-details" },
      filterSummary,
      el("div", { className: "subtle-details-body" },
        el("div", { className: "filter-grid" },
          el("div", { className: "field-group" }, el("label", { className: "field-label", for: "flt-project", textContent: I.t("mem_filter_project") }), projectSelect),
          el("div", { className: "field-group" }, el("label", { className: "field-label", for: "flt-madeby", textContent: I.t("mem_filter_made_by") }), madeBySelect),
          el("div", { className: "field-group" }, el("label", { className: "field-label", for: "flt-kind", textContent: I.t("mem_filter_kind") }), kindSelect),
          el("div", { className: "field-group" }, el("label", { className: "field-label", for: "flt-state", textContent: I.t("mem_filter_state") }), stateSelect),
          el("div", { className: "field-group" }, el("label", { className: "field-label", for: "flt-since", textContent: I.t("mem_filter_since") }), sinceInput),
          el("div", { className: "field-group" }, el("label", { className: "field-label", for: "flt-until", textContent: I.t("mem_filter_until") }), untilInput)
        ),
        el("div", { className: "plan-actions" },
          el("button", {
            type: "button",
            className: "btn btn-ghost btn-sm",
            textContent: I.t("mem_filter_reset"),
            onclick: () => {
              projectSelect.value = "__ALL__";
              madeBySelect.value = "";
              kindSelect.value = "";
              stateSelect.value = "";
              sinceInput.value = "";
              untilInput.value = "";
              applyFilterChange();
            },
          })
        )
      )
    );

    const searchBannerSlot = el("div", { className: "panel-stack" });
    const metaBar = el("div", { className: "list-meta-bar", id: "mem-count-bar" });
    const listEl = el("div", { className: "memory-list", id: "memory-list" });
    const moreSlot = el("div", { className: "action-row" });

    async function refreshAll() {
      try {
        const ov = await api("overview");
        updateTrashBadge(ov.memories.trashed);
      } catch (_) {}
      if (searchMode) await runSearch();
      else await loadBrowse(true);
    }

    function openNewSave() {
      openSaveModal({
        projects: groupsData.projects,
        onSaved: refreshAll,
        onOpenMemory: (id) => openMemoryDetail(id, { projects: groupsData.projects, onMutated: refreshAll }),
      });
    }

    function renderBrowseCard(n) {
      const badges = el("div", { className: "memory-badges" });
      if (n.project) badges.append(el("span", { className: "chip", textContent: n.project }));
      if (n.decision_key) badges.append(el("span", { className: "badge badge-accent", textContent: `${I.t("mem_badge_decision")}: ${n.decision_key}` }));
      if (n.state === "replaced") badges.append(el("span", { className: "badge badge-neutral", textContent: I.t("mem_badge_replaced") }));
      if (n.state === "later") badges.append(el("span", { className: "badge badge-warn", textContent: I.t("mem_badge_later") }));

      return el("button", {
        type: "button",
        className: "memory-card",
        dataset: { memoryId: n.id, memoryShort: n.short },
        onclick: () => openMemoryDetail(n.id, { projects: groupsData.projects, onMutated: refreshAll }),
      },
        el("div", { className: "memory-card-top" },
          badges,
          el("span", { className: "memory-date", textContent: n.day || I.formatDate(n.created_at) })
        ),
        // Rule 1: strictly textContent
        el("div", { className: "memory-snippet", textContent: n.text }),
        el("div", { className: "memory-card-foot" },
          el("span", { textContent: I.formatToolActor(n.made_by) }),
          n.source_ref ? el("span", { textContent: n.source_ref }) : null,
          n.length > 300 ? el("span", { textContent: I.t("mem_more_chars", { n: n.length.toLocaleString() }) }) : null
        )
      );
    }

    function hasActiveFilters() {
      return filters.project !== null || Boolean(filters.made_by || filters.kind || filters.state || filters.since || filters.until);
    }

    async function loadBrowse(reset = false) {
      if (!reset && loadingMore) return;
      const mySeq = reset ? ++browseSeq : browseSeq;
      if (!reset) loadingMore = true;
      searchBannerSlot.replaceChildren();
      if (reset) {
        browseCursor = null;
        shownCount = 0;
        listEl.replaceChildren(loadingBlock());
        moreSlot.replaceChildren();
      } else {
        moreSlot.replaceChildren(loadingBlock(I.t("mem_loading_more")));
      }
      try {
        const args = { limit: 50 };
        if (filters.project !== null) args.project = filters.project;
        if (filters.made_by) args.made_by = filters.made_by;
        if (filters.kind) args.kind = filters.kind;
        if (filters.state) args.state = filters.state;
        if (filters.since) args.since = filters.since;
        if (filters.until) args.until = filters.until;
        if (!reset && browseCursor) args.before = browseCursor;

        const res = await api("browse", args);
        if (isStale() || searchMode || mySeq !== browseSeq) return;
        if (reset) listEl.replaceChildren();
        const notes = res.notes || [];
        browseCursor = res.more || null;
        shownCount += notes.length;
        const matchedCount = typeof res.count === "number" ? res.count : shownCount;

        const leftText = hasActiveFilters()
          ? I.t("mem_filtered_summary", { count: matchedCount.toLocaleString(), notes: groupsData.notes.toLocaleString() })
          : I.t("mem_total_summary", { notes: matchedCount.toLocaleString(), decisions: groupsData.decisions.toLocaleString() });
        const rightText = matchedCount > shownCount
          ? I.t("mem_shown_of_count", { n: shownCount.toLocaleString(), count: matchedCount.toLocaleString() })
          : I.t("mem_shown_count", { n: shownCount.toLocaleString() });
        metaBar.replaceChildren(
          el("span", { id: "mem-matched-count", textContent: leftText }),
          el("span", { textContent: rightText })
        );

        if (shownCount === 0) {
          if (groupsData.notes === 0 && !hasActiveFilters()) {
            listEl.replaceChildren(emptyState(
              I.t("mem_empty_title"),
              I.t("mem_empty_body"),
              el("button", { type: "button", className: "btn btn-primary", textContent: I.t("mem_new_btn"), onclick: openNewSave })
            ));
          } else {
            listEl.replaceChildren(emptyState(I.t("mem_filtered_empty_title"), I.t("mem_filtered_empty_body")));
          }
          moreSlot.replaceChildren();
        } else {
          const frag = document.createDocumentFragment();
          for (const n of notes) frag.append(renderBrowseCard(n));
          listEl.append(frag);
          moreSlot.replaceChildren();
          if (browseCursor) {
            moreSlot.append(el("button", {
              type: "button",
              className: "btn btn-secondary",
              id: "mem-load-more-btn",
              textContent: I.t("mem_load_more"),
              onclick: () => loadBrowse(false),
            }));
          }
        }
      } catch (err) {
        if (mySeq !== browseSeq) return;
        if (reset) listEl.replaceChildren();
        moreSlot.replaceChildren();
        if (!C.state.over) searchBannerSlot.replaceChildren(errorBox(err, { onRetry: () => loadBrowse(reset) }));
      } finally {
        if (!reset && mySeq === browseSeq) loadingMore = false;
      }
    }

    function supportBadge(support) {
      const map = {
        answers: { cls: "badge-success", key: "mem_support_answers" },
        related: { cls: "badge-accent", key: "mem_support_related" },
        weak: { cls: "badge-warn", key: "mem_support_weak" },
        unchecked: { cls: "badge-neutral", key: "mem_support_unchecked" },
      };
      const info = map[support] || map.unchecked;
      return el("span", { className: `badge ${info.cls}`, textContent: I.t(info.key) });
    }

    async function runSearch() {
      const q = searchInput.value.trim();
      if (!q) {
        searchMode = false;
        clearSearchBtn.hidden = true;
        filterWrap.hidden = false;
        await loadBrowse(true);
        return;
      }
      searchMode = true;
      clearSearchBtn.hidden = false;
      filterWrap.hidden = true;
      searchBannerSlot.replaceChildren();
      moreSlot.replaceChildren();
      listEl.replaceChildren(loadingBlock());

      try {
        const args = { question: q, k: Number(kSelect.value) || 10 };
        if (asOfInput.value) args.as_of = asOfInput.value;
        const res = await api("search", args);
        if (isStale() || !searchMode) return;

        const hits = res.results || [];
        const externalUsed = hits.some((h) => h.support && h.support !== "unchecked");
        const modeText = res.search === "words+meaning" ? I.t("mem_search_mode_both") : I.t("mem_search_mode_words");
        searchBannerSlot.append(
          callout("info", null, [
            el("p", { textContent: I.t("mem_search_notice") }),
            el("p", { className: "muted-text", textContent: modeText }),
            externalUsed ? el("p", { className: "muted-text", textContent: I.t("mem_search_external_used") }) : null,
          ])
        );
        if (res.degraded && res.degraded.length) {
          const parts = res.degraded.map((d) => I.t(`mem_degraded_${d}`) || d).join(", ");
          searchBannerSlot.append(callout("warn", null, I.t("mem_search_degraded", { parts })));
        }
        if (res.left_out && res.left_out > 0) {
          searchBannerSlot.append(el("p", { className: "muted-text", textContent: I.t("mem_search_left_out", { n: res.left_out }) }));
        }

        metaBar.replaceChildren(el("span", { textContent: I.t("mem_shown_count", { n: hits.length }) }));

        if (hits.length === 0) {
          listEl.replaceChildren(emptyState(I.t("mem_search_empty_title"), I.t("mem_search_empty_body")));
        } else {
          const frag = document.createDocumentFragment();
          for (const hit of hits) {
            // Note: contract says never display `score`
            const badges = el("div", { className: "memory-badges" },
              supportBadge(hit.support),
              hit.project ? el("span", { className: "chip", textContent: hit.project }) : null,
              hit.decision_key ? el("span", { className: "badge badge-accent", textContent: `${I.t("mem_badge_decision")}: ${hit.decision_key}` }) : null
            );
            const factItems = el("ul", { className: "search-fact-list" },
              ...(hit.facts || []).map((f) => el("li", { className: "search-fact-item" },
                f.context ? el("span", { className: "search-fact-ctx", textContent: f.context }) : null,
                el("span", { textContent: f.text })
              ))
            );
            frag.append(
              el("button", {
                type: "button",
                className: "memory-card",
                dataset: { memoryId: hit.id, memoryShort: hit.short },
                onclick: () => openMemoryDetail(hit.id, { projects: groupsData.projects, onMutated: refreshAll }),
              },
                el("div", { className: "memory-card-top" },
                  badges,
                  el("span", { className: "memory-date", textContent: I.formatDate(hit.since) })
                ),
                factItems,
                el("div", { className: "memory-card-foot" },
                  el("span", { textContent: I.formatToolActor(hit.saved_by) }),
                  hit.source_ref ? el("span", { textContent: hit.source_ref }) : null
                )
              )
            );
          }
          listEl.replaceChildren(frag);
        }
      } catch (err) {
        listEl.replaceChildren();
        if (!C.state.over) searchBannerSlot.replaceChildren(errorBox(err, { onRetry: runSearch }));
      }
    }

    searchInput.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") {
        ev.preventDefault();
        runSearch();
      }
    });

    const header = el("div", { className: "page-header" },
      el("h2", { className: "page-title", textContent: I.t("mem_title") }),
      el("button", {
        type: "button",
        className: "btn btn-primary",
        id: "mem-new-btn",
        onclick: openNewSave,
      }, svgIcon("plus", 16), I.t("mem_new_btn"))
    );

    const searchBar = el("div", { className: "search-bar" },
      el("div", { className: "search-input-row" },
        searchInput,
        el("button", { type: "button", className: "btn btn-primary", id: "mem-search-btn", onclick: runSearch }, svgIcon("search", 16), I.t("mem_search_btn")),
        clearSearchBtn
      ),
      el("div", { className: "search-opts-row" },
        el("div", { className: "field-group" },
          el("label", { className: "field-label", for: "mem-asof-input", textContent: I.t("mem_as_of_label") }),
          asOfInput
        ),
        el("div", { className: "field-group" },
          el("label", { className: "field-label", for: "mem-k-select", textContent: I.t("mem_k_label") }),
          kSelect
        )
      )
    );

    container.replaceChildren(header, searchBar, filterWrap, searchBannerSlot, metaBar, listEl, moreSlot);
    await loadBrowse(true);
  }

  // ------------------------------------------------------------------ Admin Tab 3: Trash & Purge
  function openPurgeModal(noteId, { onPurged }) {
    let wholeText = false;
    let currentPlan = null;

    const errSlot = el("div", { className: "error-slot" });
    const planSlot = el("div", { className: "panel-stack" });

    const confirmCheck = el("input", {
      type: "checkbox",
      id: "purge-confirm-checkbox",
      onchange: () => {
        purgeBtn.disabled = !confirmCheck.checked || !currentPlan;
      },
    });
    const purgeBtn = el("button", {
      type: "button",
      className: "btn btn-danger",
      id: "purge-confirm-btn",
      disabled: true,
      textContent: I.t("purge_confirm_btn"),
      onclick: executePurge,
    });

    async function loadPlan({ keepError = false } = {}) {
      if (!keepError) errSlot.replaceChildren();
      confirmCheck.checked = false;
      purgeBtn.disabled = true;
      planSlot.replaceChildren(loadingBlock());
      try {
        const p = await api("purge.plan", { id: noteId, whole: wholeText });
        currentPlan = p;
        const hasTruncated = !wholeText && (p.notes || []).some((n) => (n.text || "").endsWith("…"));
        setChildren(planSlot,
          callout("danger", null, I.t("purge_danger_banner", { n: (p.notes || []).length })),
          el("ul", { className: "fact-list" },
            ...(p.notes || []).map((n) => el("li", { className: "fact-row" },
              n.decision_key ? el("span", { className: "badge badge-accent", textContent: n.decision_key }) : null,
              el("span", { className: "trash-note-text", textContent: n.text })
            ))
          ),
          hasTruncated
            ? el("button", {
                type: "button",
                className: "btn btn-ghost btn-sm",
                textContent: I.t("trash_show_whole"),
                onclick: () => { wholeText = true; loadPlan(); },
              })
            : null,
          el("p", { className: "muted-text", textContent: I.t("purge_backup_note", { keep: C.state.backupKeep || 7 }) }),
          el("label", { className: "check-label check-label-danger" },
            confirmCheck,
            el("span", { textContent: I.t("purge_confirm_check") })
          )
        );
      } catch (err) {
        planSlot.replaceChildren();
        if (!C.state.over) errSlot.replaceChildren(errorBox(err, { onRetry: loadPlan }));
      }
    }

    async function executePurge() {
      if (!currentPlan || !confirmCheck.checked) return;
      errSlot.replaceChildren();
      purgeBtn.disabled = true;
      try {
        const res = await api("purge", { id: noteId, for_good: true, approval: currentPlan.approval });
        closeModal();
        const msg = I.t("purge_done_toast", { n: (res.notes || []).length }) + (res.cleaned === false ? " " + I.t("purge_not_cleaned_note") : "");
        toast(msg, { tone: "info" });
        if (onPurged) await onPurged();
      } catch (err) {
        if (C.state.over) return;
        if (err.answer && err.answer.code === "changed") {
          errSlot.replaceChildren(callout("warn", null, I.t("plan_changed_notice")));
          await loadPlan({ keepError: true });
        } else {
          errSlot.replaceChildren(errorBox(err));
          purgeBtn.disabled = !confirmCheck.checked;
        }
      }
    }

    openModal({
      title: I.t("purge_title"),
      tone: "danger",
      body: el("div", { className: "panel-stack" }, errSlot, planSlot),
      footer: el("div", { className: "action-row" },
        el("button", { type: "button", className: "btn btn-ghost", textContent: I.t("action_cancel"), onclick: () => closeModal() }),
        purgeBtn
      ),
    });
    loadPlan();
  }

  async function renderTrashTab(container, { updateTrashBadge, onGoSetup, isStale = () => false }) {
    let whole = false;

    async function load() {
      if (isStale()) return;
      container.replaceChildren(loadingBlock());
      let data;
      try {
        data = await api("trash", { whole });
      } catch (err) {
        if (isStale()) return;
        if (isDatabaseNotReady(err)) {
          renderNeedsSetupCard(container, onGoSetup);
          return;
        }
        container.replaceChildren();
        if (!C.state.over) container.append(errorBox(err, { onRetry: load }));
        return;
      }
      if (isStale()) return;

      const notes = data.notes || [];
      const daysLimit = data.days || 30;
      updateTrashBadge(notes.length);

      const hasTruncated = !whole && notes.some((n) => (n.text || "").endsWith("…"));
      const header = el("div", { className: "page-header" },
        el("div", {},
          el("h2", { className: "page-title", textContent: I.t("trash_title") }),
          el("p", { className: "page-subtitle", textContent: I.t("trash_subtitle", { days: daysLimit }) })
        ),
        hasTruncated
          ? el("button", {
              type: "button",
              className: "btn btn-secondary btn-sm",
              textContent: I.t("trash_show_whole"),
              onclick: () => { whole = true; load(); },
            })
          : null
      );

      if (notes.length === 0) {
        container.replaceChildren(header, emptyState(I.t("trash_empty_title"), I.t("trash_empty_body", { days: daysLimit })));
        return;
      }

      // Group by trashed_at (same trashed_at = forgotten together, restored/purged together)
      const groups = new Map();
      for (const n of notes) {
        const key = n.trashed_at || n.id;
        if (!groups.has(key)) groups.set(key, []);
        groups.get(key).push(n);
      }

      const batchCards = [];
      for (const [trashedAt, items] of groups.entries()) {
        const first = items[0];
        const ageDays = Math.max(0, Math.floor((Date.now() - new Date(trashedAt).getTime()) / 86400000));
        const leftDays = Math.max(0, daysLimit - ageDays);

        const restoreBtn = el("button", {
          type: "button",
          className: "btn btn-secondary btn-sm",
          textContent: I.t("trash_restore_btn"),
          onclick: async () => {
            restoreBtn.disabled = true;
            try {
              const res = await api("unforget", { id: first.id });
              toast(I.t("trash_restored_toast", { n: (res.notes || []).length }), { tone: "success" });
              await load();
            } catch (err) {
              if (!C.state.over) toast(I.formatReason(err.answer || err), { tone: "danger" });
              restoreBtn.disabled = false;
            }
          },
        });

        const purgeBtn = el("button", {
          type: "button",
          className: "btn btn-danger-outline btn-sm",
          textContent: I.t("trash_purge_btn"),
          onclick: () => openPurgeModal(first.id, { onPurged: load }),
        });

        batchCards.push(
          el("article", { className: "batch-card" },
            el("div", { className: "batch-head" },
              el("div", { className: "memory-badges" },
                el("span", { className: "muted-text", textContent: I.t("trash_batch_header", { at: I.formatDateTime(trashedAt), left: leftDays }) }),
                items.length > 1 ? el("span", { className: "badge badge-neutral", textContent: I.t("trash_batch_count", { n: items.length }) }) : null
              ),
              el("div", { className: "action-row" }, restoreBtn, purgeBtn)
            ),
            el("div", { className: "batch-notes" },
              ...items.map((item) =>
                el("div", { className: "trash-note-item" },
                  el("div", { className: "memory-badges" },
                    el("code", { className: "mono-inline", textContent: item.short }),
                    item.decision_key ? el("span", { className: "badge badge-accent", textContent: item.decision_key }) : null
                  ),
                  el("p", { className: "trash-note-text", textContent: item.text })
                )
              )
            )
          )
        );
      }

      container.replaceChildren(header, el("div", { className: "panel-stack" }, ...batchCards));
    }

    await load();
  }

  // ------------------------------------------------------------------ Admin Tab 4: Backups & Restore
  function openRestoreModal(backupName, { onRestored }) {
    let asItWas = false;
    let currentPlan = null;
    let unsub = null;

    const errSlot = el("div", { className: "error-slot" });
    const bodySlot = el("div", { className: "panel-stack" });

    const confirmCheck = el("input", {
      type: "checkbox",
      id: "restore-confirm-checkbox",
      onchange: () => {
        restoreBtn.disabled = !confirmCheck.checked || !currentPlan;
      },
    });
    const restoreBtn = el("button", {
      type: "button",
      className: "btn btn-danger",
      id: "restore-confirm-btn",
      disabled: true,
      textContent: I.t("restore_confirm_btn"),
      onclick: executeRestore,
    });
    const cancelBtn = el("button", {
      type: "button",
      className: "btn btn-ghost",
      textContent: I.t("action_cancel"),
      onclick: () => closeModal(),
    });
    const footer = el("div", { className: "action-row" }, cancelBtn, restoreBtn);

    function renderRestoreJob(job) {
      const stepsOrder = ["stopping", "unpacked", "compared", "kept", "done"];
      const seen = new Set((job.events || []).map((e) => e.what));

      const evList = el("ul", { className: "check-events-list" },
        ...stepsOrder.map((st) => {
          const hit = seen.has(st);
          return el("li", { className: "check-event" },
            el("div", { className: "check-event-head" },
              el("span", { className: `badge ${hit ? "badge-success" : "badge-neutral"}`, textContent: hit ? I.t("status_done") : I.t("status_open") }),
              el("span", { textContent: I.t(`restore_ev_${st}`) })
            )
          );
        })
      );

      if (isJobActive(job)) {
        bodySlot.replaceChildren(
          callout("warn", I.t("restore_running_title"), I.t("restore_running_note")),
          loadingBlock(I.t("restore_running_title")),
          evList
        );
      } else if (job.state === "done" && job.result) {
        C.state.modalLocked = false;
        const r = job.result;
        setChildren(bodySlot,
          callout("success", I.t("restore_done_title"), [
            el("p", { textContent: I.t("restore_done_body", { notes: r.notes, decisions: r.decisions, trashed: r.trashed }) }),
            r.kept ? el("div", { className: "kv-row" },
              el("span", { className: "kv-key", textContent: I.t("backups_folder_label") }),
              el("div", { className: "kv-val" }, pathDisplay(r.kept))
            ) : null,
          ]),
          r.warning ? callout("warn", null, I.formatReason(r.warning)) : null,
          evList
        );
        footer.replaceChildren(el("button", {
          type: "button",
          className: "btn btn-primary",
          textContent: I.t("action_close"),
          onclick: () => closeModal(),
        }));
        if (onRestored) onRestored();
      } else if (job.state === "failed") {
        C.state.modalLocked = false;
        errSlot.replaceChildren(errorBox(job.error));
        bodySlot.replaceChildren(evList);
        footer.replaceChildren(el("button", {
          type: "button",
          className: "btn btn-secondary",
          textContent: I.t("action_close"),
          onclick: () => closeModal(),
        }));
      }
    }

    async function loadPlan({ keepError = false } = {}) {
      if (!keepError) errSlot.replaceChildren();
      confirmCheck.checked = false;
      restoreBtn.disabled = true;
      bodySlot.replaceChildren(loadingBlock());
      try {
        const p = await api("restore.plan", { name: backupName, as_it_was: asItWas });
        currentPlan = p;

        const asItWasToggle = el("input", {
          type: "checkbox",
          checked: asItWas,
          onchange: () => {
            asItWas = asItWasToggle.checked;
            loadPlan();
          },
        });

        bodySlot.replaceChildren(
          callout("danger", null, I.t("restore_danger_banner", { name: p.name })),
          el("div", { className: "plan-box" },
            el("div", { className: "kv-row" },
              el("span", { className: "kv-key", textContent: I.t("restore_made_label") }),
              el("span", { className: "kv-val", textContent: I.formatDateTime(p.made) })
            ),
            el("p", { className: "plan-summary", textContent: I.t("restore_after_summary", { notes: p.notes, trashed: p.trashed }) }),
            p.lost > 0
              ? callout("warn", null, I.t("restore_lost_warn", { lost: p.lost }))
              : el("p", { className: "muted-text", textContent: I.t("restore_no_lost") }),
            !p.as_it_was && p.deleted_again > 0
              ? el("p", { className: "muted-text", textContent: I.t("restore_deleted_info", { n: p.deleted_again }) })
              : null,
            p.as_it_was && p.comes_back > 0
              ? el("p", { className: "muted-text", textContent: I.t("restore_comes_back_info", { n: p.comes_back }) })
              : null,
            p.as_made === false ? callout("warn", null, I.t("restore_no_record_warn")) : null,
            p.other_memory ? callout("warn", null, I.t("restore_other_memory_warn")) : null,
            el("label", { className: "check-label" },
              asItWasToggle,
              el("span", { textContent: I.t("restore_as_it_was_label") })
            )
          ),
          el("label", { className: "check-label check-label-danger" },
            confirmCheck,
            el("span", { textContent: I.t("restore_confirm_check") })
          )
        );
      } catch (err) {
        bodySlot.replaceChildren();
        if (C.state.over) return;
        errSlot.replaceChildren(errorBox(err));
        if (err.answer && err.answer.reason === "removals_unknown" && !asItWas) {
          bodySlot.append(el("button", {
            type: "button",
            className: "btn btn-secondary",
            textContent: I.t("restore_removals_unknown_btn"),
            onclick: () => { asItWas = true; loadPlan(); },
          }));
        }
      }
    }

    async function executeRestore() {
      if (!currentPlan || !confirmCheck.checked) return;
      errSlot.replaceChildren();
      restoreBtn.disabled = true;
      cancelBtn.hidden = true;
      C.state.modalLocked = true;
      try {
        const res = await api("restore", { name: backupName, as_it_was: asItWas, approval: currentPlan.approval });
        if (res.job) {
          renderRestoreJob(res.job);
          ensureJobFollow(res.job);
        }
      } catch (err) {
        C.state.modalLocked = false;
        cancelBtn.hidden = false;
        if (C.state.over) return;
        if (err.answer && err.answer.code === "changed") {
          errSlot.replaceChildren(callout("warn", null, I.t("plan_changed_notice")));
          await loadPlan({ keepError: true });
        } else {
          errSlot.replaceChildren(errorBox(err));
          restoreBtn.disabled = !confirmCheck.checked;
        }
      }
    }

    unsub = C.onJob((job) => {
      if (!bodySlot.isConnected) {
        if (unsub) unsub();
        return;
      }
      if (job && job.kind === "restore") {
        renderRestoreJob(job);
      }
    });

    openModal({
      title: I.t("restore_title"),
      tone: "danger",
      body: el("div", { className: "panel-stack" }, errSlot, bodySlot),
      footer,
      onClose: () => { if (unsub) unsub(); },
    });
    loadPlan();
  }

  async function renderBackupsTab(container, { onGoSetup, isStale = () => false } = {}) {
    container.replaceChildren(loadingBlock());
    let data;
    try {
      data = await api("backups");
    } catch (err) {
      if (isStale()) return;
      if (isDatabaseNotReady(err)) {
        renderNeedsSetupCard(container, onGoSetup);
        return;
      }
      container.replaceChildren();
      if (!C.state.over) container.append(errorBox(err, { onRetry: () => renderBackupsTab(container, { onGoSetup, isStale }) }));
      return;
    }
    if (isStale()) return;

    if (typeof data.keep === "number") C.state.backupKeep = data.keep;
    const header = el("div", { className: "page-header" },
      el("div", {},
        el("h2", { className: "page-title", textContent: I.t("bk_title") }),
        el("p", { className: "page-subtitle", textContent: I.t("bk_subtitle") })
      )
    );

    const summary = el("div", { className: "plan-box" },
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
      data.not_counted && data.not_counted.length
        ? callout("warn", null, I.t("backups_not_counted_warn", { count: data.not_counted.length, files: data.not_counted.join(", ") }))
        : null
    );

    const list = data.backups || [];
    const listSection = list.length === 0
      ? emptyState(I.t("bk_empty_title"), I.t("bk_empty_body"))
      : el("div", { className: "panel-stack" },
          ...list.map((b) => {
            const isBad = Boolean(b.wrong) || b.whole === false;
            const whyKey = b.why === "before-restore" ? "bk_why_before_restore"
              : b.why === "before-upgrade" ? "bk_why_before_upgrade"
              : "bk_why_daily";
            const statusCls = isBad ? "badge-danger" : b.made_here ? "badge-success" : "badge-warn";
            const statusText = isBad ? I.t("bk_badge_bad") : b.made_here ? I.t("bk_badge_ok") : I.t("bk_badge_unverified");

            return el("article", { className: `backup-row ${isBad ? "is-bad" : ""}` },
              el("div", { className: "backup-info" },
                el("div", { className: "backup-title-row" },
                  el("code", { className: "mono-inline", textContent: b.name }),
                  el("span", { className: `badge ${statusCls}`, textContent: statusText }),
                  el("span", { className: "badge badge-neutral", textContent: I.t(whyKey) })
                ),
                el("span", { className: "muted-text", textContent: `${b.day} · ${I.formatBytes(b.bytes)}` }),
                b.wrong ? el("p", { className: "callout-msg", textContent: I.formatReason(b.wrong) }) : null
              ),
              el("button", {
                type: "button",
                className: `btn ${isBad ? "btn-ghost" : "btn-secondary"} btn-sm`,
                textContent: I.t("bk_restore_btn"),
                onclick: () => openRestoreModal(b.name, { onRestored: () => renderBackupsTab(container, { onGoSetup, isStale }) }),
              })
            );
          })
        );

    setChildren(container,
      header,
      data.trouble ? errorBox(data.trouble) : null,
      summary,
      listSection
    );
  }

  // ------------------------------------------------------------------ Admin Tab 5: Settings
  function renderSettingsTab(container, { onGoSetup }) {
    const header = el("div", { className: "page-header" },
      el("div", {},
        el("h2", { className: "page-title", textContent: I.t("settings_title") }),
        el("p", { className: "page-subtitle", textContent: I.t("settings_subtitle") })
      )
    );

    const sections = [
      { title: I.t("setup_step_database"), desc: I.t("db_desc"), body: S.renderDatabasePanel({ mode: "settings" }) },
      { title: I.t("setup_step_tools"), desc: I.t("tools_desc"), body: S.renderToolsPanel({ mode: "settings" }) },
      { title: I.t("setup_step_model"), desc: I.t("model_desc"), body: S.renderModelPanel({ mode: "settings" }) },
      { title: I.t("setup_step_checker"), desc: I.t("checker_desc"), body: S.renderCheckerPanel({ mode: "settings" }) },
      {
        title: I.t("setup_step_try"),
        desc: I.t("try_desc"),
        body: S.renderCheckPanel({
          onJumpStep: (step) => {
            C.state.setupStep = step;
            onGoSetup();
          },
        }),
      },
    ];

    const wizardCard = el("section", { className: "card" },
      el("div", { className: "card-head" },
        el("div", {},
          el("h3", { className: "card-title", textContent: I.t("settings_wizard_card_title") }),
          el("p", { className: "muted-text", textContent: I.t("settings_wizard_card_desc") })
        ),
        el("button", { type: "button", className: "btn btn-secondary", textContent: I.t("action_go_setup"), onclick: onGoSetup })
      )
    );

    container.replaceChildren(
      header,
      wizardCard,
      ...sections.map((sec) =>
        el("section", { className: "card" },
          el("div", {},
            el("h3", { className: "card-title", textContent: sec.title }),
            el("p", { className: "muted-text", textContent: sec.desc })
          ),
          sec.body
        )
      )
    );
  }

  // ------------------------------------------------------------------ Admin Shell
  async function renderAdminView(container, { onGoSetup }) {
    const shell = el("div", { className: "admin-shell", id: "admin-shell" });
    const sidebar = el("nav", { className: "admin-sidebar", "aria-label": I.t("nav_admin_label") });
    const content = el("div", { className: "admin-content", id: "admin-content" });
    let trashCount = null;
    let tabSeq = 0;

    function updateTrashBadge(n) {
      trashCount = typeof n === "number" ? n : null;
      const badge = sidebar.querySelector("#admin-trash-count");
      if (badge) {
        badge.textContent = trashCount ? String(trashCount) : "";
        badge.hidden = !trashCount;
      }
    }

    function goTab(tabId) {
      C.state.adminTab = tabId;
      drawSidebar();
      drawTab();
    }

    function drawSidebar() {
      sidebar.replaceChildren(
        ...ADMIN_TABS.map((tab) => {
          const active = C.state.adminTab === tab.id;
          return el("button", {
            type: "button",
            className: `admin-nav-btn ${active ? "is-active" : ""}`,
            id: `admin-nav-${tab.id}`,
            "aria-current": active ? "page" : null,
            onclick: () => goTab(tab.id),
          },
            svgIcon(tab.icon, 17),
            el("span", { textContent: I.t(tab.key) }),
            tab.id === "trash"
              ? el("span", {
                  id: "admin-trash-count",
                  className: "admin-nav-count",
                  hidden: !trashCount,
                  textContent: trashCount ? String(trashCount) : "",
                })
              : null
          );
        })
      );
    }

    async function drawTab() {
      const mySeq = ++tabSeq;
      const isStale = () => mySeq !== tabSeq || !content.isConnected;
      const tab = C.state.adminTab;
      if (tab === "overview") await renderOverviewTab(content, { goTab, updateTrashBadge, onGoSetup, isStale });
      else if (tab === "memories") await renderMemoriesTab(content, { updateTrashBadge, onGoSetup, isStale });
      else if (tab === "trash") await renderTrashTab(content, { updateTrashBadge, onGoSetup, isStale });
      else if (tab === "backups") await renderBackupsTab(content, { onGoSetup, isStale });
      else if (tab === "settings") renderSettingsTab(content, { onGoSetup });
    }

    shell.append(sidebar, content);
    container.replaceChildren(shell);
    drawSidebar();
    await drawTab();
  }

  global.MD_ADMIN = {
    renderAdminView,
    openMemoryDetail,
    openSaveModal,
  };
})(window);
