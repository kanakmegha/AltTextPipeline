/**
 * Settings Page — System Prompts Manager
 * Allows users to define custom system prompts and select which one is active
 * for AI alt-text generation and revision.
 */

function escapeHtml(str) {
  if (!str) return "";
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#039;");
}

export function initSystemPromptsSettings() {
  const listEl = document.getElementById("systemPromptsList");
  const statusBadgeEl = document.getElementById("systemPromptActiveBadge");
  const nameInput = document.getElementById("systemPromptNameInput");
  const textInput = document.getElementById("systemPromptTextInput");
  const activateCheckbox = document.getElementById("systemPromptActivateCheckbox");
  const saveBtn = document.getElementById("systemPromptSaveBtn");
  const cancelEditBtn = document.getElementById("systemPromptCancelEditBtn");
  const formHeading = document.getElementById("systemPromptFormTitle");
  const feedbackEl = document.getElementById("systemPromptFeedback");

  if (!listEl || !saveBtn) return;

  let state = {
    defaultPrompt: "",
    prompts: [],
    activePromptId: null,
    editingId: null,
  };

  function showFeedback(msg, isError = false) {
    if (!feedbackEl) return;
    feedbackEl.textContent = msg;
    feedbackEl.style.display = "block";
    feedbackEl.style.color = isError ? "#fca5a5" : "#86efac";
  }

  function resetForm() {
    state.editingId = null;
    if (nameInput) nameInput.value = "";
    if (textInput) textInput.value = "";
    if (activateCheckbox) {
      activateCheckbox.checked = true;
      activateCheckbox.parentElement.style.display = "inline-flex";
    }
    if (formHeading) formHeading.textContent = "Create New System Prompt";
    if (saveBtn) saveBtn.textContent = "Save System Prompt";
    if (cancelEditBtn) cancelEditBtn.style.display = "none";
  }

  function render() {
    const activeCustom = state.prompts.find((p) => p.id === state.activePromptId);
    if (statusBadgeEl) {
      statusBadgeEl.textContent = activeCustom
        ? `Active: ${activeCustom.name}`
        : "Active: Built-in Default";
    }

    const defaultIsActive = !activeCustom;
    const cards = [];

    cards.push(`
      <div class="designer-step-card" style="margin-bottom: 10px; border-color: ${defaultIsActive ? "rgba(99, 102, 241, 0.8)" : "rgba(148, 163, 184, 0.25)"};">
        <div style="display: flex; justify-content: space-between; align-items: center; gap: 10px; margin-bottom: 6px;">
          <div>
            <strong>Built-in Default</strong>
            <span class="status-pill ${defaultIsActive ? "matched" : "review"}" style="margin-left: 8px;">
              ${defaultIsActive ? "✓ Active" : "Inactive"}
            </span>
          </div>
          <div>
            ${defaultIsActive ? "" : `<button type="button" class="btn-primary btn-sm sys-prompt-activate" data-id="default">Set Active</button>`}
          </div>
        </div>
        <pre style="white-space: pre-wrap; margin: 0; font-size: 12px; color: #cbd5e1; max-height: 110px; overflow-y: auto;">${escapeHtml(state.defaultPrompt)}</pre>
      </div>
    `);

    for (const p of state.prompts) {
      const isActive = p.id === state.activePromptId;
      cards.push(`
        <div class="designer-step-card" style="margin-bottom: 10px; border-color: ${isActive ? "rgba(99, 102, 241, 0.8)" : "rgba(148, 163, 184, 0.25)"};">
          <div style="display: flex; justify-content: space-between; align-items: center; gap: 10px; margin-bottom: 6px; flex-wrap: wrap;">
            <div>
              <strong>${escapeHtml(p.name)}</strong>
              <span class="status-pill ${isActive ? "matched" : "review"}" style="margin-left: 8px;">
                ${isActive ? "✓ Active" : "Inactive"}
              </span>
            </div>
            <div style="display: flex; gap: 6px;">
              ${isActive ? "" : `<button type="button" class="btn-primary btn-sm sys-prompt-activate" data-id="${escapeHtml(p.id)}">Set Active</button>`}
              <button type="button" class="btn-secondary btn-sm sys-prompt-edit" data-id="${escapeHtml(p.id)}">Edit</button>
              <button type="button" class="btn-secondary btn-sm sys-prompt-delete" data-id="${escapeHtml(p.id)}" style="color: #fca5a5;">Delete</button>
            </div>
          </div>
          <pre style="white-space: pre-wrap; margin: 0; font-size: 12px; color: #cbd5e1; max-height: 110px; overflow-y: auto;">${escapeHtml(p.prompt_text)}</pre>
        </div>
      `);
    }

    listEl.innerHTML = cards.join("");

    listEl.querySelectorAll(".sys-prompt-activate").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const pid = btn.dataset.id;
        await activatePrompt(pid);
      });
    });

    listEl.querySelectorAll(".sys-prompt-edit").forEach((btn) => {
      btn.addEventListener("click", () => {
        const p = state.prompts.find((item) => item.id === btn.dataset.id);
        if (!p) return;
        state.editingId = p.id;
        if (nameInput) nameInput.value = p.name;
        if (textInput) textInput.value = p.prompt_text;
        if (activateCheckbox && activateCheckbox.parentElement) {
          activateCheckbox.parentElement.style.display = "none";
        }
        if (formHeading) formHeading.textContent = `Edit System Prompt: ${p.name}`;
        if (saveBtn) saveBtn.textContent = "Update System Prompt";
        if (cancelEditBtn) cancelEditBtn.style.display = "inline-flex";
      });
    });

    listEl.querySelectorAll(".sys-prompt-delete").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const pid = btn.dataset.id;
        await deletePrompt(pid);
      });
    });
  }

  async function loadPrompts() {
    try {
      const res = await fetch("/api/settings/system-prompts", { credentials: "include" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      state.defaultPrompt = data.default_prompt || "";
      state.prompts = data.prompts || [];
      state.activePromptId = data.active_prompt_id || null;
      render();
    } catch (err) {
      showFeedback(`Failed to load system prompts: ${err.message}`, true);
    }
  }

  async function activatePrompt(promptId) {
    try {
      const res = await fetch(`/api/settings/system-prompts/${encodeURIComponent(promptId)}/activate`, {
        method: "POST",
        credentials: "include",
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail || `HTTP ${res.status}`);
      }
      await loadPrompts();
      showFeedback("Active system prompt updated.");
    } catch (err) {
      showFeedback(`Could not activate prompt: ${err.message}`, true);
    }
  }

  async function deletePrompt(promptId) {
    try {
      const res = await fetch(`/api/settings/system-prompts/${encodeURIComponent(promptId)}`, {
        method: "DELETE",
        credentials: "include",
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail || `HTTP ${res.status}`);
      }
      if (state.editingId === promptId) resetForm();
      await loadPrompts();
      showFeedback("System prompt deleted.");
    } catch (err) {
      showFeedback(`Could not delete prompt: ${err.message}`, true);
    }
  }

  saveBtn.addEventListener("click", async () => {
    const name = (nameInput ? nameInput.value : "").trim();
    const promptText = (textInput ? textInput.value : "").trim();
    const activate = activateCheckbox ? Boolean(activateCheckbox.checked) : false;

    if (!name) {
      showFeedback("Please enter a prompt name.", true);
      return;
    }
    if (!promptText) {
      showFeedback("Please enter the system prompt text.", true);
      return;
    }

    saveBtn.disabled = true;
    try {
      const isEditing = Boolean(state.editingId);
      const url = isEditing
        ? `/api/settings/system-prompts/${encodeURIComponent(state.editingId)}`
        : "/api/settings/system-prompts";
      const method = isEditing ? "PUT" : "POST";
      const payload = isEditing ? { name, prompt_text: promptText } : { name, prompt_text: promptText, activate };

      const res = await fetch(url, {
        method,
        headers: { "Content-Type": "application/json" },
        credentials: "include",
        body: JSON.stringify(payload),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail || `HTTP ${res.status}`);
      }
      resetForm();
      await loadPrompts();
      showFeedback(isEditing ? "System prompt updated." : "System prompt saved.");
    } catch (err) {
      showFeedback(`Failed to save system prompt: ${err.message}`, true);
    } finally {
      saveBtn.disabled = false;
    }
  });

  if (cancelEditBtn) {
    cancelEditBtn.addEventListener("click", () => {
      resetForm();
    });
  }

  loadPrompts();
}
