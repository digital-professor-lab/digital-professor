(() => {
  const embedScriptUrl = "https://unpkg.com/@tavus/embed@latest";
  const maxEchoBytes = 3000;
  const panels = new Map();
  let deploymentId = null;
  let configPromise = null;
  let embedScriptPromise = null;
  let activeEmbed = null;
  let activePanel = null;
  let activeContextKey = null;
  let mountingContextKey = null;
  let generation = 0;
  let refreshQueued = false;
  let connected = false;

  function makePanel(mode, parent, before) {
    const panel = document.createElement("section");
    panel.className = "panel hidden";

    const title = document.createElement("h2");
    title.textContent = mode === "tutoring" ? "Tavus digital tutor" : "Tavus assessment";

    const description = document.createElement("p");
    description.className = "muted";
    description.textContent =
      "Tavus transcribes speech and voices Digital Professor responses. " +
      "Tutoring and assessment decisions stay in the Digital Professor backend. " +
      "Your camera stays off by default.";

    const status = document.createElement("p");
    status.className = "muted";
    status.setAttribute("aria-live", "polite");

    const host = document.createElement("div");
    host.className = "dp-tavus-host";

    panel.append(title, description, status, host);
    parent.insertBefore(panel, before || null);
    panels.set(mode, { panel, status, host });
    return panels.get(mode);
  }

  const responsiveStyle = document.createElement("style");
  responsiveStyle.textContent =
    ".dp-tavus-host{width:100%;aspect-ratio:16/9;min-height:300px;max-width:100%;margin:0 auto;overflow:hidden}" +
    ".dp-tavus-host tavus-embed{display:block;width:100%;height:100%}" +
    "@media(max-width:850px){.dp-tavus-host{aspect-ratio:9/16;min-height:0}}";
  document.head.append(responsiveStyle);

  const chatPanel = document.getElementById("chatPanel");
  const chatMessages = document.getElementById("chatMessages");
  if (chatPanel && chatMessages) makePanel("tutoring", chatPanel, chatMessages);

  const assessmentColumn = document.querySelector("#assessment .grid > div");
  const assessmentQuestionPanel = document.getElementById("assessmentQuestionPanel");
  if (assessmentColumn) makePanel("assessment", assessmentColumn, assessmentQuestionPanel);

  function setStatus(panelState, message, failed = false) {
    panelState.status.textContent = message;
    panelState.status.classList.toggle("error", failed);
  }

  function scheduleRefresh() {
    if (refreshQueued) return;
    refreshQueued = true;
    queueMicrotask(() => {
      refreshQueued = false;
      void refresh();
    });
  }

  const observer = new MutationObserver(scheduleRefresh);
  for (const selector of [
    "#chat",
    "#chatPanel",
    "#assessment",
    "#assessmentQuestionPanel",
    "#assessmentEvaluationPanel",
  ]) {
    const element = document.querySelector(selector);
    if (element) observer.observe(element, { attributes: true, attributeFilter: ["class"] });
  }

  async function getConfig() {
    if (!configPromise) {
      configPromise = fetch("/api/tavus/config", { cache: "no-store" }).then(async (response) => {
        if (!response.ok) throw new Error(`Tavus configuration request failed (${response.status}).`);
        return response.json();
      });
    }
    return configPromise;
  }

  function loadEmbedScript() {
    if (window.customElements.get("tavus-embed")) return Promise.resolve();
    if (embedScriptPromise) return embedScriptPromise;
    embedScriptPromise = new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = embedScriptUrl;
      script.async = true;
      script.onload = () => resolve();
      script.onerror = () => reject(new Error("Could not load the Tavus embed script."));
      document.head.append(script);
    });
    return embedScriptPromise;
  }

  async function destroyEmbed() {
    const oldEmbed = activeEmbed;
    activeEmbed = null;
    connected = false;
    if (!oldEmbed) return;
    try {
      if (typeof oldEmbed.destroy === "function") await oldEmbed.destroy();
    } catch (error) {
      console.error("Could not stop the Tavus conversation:", error);
    }
    oldEmbed.remove();
  }

  function setVisiblePanel(panelState) {
    for (const item of panels.values()) item.panel.classList.add("hidden");
    panelState.panel.classList.remove("hidden");
    activePanel = panelState;
  }

  async function refresh() {
    const bridge = window.digitalProfessorTavus;
    const context = bridge && bridge.getActiveContext();
    if (!context) {
      generation += 1;
      activeContextKey = null;
      mountingContextKey = null;
      await destroyEmbed();
      const activeView = document.querySelector(".view.active")?.id;
      if (activeView === "chat" && panels.get("tutoring")) {
        const panelState = panels.get("tutoring");
        setVisiblePanel(panelState);
        setStatus(panelState, "Open or continue a chat session, then start the Tavus call.");
      } else if (activeView === "assessment" && panels.get("assessment")) {
        const panelState = panels.get("assessment");
        setVisiblePanel(panelState);
        setStatus(panelState, "Start an assessment question, then start the Tavus call.");
      } else {
        for (const item of panels.values()) item.panel.classList.add("hidden");
      }
      return;
    }

    const contextKey = `${context.mode}:${context.session_id || context.assessment_id}`;
    const panelState = panels.get(context.mode);
    if (!panelState) return;
    setVisiblePanel(panelState);
    if (contextKey === activeContextKey && (activeEmbed || mountingContextKey === contextKey)) return;

    activeContextKey = contextKey;
    const currentGeneration = ++generation;
    await destroyEmbed();
    mountingContextKey = contextKey;
    setStatus(panelState, "Preparing Tavus for this Digital Professor session…");

    try {
      const config = await getConfig();
      if (currentGeneration !== generation) return;
      if (!config.enabled || typeof config.deployment_id !== "string" || !config.deployment_id.trim()) {
        setStatus(
          panelState,
          config.disabled_reason ||
            "Tavus is not configured. Set TAVUS_DEPLOYMENT_ID and DP_TAVUS_CONTEXT_SECRET.",
        );
        return;
      }
      deploymentId = config.deployment_id;

      const contextResponse = await fetch("/api/tavus/context", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(context),
        cache: "no-store",
      });
      if (!contextResponse.ok) {
        const detail = await contextResponse.json().catch(() => ({}));
        throw new Error(detail.detail || `Session binding failed (${contextResponse.status}).`);
      }
      const sessionContext = await contextResponse.json();
      if (currentGeneration !== generation) return;

      await loadEmbedScript();
      if (currentGeneration !== generation) return;
      const element = document.createElement("tavus-embed");
      element.setAttribute("deployment-id", deploymentId);
      element.setAttribute("conversational-context", sessionContext.context);
      element.setAttribute("camera-on-start", "off");
      if (typeof sessionContext.custom_greeting === "string" && sessionContext.custom_greeting.trim()) {
        element.setAttribute("custom-greeting", sessionContext.custom_greeting);
      }
      element.addEventListener("tavus:ready", () => {
        if (activeEmbed === element) setStatus(panelState, "Ready. Start the call to speak with Digital Professor.");
      });
      element.addEventListener("tavus:conversation-started", () => {
        if (activeEmbed !== element) return;
        connected = true;
        setStatus(panelState, "Connected. Tavus handles speech and avatar presentation; DP handles decisions.");
      });
      element.addEventListener("tavus:conversation-ended", () => {
        if (activeEmbed !== element) return;
        connected = false;
        setStatus(panelState, "Call ended. Text interaction remains available.");
      });
      element.addEventListener("tavus:error", (event) => {
        if (activeEmbed !== element) return;
        const message = event.detail && event.detail.message;
        setStatus(panelState, message || "Tavus could not start the call.", true);
      });
      element.addEventListener("tavus:protocol-message", (event) => {
        if (activeEmbed === element) handleProtocolMessage(context.mode, event);
      });

      activeEmbed = element;
      panelState.host.replaceChildren(element);
      mountingContextKey = null;
    } catch (error) {
      mountingContextKey = null;
      if (currentGeneration !== generation) return;
      console.error("Tavus initialization failed:", error);
      setStatus(panelState, error.message || "Tavus could not be initialized.", true);
    }
  }

  function handleProtocolMessage(mode, event) {
    const detail = event.detail;
    if (!detail || detail.event_type !== "conversation.utterance") return;
    const properties = detail.properties;
    if (!properties || typeof properties.speech !== "string") return;
    if (typeof properties.final === "boolean") return;

    const bridge = window.digitalProfessorTavus;
    if (properties.role === "user") {
      bridge.showVoiceTranscript(mode, properties.speech);
      return;
    }
    if (properties.role === "pal" || properties.role === "replica") {
      if (mode === "tutoring") void bridge.refreshTutoringSession();
      else void bridge.refreshAssessment();
    }
  }

  function speakText(text) {
    if (!activeEmbed || !connected || typeof text !== "string" || !text.trim()) return false;
    if (new TextEncoder().encode(text).length > maxEchoBytes) {
      if (activePanel) setStatus(activePanel, "The reply is too long for avatar playback; read it in the text view.", true);
      return false;
    }
    try {
      activeEmbed.sendMessage({
        event_type: "conversation.echo",
        properties: { modality: "text", text, done: true },
      });
      return true;
    } catch (error) {
      console.error("Could not send the Digital Professor reply to Tavus:", error);
      if (activePanel) setStatus(activePanel, "Avatar playback failed; the text reply is still available.", true);
      return false;
    }
  }

  const bridge = window.digitalProfessorTavus;
  if (bridge) bridge.speakText = speakText;
  void refresh();
})();
