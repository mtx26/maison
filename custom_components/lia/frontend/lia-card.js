// Lia's card: the conversation with Lia and what the services show in it (display blocks).
// Lia knows no service: a block is drawn by the element its service's integration defines
// (block.element), else by its text; an action says its words in the conversation (the actions
// of earlier replies are disabled once a new message is sent).
// Messages go through Assist (conversation/process, Lia's agent); a reply's blocks come with it
// (speech extra_data.display). When it opens, it shows the person's earlier messages that Lia
// remembers (lia/history), text only: Assist's dialog shows none.

const DEFAULT_AGENT = "conversation.lia_assistant";

class LiaCard extends HTMLElement {
  setConfig(config) {
    this._config = { title: "Lia", ...config, agent_id: config.agent_id || DEFAULT_AGENT };
    this._messages = [];
    this._historyAsked = false;
    this._conversationId = null;
    this._elements = [];
    if (!this.shadowRoot) this.attachShadow({ mode: "open" });
    this._build();
  }

  set hass(hass) {
    this._hass = hass;
    for (const element of this._elements) element.hass = hass;
    if (!this._historyAsked) {
      this._historyAsked = true;
      this._showHistory();
    }
  }

  async _showHistory() {
    const { messages } = await this._hass.callWS({ type: "lia/history" });
    const earlier = (messages || []).map((message) => ({
      role: message.role === "user" ? "user" : "assistant",
      text: message.content,
      display: [],
    }));
    this._messages.unshift(...earlier);
    this._log.prepend(...earlier.map((message) => this._render(message)));
    this._log.scrollTop = this._log.scrollHeight;
  }

  getCardSize() {
    return 6;
  }

  // The card picker (« Ajouter une carte ») adds it with this configuration and edits it with
  // Home Assistant's own form.
  static getStubConfig() {
    return { title: "Lia" };
  }

  static getConfigForm() {
    return {
      schema: [
        { name: "title", selector: { text: {} } },
        { name: "agent_id", selector: { entity: { domain: "conversation" } } },
      ],
      computeLabel: (field) => ({ title: "Titre", agent_id: "Agent de conversation" })[field.name],
    };
  }

  async send(text) {
    const said = (text || "").trim();
    if (!said || !this._hass) return;
    for (const button of this._log.querySelectorAll(".actions button")) button.disabled = true;
    this._add({ role: "user", text: said, display: [] });
    this._setBusy(true);
    try {
      const result = await this._hass.callWS({
        type: "conversation/process",
        text: said,
        agent_id: this._config.agent_id,
        conversation_id: this._conversationId,
      });
      this._conversationId = result.conversation_id || this._conversationId;
      const plain = result.response?.speech?.plain || {};
      this._add({
        role: "assistant",
        text: plain.speech || "",
        display: plain.extra_data?.display || [],
      });
    } catch (err) {
      this._add({ role: "error", text: `Lia : ${err?.message || err}`, display: [] });
    } finally {
      this._setBusy(false);
    }
  }

  _add(message) {
    this._messages.push(message);
    this._log.append(this._render(message));
    this._log.scrollTop = this._log.scrollHeight;
  }

  _render(message) {
    const item = document.createElement("div");
    item.className = `message ${message.role}`;
    const text = document.createElement("div");
    text.className = "speech";
    text.textContent = message.text;
    item.append(text);
    for (const block of message.display) item.append(this._block(block));
    return item;
  }

  _block(block) {
    const box = document.createElement("section");
    box.className = "block";
    if (block.title) {
      const title = document.createElement("h3");
      title.textContent = block.title;
      box.append(title);
    }
    const Element = block.element ? customElements.get(block.element) : undefined;
    if (Element) {
      const element = document.createElement(block.element);
      element.hass = this._hass;
      element.block = block;
      this._elements.push(element);
      box.append(element);
    } else {
      const text = document.createElement("div");
      text.className = "text";
      text.textContent = block.text || "";
      box.append(text);
    }
    if (Array.isArray(block.actions) && block.actions.length) {
      const actions = document.createElement("div");
      actions.className = "actions";
      for (const action of block.actions) {
        const button = document.createElement("button");
        button.textContent = action.label;
        button.addEventListener("click", () => this.send(action.say));
        actions.append(button);
      }
      box.append(actions);
    }
    return box;
  }

