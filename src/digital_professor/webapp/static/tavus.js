(() => {
  const embedScriptUrl = "https://unpkg.com/@tavus/embed@latest";
  const maxEchoBytes = 3000;
  const initializationTimeout = 15000;
  const maxAttempts = 3;
  const panels = new Map();
  let deploymentId = null;
  let assessmentDeployment = "";
  let replyTimer;
  let faceSelect = null;
  let tearingDown = false;
  let configPromise = null;
  let embedScriptPromise = null;
  let activeEmbed = null;
  let activePanel = null;
  let session = null;
  let cleanupPromise = Promise.resolve();
  let generation = 0;
  let refreshQueued = false;
  let connected = false;
  let callPending = false;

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

    const retry = document.createElement("button");
    retry.type = "button";
    retry.className = "dp-tavus-retry";
    retry.textContent = "Retry Tavus";
    retry.hidden = true;
    retry.addEventListener("click", () => {
      const previous = session;
      refresh();
      if (!previous || session !== previous || previous.phase !== "failed") return;
      cancelAttempt(previous);
      configPromise = null;
      previous.attempts = 0;
      void mount(previous);
    });

    panel.append(title, description, status, retry, host);
    parent.insertBefore(panel, before || null);
    panels.set(mode, { panel, status, host, retry });
    return panels.get(mode);
  }

  function makeAssessmentToolbar(view) {
    const toolbar = document.createElement("div");
    toolbar.className = "dp-tavus-toolbar";
    const label = document.createElement("label");
    label.textContent = "Change faces";
    faceSelect = document.createElement("select");
    faceSelect.setAttribute("aria-label", "Change faces");
    faceSelect.append(new Option("Configured default", ""));
    faceSelect.value = assessmentDeployment;
    label.append(faceSelect);
    const help = document.createElement("p");
    help.className = "muted";
    help.textContent =
      "Select a configured Face/PAL combination, not just its appearance. " +
      "End the call before switching. Your DP assessment context stays the same; " +
      "avatar memory is separate for each Face/PAL and is retained when you switch back.";
    faceSelect.addEventListener("change", () => {
      const selected = faceSelect.value;
      if (faceSelect.disabled || !Array.from(faceSelect.options).some(option => option.value === selected)) {
        faceSelect.value = assessmentDeployment;
        return;
      }
      if (selected === assessmentDeployment) return;
      assessmentDeployment = selected;
      refresh();
    });
    toolbar.append(label, help);
    view.prepend(toolbar);
  }

  function updateFaceSelector() {
    if (faceSelect) {
      faceSelect.disabled = tearingDown ||
        (activePanel === panels.get("assessment") && (connected || callPending));
    }
  }

  const responsiveStyle = document.createElement("style");
  responsiveStyle.textContent =
    ".dp-tavus-toolbar{display:flex;flex-direction:column;align-items:flex-end;gap:8px;margin-bottom:16px;min-width:0}" +
    ".dp-tavus-toolbar label{display:flex;align-items:center;gap:12px;max-width:100%;margin:0}" +
    ".dp-tavus-toolbar select{width:auto;min-width:0;max-width:100%;margin:0}" +
    ".dp-tavus-toolbar p{max-width:640px;margin:0;text-align:right;overflow-wrap:anywhere}" +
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
  const assessmentView = document.getElementById("assessment");
  if (assessmentView) makeAssessmentToolbar(assessmentView);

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
      const promise = requestJSON("/api/tavus/config");
      configPromise = promise;
      promise.catch(() => {
        if (configPromise === promise) configPromise = null;
      });
    }
    return configPromise;
  }

  function loadEmbedScript() {
    if (window.customElements.get("tavus-embed")) return Promise.resolve();
    if (embedScriptPromise) return embedScriptPromise;
    const script = document.createElement("script");
    const promise = new Promise((resolve, reject) => {
      const timer = setTimeout(() => finish(new Error("Tavus embed script timed out.")), initializationTimeout);
      function finish(error) {
        clearTimeout(timer);
        script.onload = null;
        script.onerror = null;
        if (error) {
          script.remove();
          reject(error);
        } else {
          resolve();
        }
      }
      script.src = embedScriptUrl;
      script.async = true;
      script.onload = () => {
        window.customElements.whenDefined("tavus-embed").then(() => finish());
      };
      script.onerror = () => finish(new Error("Could not load the Tavus embed script."));
      document.head.append(script);
    });
    embedScriptPromise = promise;
    promise.catch(() => {
      if (embedScriptPromise === promise) embedScriptPromise = null;
    });
    return promise;
  }

  function destroyEmbed() {
    clearTimeout(replyTimer);
    const oldEmbed = activeEmbed;
    const needsEnd = connected || callPending;
    activeEmbed = null;
    connected = false;
    callPending = false;
    if (!oldEmbed) {
      updateFaceSelector();
      return cleanupPromise;
    }
    tearingDown = true;
    updateFaceSelector();
    const end = oldEmbed.endConversation?.bind(oldEmbed);
    const destroy = oldEmbed.destroy?.bind(oldEmbed);
    oldEmbed.inert = true;
    // All generations share this barrier, even after activeEmbed has been cleared.
    cleanupPromise = cleanupPromise.then(async () => {
      let timer;
      let onEnded;
      try {
        if (end) {
          // The SDK's destroy() is synchronous and disconnection deletes its API.
          // endConversation() can also resolve before a live call has left Daily.
          const ended = needsEnd ? new Promise((resolve) => {
            onEnded = resolve;
            oldEmbed.addEventListener("tavus:conversation-ended", onEnded, { once: true });
          }) : Promise.resolve();
          await Promise.race([
            Promise.all([end(), ended]),
            new Promise((_, reject) => {
              timer = setTimeout(() => reject(failure("Tavus call shutdown timed out. Reload this page before starting another call.", false)), initializationTimeout);
            }),
          ]);
        }
      } finally {
        clearTimeout(timer);
        if (onEnded) oldEmbed.removeEventListener("tavus:conversation-ended", onEnded);
        try {
          if (destroy) await destroy();
        } finally {
          oldEmbed.remove();
        }
      }
    }).then(() => {
      tearingDown = false;
      updateFaceSelector();
    });
    return cleanupPromise;
  }

  function failure(message, retryable) {
    return Object.assign(new Error(message), { retryable });
  }

  async function requestJSON(url, options = {}, controller = new AbortController()) {
    let timer;
    try {
      return await Promise.race([
        (async () => {
          const response = await fetch(url, { ...options, cache: "no-store", signal: controller.signal })
            .catch((error) => { throw failure(error.message || "Tavus network request failed.", true); });
          const data = await response.json().catch(() => {
            if (response.ok) throw failure("Tavus returned invalid configuration or session data.", false);
            return {};
          });
          if (!response.ok) {
            const detail = typeof data?.detail === "string" ? data.detail : data?.detail?.message;
            throw failure(
              `${detail || "Tavus request failed"} (${response.status}).`,
              [408, 425, 429].includes(response.status) || response.status >= 500,
            );
          }
          return data;
        })(),
        new Promise((_, reject) => {
          timer = setTimeout(() => {
            reject(failure("Tavus request timed out.", true));
            controller.abort();
          }, initializationTimeout);
        }),
      ]);
    } finally {
      clearTimeout(timer);
    }
  }

  function cancelAttempt(state) {
    generation += 1;
    clearTimeout(state.retryTimer);
    clearTimeout(state.readyTimer);
    state.controller?.abort();
    state.panel.retry.hidden = true;
  }

  function describeError(error, state) {
    const message = String(error?.message || "Tavus could not be initialized.");
    const deployment = state.deploymentId || deploymentId || "not available (check TAVUS_DEPLOYMENT_ID)";
    const location = `Origin: ${window.location.origin}. Current deployment: ${deployment}.`;
    if (/origin/i.test(message)) {
      return {
        retryable: false,
        message: `${message} Add ${window.location.origin} to the allowed origins for Tavus deployment ${deployment}. ` +
          `${location} Save the deployment settings, then select Retry Tavus. This page cannot change the allowlist.`,
      };
    }
    if (error?.retryable === false || /auth|forbidden|permission|deployment|config|invalid|(?:^|\D)(?:401|403)(?:\D|$)/i.test(message)) {
      return {
        retryable: false,
        message: `${message} ${location} Check the Tavus deployment and authorization settings and the server's ` +
          "TAVUS_DEPLOYMENT_ID / DP_TAVUS_CONTEXT_SECRET configuration, then select Retry Tavus.",
      };
    }
    return {
      message,
      retryable: error?.retryable === true ||
        /network|fetch|timeout|timed out|connection|load.*script|unavailable|initializ|could not start|failed to start/i.test(message),
    };
  }

  function fail(state, token, error) {
    if (session !== state || generation !== token) return;
    const problem = describeError(error, state);
    cancelAttempt(state);
    const failedGeneration = generation;
    state.phase = "failed";
    configPromise = null;
    // A failed stop is terminal: do not risk a second call while the old mic may be live.
    void destroyEmbed().catch((stopError) => {
      if (session !== state || generation !== failedGeneration) return;
      clearTimeout(state.retryTimer);
      setStatus(state.panel, `Could not stop the previous Tavus call: ${stopError.message}. Reload this page before starting another call.`, true);
    });
    const retrying = problem.retryable && state.attempts < maxAttempts;
    setStatus(state.panel, problem.message + (retrying
      ? ` Retrying automatically (${state.attempts + 1}/${maxAttempts})…`
      : " Automatic retries stopped. Text interaction remains available."), true);
    state.panel.retry.hidden = false;
    if (retrying) {
      state.retryTimer = setTimeout(() => {
        if (session === state && state.phase === "failed") void mount(state);
      }, 1000 * state.attempts);
    }
  }

  function setVisiblePanel(panelState) {
    for (const item of panels.values()) item.panel.classList.add("hidden");
    panelState.panel.classList.remove("hidden");
    activePanel = panelState;
  }

  function refresh() {
    const bridge = window.digitalProfessorTavus;
    const context = bridge && bridge.getActiveContext();
    if (!context) {
      if (session) cancelAttempt(session);
      session = null;
      void destroyEmbed().catch((error) => console.error("Could not stop the Tavus conversation:", error));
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

    const selectedDeployment = context.mode === "assessment" ? assessmentDeployment : null;
    const contextKey = `${context.mode}:${context.session_id || context.assessment_id}:${selectedDeployment || ""}`;
    const panelState = panels.get(context.mode);
    if (!panelState) return;
    setVisiblePanel(panelState);
    if (contextKey === session?.key) return;

    if (session) cancelAttempt(session);
    session = {
      key: contextKey, context: { ...context }, selectedDeployment,
      panel: panelState, attempts: 0, phase: "idle",
    };
    void mount(session);
  }

  async function mount(state) {
    cancelAttempt(state);
    const currentGeneration = ++generation;
    const isCurrent = () => session === state && currentGeneration === generation;
    const { context, panel: panelState } = state;
    state.phase = "mounting";
    state.attempts += 1;
    setStatus(panelState, "Preparing Tavus for this Digital Professor session…");

    try {
      try {
        await destroyEmbed();
      } catch (error) {
        throw failure(`Could not stop the previous Tavus call: ${error.message}. Reload this page before starting another call.`, false);
      }
      if (!isCurrent()) return;
      const config = await getConfig();
      if (!isCurrent()) return;
      if (faceSelect) {
        faceSelect.replaceChildren(new Option("Configured default", ""));
        for (const avatar of config?.avatars || []) {
          faceSelect.append(new Option(avatar.name, avatar.deployment_id));
        }
        faceSelect.value = assessmentDeployment;
      }
      state.deploymentId = state.selectedDeployment ||
        (typeof config?.deployment_id === "string" ? config.deployment_id.trim() : null);
      deploymentId = state.deploymentId;
      if (!config?.enabled || !state.deploymentId) {
        throw failure(config?.disabled_reason || "Tavus is not configured.", false);
      }

      state.controller = new AbortController();
      const sessionContext = await requestJSON("/api/tavus/context", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(context),
      }, state.controller);
      if (!isCurrent()) return;
      if (typeof sessionContext?.context !== "string" || !sessionContext.context.trim()) {
        throw failure("Tavus session binding returned invalid context.", false);
      }
      state.diagnosticToken = sessionContext.diagnostic_token;

      await loadEmbedScript();
      if (!isCurrent()) return;
      const element = document.createElement("tavus-embed");
      element.setAttribute("deployment-id", deploymentId);
      element.setAttribute("conversational-context", sessionContext.context);
      element.setAttribute("camera-on-start", "off");
      const targetId = context.mode === "tutoring"
        ? context.session_id
        : context.assessment_id;
      element.setAttribute("memory-stores", `${deploymentId}-${context.mode}-${targetId}`);
      if (typeof sessionContext.custom_greeting === "string" && sessionContext.custom_greeting.trim()) {
        element.setAttribute("custom-greeting", sessionContext.custom_greeting);
      }
      element.addEventListener("tavus:ready", () => {
        if (!isCurrent() || activeEmbed !== element || state.phase !== "mounting") return;
        clearTimeout(state.readyTimer);
        state.phase = "ready";
        setStatus(panelState, "Ready. Start the call to speak with Digital Professor.");
      });
      element.addEventListener("tavus:conversation-started", () => {
        if (activeEmbed !== element) return;
        clearTimeout(state.readyTimer);
        state.phase = "connected";
        connected = true;
        callPending = true;
        updateFaceSelector();
        setStatus(panelState, "Connected. Tavus handles speech and avatar presentation; DP handles decisions.");
        if (element.hasAttribute("custom-greeting")) awaitAvatarReply();
      });
      element.addEventListener("tavus:conversation-ended", () => {
        if (activeEmbed !== element) return;
        clearTimeout(replyTimer);
        clearTimeout(state.readyTimer);
        state.phase = "ended";
        connected = false;
        callPending = false;
        updateFaceSelector();
        setStatus(panelState, "Call ended. Text interaction remains available.");
      });
      element.addEventListener("tavus:state-change", (event) => {
        if (activeEmbed !== element) return;
        const callState = event.detail?.state;
        if (["connecting", "connected", "disconnecting"].includes(callState)) {
          callPending = true;
        } else if (["idle", "ready", "ended", "error"].includes(callState)) {
          callPending = false;
          connected = false;
        }
        updateFaceSelector();
      });
      element.addEventListener("tavus:error", (event) => {
        if (activeEmbed !== element) return;
        const error = new Error(event.detail?.message || "Tavus could not start the call.");
        if (state.phase === "connected" || state.phase === "ended") {
          setStatus(panelState, describeError(error, state).message + " Text interaction remains available.", true);
          return;
        }
        fail(state, currentGeneration, error);
      });
      element.addEventListener("tavus:protocol-message", (event) => {
        if (activeEmbed === element) handleProtocolMessage(context.mode, event);
      });

      activeEmbed = element;
      state.readyTimer = setTimeout(() => {
        fail(state, currentGeneration, failure("Tavus initialization timed out.", true));
      }, initializationTimeout);
      panelState.host.replaceChildren(element);
    } catch (error) {
      if (!isCurrent()) return;
      console.error("Tavus initialization failed:", error);
      fail(state, currentGeneration, error);
    }
  }

  function handleProtocolMessage(mode, event) {
    const detail = event.detail;
    if (!detail || detail.event_type !== "conversation.utterance") return;
    const properties = detail.properties;
    if (!properties || typeof properties.speech !== "string") return;
    const bridge = window.digitalProfessorTavus;
    if (properties.role === "user" && properties.final !== false) {
      awaitAvatarReply();
      bridge.showVoiceTranscript(mode, properties.speech);
      if (mode === "tutoring") void Promise.resolve(bridge.refreshTutoringSession(800)).catch(console.warn);
      return;
    }
    if (properties.role === "pal" || properties.role === "replica") {
      clearTimeout(replyTimer);
      if (activePanel) setStatus(activePanel, "Avatar replied.");
      void Promise.resolve(mode === "tutoring" ? bridge.refreshTutoringSession(600) : bridge.refreshAssessment()).catch(console.warn);
    }
  }

  function awaitAvatarReply() {
    clearTimeout(replyTimer);
    replyTimer = setTimeout(() => {
      if (!connected || !activePanel) return;
      const message = "No avatar reply observed yet. Check this deployment's voice, Custom LLM gateway and tunnel. You can continue in text.";
      setStatus(activePanel, message, true);
      console.warn(message, deploymentId);
      if (session?.diagnosticToken) {
        void fetch("/api/tavus/playback-timeout", {
          method: "POST", headers: {"content-type": "application/json"},
          body: JSON.stringify({context_token: session.diagnosticToken, deployment_id: deploymentId}),
        }).catch(error => console.warn("Could not record avatar timeout", error));
      }
    }, 30000);
  }

  function speakText(text) {
    if (!activeEmbed || !connected || typeof text !== "string" || !text.trim()) return false;
    if (new TextEncoder().encode(text).length > maxEchoBytes) {
      if (activePanel) setStatus(activePanel, "The reply is too long for avatar playback; read it in the text view.", true);
      return false;
    }
    try {
      const embed = activeEmbed;
      const sent = embed.sendMessage({
        event_type: "conversation.echo",
        properties: { modality: "text", text, done: true },
      });
      awaitAvatarReply();
      if (sent?.then) {
        return Promise.resolve(sent).then(() => true, error => {
          console.warn("Tavus rejected the playback request", error);
          if (activeEmbed === embed) {
            clearTimeout(replyTimer);
            setStatus(activePanel, "Avatar playback failed. Your reply is available in text.", true);
          }
          return false;
        });
      }
      return true;
    } catch (error) {
      console.error("Could not send the Digital Professor reply to Tavus:", error);
      if (activePanel) setStatus(activePanel, "Avatar playback failed; the text reply is still available.", true);
      return false;
    }
  }

  const bridge = window.digitalProfessorTavus;
  if (bridge) bridge.speakText = speakText;
  window.addEventListener("online", scheduleRefresh);
  document.addEventListener("visibilitychange", scheduleRefresh);
  void refresh();
})();
