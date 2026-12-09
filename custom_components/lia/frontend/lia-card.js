// Lia's card: the conversations with Lia, like a chatbot, and what the services show in them
// (display blocks). Lia knows no service: a block is drawn by the element its service's
// integration defines (block.element), else by its text; an action says its words in the
// conversation (only the last reply's actions stay enabled).
// Messages go through Assist (conversation/process, Lia's agent) with the conversation's id
// (« lia- » and hexadecimal: Lia's, never an Assist dialog's); a reply's blocks come with it
// (speech extra_data.display). The card lists the person's conversations (lia/conversations)
// and shows every message of the open one (lia/history): when it opens, the conversation named
// by the page's address (?conversation=, a notification's link), else the last one used (one
// whose message is still being answered: the page keeps it while the card is recreated).

const DEFAULT_AGENT = "conversation.lia_assistant";

// Messages sent and not answered yet, by conversation (Lia keeps a message with its answer):
// they outlive the card, which a page change recreates, while the page stays open.
const pending = new Map();

function newConversation() {
  const bytes = crypto.getRandomValues(new Uint8Array(16)); // also without HTTPS
  return `lia-${Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("")}`;
}

class LiaCard extends HTMLElement {
  setConfig(config) {
    this._config = { title: "Lia", ...config, agent_id: config.agent_id || DEFAULT_AGENT };
    this._opened = false;
    this._conversationId = null;
    this._answering = new Set(); // the requests this card shows the answer of
    this._elements = [];
    if (!this.shadowRoot) this.attachShadow({ mode: "open" });
    this._build();
  }

  set hass(hass) {
    this._hass = hass;
    for (const element of this._elements) element.hass = hass;
    if (!this._opened) {
      this._opened = true;
      const asked = new URLSearchParams(window.location.search).get("conversation");
      this._open(asked);
    }
  }

  // Shows every message of a conversation (the person's last one without id); a new one when
  // there is none yet.
  async _open(conversationId) {
    const log = this._log;
    conversationId = conversationId || [...pending.keys()].pop() || null; // the last one used
    this._conversationId = conversationId;
    const waiting = pending.get(conversationId); // taken first: its answer may come meanwhile
    this._setBusy(true); // nothing is sent before the conversation is shown
    const history = await this._hass.callWS(
      conversationId
        ? { type: "lia/history", conversation_id: conversationId }
        : { type: "lia/history" },
    );
    if (log !== this._log || this._conversationId !== conversationId) return; // left meanwhile
    this._conversationId = history.conversation_id || conversationId || newConversation();
    this._elements = [];
    log.replaceChildren(
      ...history.messages.map((message) =>
        this._render({
          role: message.role === "user" ? "user" : "assistant",
          text: message.content,
          display: message.display || [],
        }),
      ),
    );
    this._disableEarlierActions();
    this._list();
    if (waiting) {
      this._add({ role: "user", text: waiting.text, display: [] });
      if (!this._answering.has(waiting.request)) this._answer(conversationId, waiting.request);
      return;
    }
    log.scrollTop = log.scrollHeight;
    this._setBusy(false);
  }

  async _list() {
    const select = this._select;
    const { conversations } = await this._hass.callWS({ type: "lia/conversations" });
    if (select !== this._select) return;
    const options = conversations.map(({ id, title }) => new Option(title || "…", id));
    if (!conversations.some(({ id }) => id === this._conversationId)) {
      options.unshift(new Option("Nouvelle conversation", this._conversationId));
    }
    select.replaceChildren(...options);
    select.value = this._conversationId;
  }

  _newConversation() {
    this._conversationId = newConversation();
    this._elements = [];
    this._log.replaceChildren();
    this._list();
    this._input.focus();
  }

  getCardSize() {
    return 6;
  }