  _setBusy(busy) {
    this._input.disabled = busy;
    this._sendButton.disabled = busy;
    this._card.classList.toggle("busy", busy);
  }

  _build() {
    this.shadowRoot.innerHTML = `
      <style>
        :host { display: block; }
        ha-card, .card { display: flex; flex-direction: column; height: 100%; min-height: 320px;
          background: var(--ha-card-background, var(--card-background-color, #fff));
          color: var(--primary-text-color); border-radius: var(--ha-card-border-radius, 12px);
          box-shadow: var(--ha-card-box-shadow, none); overflow: hidden; }
        header { padding: 12px 16px; font-size: 1.1em; font-weight: 500;
          border-bottom: 1px solid var(--divider-color, #e0e0e0); }
        .log { flex: 1; overflow-y: auto; padding: 12px 16px; display: flex;
          flex-direction: column; gap: 10px; }
        .message { max-width: 100%; }
        .speech { white-space: pre-line; padding: 8px 12px; border-radius: 12px;
          display: inline-block; max-width: 85%; }
        .user { align-self: flex-end; text-align: right; }
        .user .speech { background: var(--primary-color, #03a9f4);
          color: var(--text-primary-color, #fff); }
        .assistant .speech { background: var(--secondary-background-color, #f2f2f2); }
        .error .speech { color: var(--error-color, #db4437); }
        .block { margin-top: 8px; padding: 10px 12px; border-radius: 10px;
          border: 1px solid var(--divider-color, #e0e0e0); }
        .block h3 { margin: 0 0 8px; font-size: 0.95em; font-weight: 500; }
        .block .text { white-space: pre-line; }
        .actions { display: flex; gap: 8px; margin-top: 10px; flex-wrap: wrap; }
        button { font: inherit; padding: 6px 14px; border-radius: 16px; cursor: pointer;
          border: 1px solid var(--primary-color, #03a9f4); background: transparent;
          color: var(--primary-color, #03a9f4); }
        button:disabled { opacity: 0.5; cursor: default; }
        form { display: flex; gap: 8px; padding: 10px 16px;
          border-top: 1px solid var(--divider-color, #e0e0e0); }
        input { flex: 1; min-width: 0; font: inherit; padding: 8px 12px; border-radius: 18px;
          border: 1px solid var(--divider-color, #ccc); background: transparent;
          color: inherit; }
        .busy header::after { content: " …"; }
      </style>
      <div class="card">
        <header></header>
        <div class="log" role="log" aria-live="polite"></div>
        <form>
          <input type="text" autocomplete="off" aria-label="Message à Lia"
            placeholder="Écrire à Lia…">
          <button type="submit">Envoyer</button>
        </form>
      </div>`;
    this._card = this.shadowRoot.querySelector(".card");
    this.shadowRoot.querySelector("header").textContent = this._config.title;
    this._log = this.shadowRoot.querySelector(".log");
    this._input = this.shadowRoot.querySelector("input");
    this._sendButton = this.shadowRoot.querySelector("form button");
    this.shadowRoot.querySelector("form").addEventListener("submit", (event) => {
      event.preventDefault();
      const text = this._input.value;
      this._input.value = "";
      this.send(text);
    });
  }
}

if (!customElements.get("lia-card")) customElements.define("lia-card", LiaCard);
window.customCards = window.customCards || [];
if (!window.customCards.some((card) => card.type === "lia-card")) {
  window.customCards.push({
    type: "lia-card",
    name: "Lia",
    description: "La conversation avec Lia et ce que les services y montrent.",
    preview: true,
    documentationURL: "https://github.com/mtx26/maison#home-assistant-integration",
  });
}