  // A panel view (a dashboard of Lia alone) gives the card its whole height: the messages
  // scroll inside it, the field stays at the bottom.
  set layout(layout) {
    this.toggleAttribute("panel", layout === "panel");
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
    if (!said || !this._hass || this._card.classList.contains("busy")) return; // one at a time
    const conversationId = this._conversationId;
    this._add({ role: "user", text: said, display: [] });
    const request = this._hass.callWS({
      type: "conversation/process",
      text: said,
      agent_id: this._config.agent_id,
      conversation_id: conversationId,
    });
    pending.set(conversationId, { text: said, request });
    request
      .catch(() => {})
      .finally(() => {
        if (pending.get(conversationId)?.request === request) pending.delete(conversationId);
      });
    await this._answer(conversationId, request);
  }

  // Shows the answer to a message sent in the conversation, by the card that sent it or by the
  // one that replaced it on the page (each once).
  async _answer(conversationId, request) {
    this._answering.add(request);
    for (const button of this._log.querySelectorAll(".actions button")) button.disabled = true;
    this._setBusy(true);
    try {
      const result = await request;
      if (conversationId !== this._conversationId) return; // another one opened meanwhile
      const plain = result.response?.speech?.plain || {};
      this._add({
        role: "assistant",
        text: plain.speech || "",
        display: plain.extra_data?.display || [],
      });
      this._list(); // its title, or its place first
    } catch (err) {
      if (conversationId !== this._conversationId) return;
      this._add({ role: "error", text: `Lia : ${err?.message || err}`, display: [] });
    } finally {
      this._answering.delete(request);
      this._setBusy(false);
    }
  }

  _disableEarlierActions() {
    const replies = [...this._log.querySelectorAll(".message")];
    for (const [index, reply] of replies.entries()) {
      if (index === replies.length - 1) continue;
      for (const button of reply.querySelectorAll(".actions button")) button.disabled = true;
    }
  }

  _add(message) {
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
        :host([panel]) { height: 100%; }
        :host([panel]) .log { min-height: 0; contain: size; }
        ha-card, .card { display: flex; flex-direction: column; height: 100%; min-height: 320px;
          background: var(--ha-card-background, var(--card-background-color, #fff));
          color: var(--primary-text-color); border-radius: var(--ha-card-border-radius, 12px);
          box-shadow: var(--ha-card-box-shadow, none); overflow: hidden; }
        header { display: flex; align-items: center; gap: 8px; padding: 10px 16px;
          border-bottom: 1px solid var(--divider-color, #e0e0e0); }
        header .title { font-size: 1.1em; font-weight: 500; }
        header select { flex: 1; min-width: 0; font: inherit; padding: 4px 8px;
          border-radius: 8px; border: 1px solid var(--divider-color, #ccc);
          background: transparent; color: inherit; text-overflow: ellipsis; }
        header select option { color: var(--primary-text-color); background:
          var(--card-background-color, #fff); }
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
        .busy .title::after { content: " …"; }
      </style>
      <div class="card">
        <header>
          <span class="title"></span>
          <select aria-label="Conversation"></select>
          <button class="new" type="button" title="Nouvelle conversation">Nouvelle</button>
        </header>
        <div class="log" role="log" aria-live="polite"></div>
        <form>
          <input type="text" autocomplete="off" aria-label="Message à Lia"
            placeholder="Écrire à Lia…">
          <button type="submit">Envoyer</button>
        </form>
      </div>`;
    this._card = this.shadowRoot.querySelector(".card");
    this.shadowRoot.querySelector(".title").textContent = this._config.title;
    this._select = this.shadowRoot.querySelector("select");
    this._select.addEventListener("change", () => this._open(this._select.value));
    this.shadowRoot
      .querySelector("button.new")
      .addEventListener("click", () => this._newConversation());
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
    description: "Les conversations avec Lia et ce que les services y montrent.",
    preview: true,
    documentationURL: "https://github.com/mtx26/maison#home-assistant-integration",
  });
}
