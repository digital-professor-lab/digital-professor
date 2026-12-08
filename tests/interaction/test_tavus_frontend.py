"""Browser regressions for the real Tavus client, with no external services."""

from functools import partial
from html import unescape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from threading import Thread

import pytest


ROOT = Path(__file__).resolve().parents[2]
CLIENT = ROOT / "src/digital_professor/webapp/static/tavus.js"

BOOTSTRAP = r"""
<meta http-equiv="Content-Security-Policy"
      content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'none'">
<style>.hidden { display: none }</style>
</head><body>
<div id="chat" class="view active"><div id="chatPanel"><div id="chatMessages"></div></div></div>
<div id="assessment" class="view"><div class="grid"><div>
  <div id="assessmentQuestionPanel"></div><div id="assessmentEvaluationPanel"></div>
</div></div></div>
<div id="courses" class="view"></div>
<output id="outcome">not finished</output>
<script>
const h = {
  context: {mode: 'tutoring', session_id: 'session-one', course_id: 'course-one'},
  requests: [], scripts: [], mounts: [], destroys: [], messages: [], transcripts: [],
  refreshes: [], timers: [], lifecycle: [], unexpected: [],
  config: {enabled: true, deployment_id: 'deployment-fixture', avatars: [
    {name:'Ouvunc',deployment_id:'9c271dfc-bd31-405e-9d42-fef04ed56c6b'},
    {name:'Alisa',deployment_id:'05726aba-df97-4fe4-96eb-bbf14a534c76'}]},
  session: {context: 'Signed DP session context', custom_greeting: 'Hello student'},
  autoReady: true,
};
const nativeTimeout = window.setTimeout.bind(window);
window.setTimeout = (callback, delay, ...args) => {
  h.timers.push(delay);
  const accelerated = {1000: 40, 2000: 80, 15000: 200};
  return nativeTimeout(callback, accelerated[delay] ?? delay, ...args);
};
h.sleep = delay => new Promise(resolve => nativeTimeout(resolve, delay));
h.check = (condition, message) => { if (!condition) throw Error(message); };
h.until = async (condition, message = 'condition did not become true') => {
  for (let i = 0; i < 400; i++) {
    if (condition()) return;
    await h.sleep(5);
  }
  throw Error(message);
};
h.deferred = () => {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return {promise, resolve, reject};
};
h.response = (body, status = 200) => Promise.resolve(
  new Response(JSON.stringify(body), {status, headers: {'content-type': 'application/json'}})
);
h.count = path => h.requests.filter(request => request.path === '/api/tavus/' + path).length;
h.status = (mode = h.context?.mode || 'tutoring') =>
  document.querySelector((mode === 'assessment' ? '#assessment' : '#chat') + ' [aria-live]').textContent;
h.retry = (mode = h.context?.mode || 'tutoring') =>
  [...document.querySelectorAll((mode === 'assessment' ? '#assessment' : '#chat') + ' .dp-tavus-retry')]
    .find(button => !button.disabled && button.getClientRects().length);
h.emit = (element, name, detail) => element.dispatchEvent(new CustomEvent('tavus:' + name, {detail}));
h.noise = () => {
  document.getElementById('chatPanel').classList.toggle('refresh-probe');
  document.getElementById('assessmentQuestionPanel').classList.toggle('refresh-probe');
  window.dispatchEvent(new Event('online'));
  document.dispatchEvent(new Event('visibilitychange'));
};
h.switchTo = context => {
  h.context = context;
  for (const view of document.querySelectorAll('.view')) {
    view.classList.toggle('active', view.id === (context?.mode === 'assessment' ? 'assessment' : context ? 'chat' : 'courses'));
  }
  h.noise();
};
window.digitalProfessorTavus = {
  getActiveContext: () => h.context,
  showVoiceTranscript: (...args) => h.transcripts.push(args),
  refreshTutoringSession: (...args) => { h.refreshes.push(['tutoring', ...args]); return Promise.resolve(); },
  refreshAssessment: (...args) => { h.refreshes.push(['assessment', ...args]); return Promise.resolve(); },
};
class FakeTavus extends HTMLElement {
  connectedCallback() {
    if (h.mounts.includes(this)) return;
    this.fixtureId = h.mounts.length + 1;
    h.mounts.push(this);
    h.lifecycle.push('mount:' + this.fixtureId);
    if (h.autoReady) nativeTimeout(() => h.emit(this, 'ready'), 0);
  }
  async destroy() {
    h.destroys.push(this);
    h.lifecycle.push('destroy-start:' + this.fixtureId);
    if (h.onDestroy) await h.onDestroy(this);
    h.lifecycle.push('destroy-end:' + this.fixtureId);
  }
  sendMessage(message) { h.messages.push(message); }
}
h.defineEmbed = () => {
  if (!customElements.get('tavus-embed')) customElements.define('tavus-embed', FakeTavus);
};
h.scriptPlan = script => {
  h.defineEmbed();
  script.dispatchEvent(new Event('load'));
};
const append = document.head.append.bind(document.head);
const appendChild = document.head.appendChild.bind(document.head);
const interceptScript = node => {
  if (!(node instanceof HTMLScriptElement) || !node.src) return false;
  h.scripts.push(node.src);
  nativeTimeout(() => h.scriptPlan(node, h.scripts.length), 0);
  return true;
};
document.head.append = (...nodes) => nodes.forEach(node => { if (!interceptScript(node)) append(node); });
document.head.appendChild = node => interceptScript(node) ? node : appendChild(node);
window.fetch = (path, options = {}) => {
  const request = {path: String(path), options, body: options.body ? JSON.parse(options.body) : null};
  h.requests.push(request);
  if (request.path === '/api/tavus/config')
    return h.onConfig ? h.onConfig(request) : h.response(h.config);
  if (request.path === '/api/tavus/context')
    return h.onContext ? h.onContext(request) : h.response(h.session);
  h.unexpected.push(request.path);
  return Promise.reject(Error('Unexpected request: ' + request.path));
};
</script>
"""


@pytest.fixture(scope="module")
def chrome():
    candidates = (
        shutil.which("chromium"),
        shutil.which("google-chrome"),
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    )
    executable = next((path for path in candidates if path and Path(path).is_file()), None)
    if not executable or (hasattr(os, "geteuid") and os.geteuid() == 0):
        pytest.skip("Requires a local Chromium browser running as a non-root user")
    return executable


@pytest.fixture(scope="module")
def browser_origin():
    pages = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            content = pages.get(self.path)
            self.send_response(200 if content is not None else 404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            if content is not None:
                self.wfile.write(content.encode())

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", pages
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def _run_browser(chrome, browser_origin, tmp_path, scenario, setup=""):
    origin, pages = browser_origin
    finish = r"""
<script>
(async () => {
  SCENARIO
  h.check(h.unexpected.length === 0, 'Unexpected network requests: ' + h.unexpected);
  document.getElementById('outcome').textContent = JSON.stringify({passed: true});
})().catch(error => {
  document.getElementById('outcome').textContent = JSON.stringify({
    passed: false, error: error.stack || String(error),
    requests: h.requests, mounts: h.mounts.length, destroys: h.destroys.length,
    scripts: h.scripts, timers: h.timers, lifecycle: h.lifecycle,
    status: h.status('tutoring'), assessmentStatus: h.status('assessment'),
  });
});
</script>
"""
    page_path = "/" + tmp_path.name
    pages[page_path] = (
        "<!doctype html><html><head>"
        + BOOTSTRAP
        + "<script>" + setup + "</script>"
        + "<script>" + CLIENT.read_text() + "</script>"
        + finish.replace("SCENARIO", scenario)
        + "</body></html>"
    )
    cache = ROOT / ".cache/tavus-validation"
    cache.mkdir(parents=True, exist_ok=True)
    try:
        run = subprocess.run(
            [
                chrome, "--headless", "--no-first-run", "--no-default-browser-check",
                "--disable-background-networking", "--disable-sync", "--disable-component-update",
                f"--user-data-dir={tmp_path / 'profile'}", "--virtual-time-budget=6000",
                "--dump-dom", origin + page_path,
            ],
            env={**os.environ, "TMPDIR": str(cache)},
            capture_output=True, text=True, timeout=30, check=True,
        )
    finally:
        pages.pop(page_path, None)
    outcome = re.search(r'<output id="outcome">([^<]*)</output>', run.stdout)
    assert outcome, f"No browser outcome: {run.stderr[-2000:]}"
    text = unescape(outcome[1])
    assert text != "not finished", f"Browser scenario did not finish: {run.stderr[-2000:]}"
    result = json.loads(text)
    assert result["passed"], result.get("error", "") + "\n" + json.dumps(result, indent=2)


@pytest.fixture
def browser(chrome, browser_origin, tmp_path):
    return partial(_run_browser, chrome, browser_origin, tmp_path)


@pytest.mark.parametrize("mode", ["tutoring", "assessment"])
def test_success_attributes_memory_and_protocol(browser, mode):
    context = (
        {"mode": "tutoring", "session_id": "session-one", "course_id": "course-one"}
        if mode == "tutoring"
        else {"mode": "assessment", "assessment_id": "assessment-one", "course_id": "course-one"}
    )
    browser(
        r"""
        await h.until(() => /Ready/i.test(h.status()), 'embed did not become ready');
        const element = h.mounts[0], bridge = window.digitalProfessorTavus;
        const binding = h.requests.find(request => request.path.endsWith('/context'));
        h.check(binding.options.method === 'POST', 'context was not POSTed');
        h.check(JSON.stringify(binding.body) === JSON.stringify(h.context), 'bridge context payload changed');
        h.check(binding.options.headers['content-type'] === 'application/json', 'missing JSON header');
        const deployment = h.config.deployment_id;
        h.check(element.getAttribute('deployment-id') === deployment, 'wrong deployment');
        h.check(element.getAttribute('conversational-context') === h.session.context, 'missing session binding');
        h.check(element.getAttribute('custom-greeting') === h.session.custom_greeting, 'missing greeting');
        h.check(element.getAttribute('camera-on-start') === 'off', 'camera starts automatically');
        h.check(!element.hasAttribute('auto-start'), 'call starts automatically');
        h.check(element.getAttribute('memory-stores') ===
          `${deployment}-${h.context.mode}-${h.context.session_id || h.context.assessment_id}`,
          'memory is not isolated by deployment, mode, and session');
        h.check(!bridge.speakText('Before the call'), 'echo allowed before conversation started');
        h.emit(element, 'conversation-started');
        h.check(bridge.speakText('Backend answer'), 'connected echo rejected');
        h.check(JSON.stringify(h.messages[0]) === JSON.stringify({
          event_type: 'conversation.echo', properties: {modality: 'text', text: 'Backend answer', done: true},
        }), 'wrong backend echo protocol');
        h.check(!bridge.speakText('🙂'.repeat(751)), 'UTF-8 echo byte limit ignored');
        h.check(h.messages.length === 1, 'oversized echo was sent');
        const utterance = properties => h.emit(element, 'protocol-message', {event_type: 'conversation.utterance', properties});
        utterance({role: 'user', speech: 'partial', final: false});
        h.emit(element, 'protocol-message', {event_type: 'other', properties: {role: 'user', speech: 'ignored'}});
        h.emit(element, 'protocol-message', null);
        utterance({role: 'user', speech: 42});
        h.check(h.transcripts.length === 0, 'partial or invalid transcript accepted');
        utterance({role: 'user', speech: 'My final answer', final: true});
        h.check(JSON.stringify(h.transcripts) === JSON.stringify([[h.context.mode, 'My final answer']]), 'final transcript not bridged');
        utterance({role: 'pal', speech: 'Tutor reply'});
        utterance({role: 'replica', speech: 'Another reply'});
        h.check(h.refreshes.length === (h.context.mode === 'tutoring' ? 3 : 2), 'protocol refresh missing');
        h.check(h.refreshes.every(call => call[0] === h.context.mode), 'wrong view refreshed');
        h.emit(element, 'conversation-ended');
        h.check(!bridge.speakText('After the call'), 'echo allowed after call ended');
        h.check(h.scripts.length === 1 && h.scripts[0].includes('@tavus/embed@latest'), 'wrong embed loader');
        """,
        setup="h.switchTo(" + json.dumps(context) + ");",
    )


def test_rejected_config_is_refetched_on_retry(browser):
    browser(
        r"""
        await h.until(() => h.mounts.length === 1 && /Ready/i.test(h.status()));
        h.check(h.count('config') === 2, 'rejected config promise was cached');
        h.check(h.count('context') === 1, 'context requested before valid config');
        h.check(h.timers.includes(1000), 'first retry did not use 1000ms backoff');
        """,
        setup="h.onConfig = () => h.count('config') === 1 ? Promise.reject(Error('offline')) : h.response(h.config);",
    )


def test_failed_script_is_loaded_again(browser):
    browser(
        r"""
        await h.until(() => h.mounts.length === 1 && /Ready/i.test(h.status()));
        h.check(h.scripts.length === 2, 'failed script promise was reused');
        h.check(h.count('config') === 2 && h.count('context') === 2, 'retry did not bind with fresh config');
        """,
        setup=r"""
        h.scriptPlan = (script, attempt) => {
          if (attempt === 1) script.dispatchEvent(new Event('error'));
          else { h.defineEmbed(); script.dispatchEvent(new Event('load')); }
        };
        """,
    )


def test_failed_embed_is_destroyed_before_replacement(browser):
    browser(
        r"""
        await h.until(() => h.mounts.length === 1);
        const old = h.mounts[0], gate = h.deferred();
        h.onDestroy = element => element === old ? gate.promise : Promise.resolve();
        h.emit(old, 'error', {message: 'temporary connection failure'});
        await h.until(() => h.destroys.includes(old), 'failed embed was not destroyed');
        await h.sleep(150);
        h.check(h.mounts.length === 1, 'replacement mounted before destruction finished');
        gate.resolve();
        await h.until(() => h.mounts.length === 2);
        h.check(!old.isConnected && h.mounts[1].isConnected, 'failed embed remains in DOM');
        h.check(h.destroys.filter(element => element === old).length === 1, 'embed destroyed twice');
        h.check(h.lifecycle.indexOf('destroy-end:1') < h.lifecycle.indexOf('mount:2'), 'destruction not serialized');
        """,
    )


@pytest.mark.parametrize("failure", ["origin", "auth", "config"])
def test_terminal_failure_allows_manual_retry_with_fresh_deployment(browser, failure):
    setup = {
        "origin": "",
        "auth": "h.onContext = () => h.response({detail: 'Unauthorized session binding'}, 401);",
        "config": "h.config = {enabled: false, deployment_id: 'deployment-fixture', disabled_reason: 'Missing Tavus configuration'};",
    }[failure]
    browser(
        """
        const failure = """ + json.dumps(failure) + r""";
        if (failure === 'origin') {
          await h.until(() => h.mounts.length === 1);
          h.emit(h.mounts[0], 'error', {message: 'Origin not allowed'});
        }
        await h.until(() => h.retry(), 'terminal failure did not offer visible Retry Tavus');
        h.check(/Retry Tavus/i.test(h.retry().textContent), 'retry control is not labeled');
        if (failure === 'origin') {
          h.check(h.status().includes(window.location.origin), 'origin diagnostic omits exact browser origin');
          h.check(h.status().includes('deployment-fixture'), 'origin diagnostic omits configured deployment');
          h.check(!h.status().includes('9c271dfc-bd31-405e-9d42-fef04ed56c6b'), 'hardcoded deployment remains');
        }
        const requests = h.requests.length, mounts = h.mounts.length;
        h.noise(); await h.sleep(500);
        h.check(h.requests.length === requests && h.mounts.length === mounts, 'terminal failure automatically retried');
        h.config = {enabled: true, deployment_id: 'replacement-deployment'};
        h.onContext = null;
        h.retry().click();
        await h.until(() => h.mounts.length === mounts + 1 && /Ready/i.test(h.status()), 'manual retry did not recover');
        h.check(h.count('config') === 2, 'manual retry did not re-fetch config');
        h.check(h.mounts.at(-1).getAttribute('deployment-id') === 'replacement-deployment', 'manual retry reused old deployment');
        h.check(h.mounts.at(-1).getAttribute('memory-stores') === 'replacement-deployment-tutoring-session-one', 'memory reused old deployment');
        """,
        setup=setup,
    )


@pytest.mark.parametrize("stage", ["config", "config-body", "context", "context-body", "script", "ready"])
def test_hung_initialization_has_bounded_attempts_and_manual_recovery(browser, stage):
    setup = {
        "config": "h.onConfig = () => new Promise(() => {});",
        "config-body": "h.onConfig = () => Promise.resolve({ok: true, json: () => new Promise(() => {})});",
        "context": "h.onContext = () => new Promise(() => {});",
        "context-body": "h.onContext = () => Promise.resolve({ok: true, json: () => new Promise(() => {})});",
        "script": "h.scriptPlan = () => {};",
        "ready": "h.autoReady = false;",
    }[stage]
    browser(
        r"""
        await h.until(() => h.count('config') >= 3 && h.retry(), 'hung initialization never exhausted its retry budget');
        await h.sleep(250);
        h.check(h.count('config') === 3, 'initialization did not stop at three attempts');
        h.check(h.timers.includes(1000) && h.timers.includes(2000), 'retry backoff was not 1000/2000ms');
        h.check(h.timers.includes(15000), 'missing 15000ms initialization timeout');
        const requests = h.requests.length, mounts = h.mounts.length;
        for (let i = 0; i < 4; i++) { h.noise(); await h.sleep(80); }
        h.check(h.requests.length === requests && h.mounts.length === mounts, 'refresh reset exhausted budget');
        h.onConfig = null; h.onContext = null; h.autoReady = true;
        h.scriptPlan = script => { h.defineEmbed(); script.dispatchEvent(new Event('load')); };
        h.retry().click();
        await h.until(() => h.mounts.length === mounts + 1 && /Ready/i.test(h.status()), 'manual retry after timeout failed');
        h.check(h.count('config') === 4, 'manual retry did not restart with fresh config');
        """,
        setup=setup,
    )


@pytest.mark.parametrize("context", [None, "", "   ", 42])
def test_invalid_session_context_never_mounts(browser, context):
    browser(
        r"""
        await h.until(() => h.retry(), 'invalid session context did not report recoverable failure');
        h.check(h.mounts.length === 0, 'invalid conversational context was mounted');
        h.check(h.count('context') <= 3, 'invalid context retries are unbounded');
        const requests = h.requests.length;
        h.noise(); await h.sleep(500);
        h.check(h.requests.length === requests, 'invalid context refresh restarted requests');
        h.session.context = 'Now valid signed context';
        h.retry().click();
        await h.until(() => h.mounts.length === 1 && /Ready/i.test(h.status()));
        """,
        setup="h.session.context = " + json.dumps(context) + ";",
    )


def test_context_switch_waits_for_destroy_and_only_mounts_latest(browser):
    browser(
        r"""
        await h.until(() => h.mounts.length === 1 && /Ready/i.test(h.status()));
        const old = h.mounts[0], gate = h.deferred();
        h.onDestroy = element => element === old ? gate.promise : Promise.resolve();
        h.switchTo({mode: 'assessment', assessment_id: 'superseded-assessment'});
        await h.until(() => h.destroys.includes(old));
        h.switchTo({mode: 'tutoring', session_id: 'latest-session'});
        await h.sleep(100);
        h.check(h.mounts.length === 1, 'context switch mounted while old destruction was pending');
        gate.resolve();
        await h.until(() => h.mounts.length === 2 && /Ready/i.test(h.status()));
        h.check(h.mounts[1].getAttribute('memory-stores') === 'deployment-fixture-tutoring-latest-session', 'superseded context mounted');
        h.check(!old.isConnected, 'old context element was not removed');
        const status = h.status();
        h.emit(old, 'error', {message: 'Origin not allowed'});
        h.emit(old, 'ready'); h.emit(old, 'conversation-ended');
        h.emit(old, 'protocol-message', {event_type: 'conversation.utterance', properties: {role: 'user', speech: 'stale'}});
        h.noise(); await h.sleep(100);
        h.check(h.status() === status && h.mounts.length === 2 && h.transcripts.length === 0, 'stale embed changed live context');
        """,
    )


@pytest.mark.parametrize("settlement", ["resolve", "reject"])
def test_stale_context_request_cannot_mount_or_overwrite_status(browser, settlement):
    browser(
        """
        const settlement = """ + json.dumps(settlement) + r""";
        await h.until(() => h.count('context') === 1);
        h.switchTo({mode: 'assessment', assessment_id: 'new-assessment'});
        await h.until(() => h.mounts.length === 1 && /Ready/i.test(h.status()));
        const status = h.status(), requests = h.requests.length;
        if (settlement === 'resolve') h.stale.resolve(await h.response({context: 'STALE context'}));
        else h.stale.reject(Error('late failure from old context'));
        await h.sleep(350);
        h.check(h.mounts.length === 1 && h.requests.length === requests, 'stale request triggered mounting or retries');
        h.check(h.status() === status, 'stale request overwrote current status');
        h.check(h.mounts[0].getAttribute('memory-stores') === h.config.deployment_id+'-assessment-new-assessment', 'wrong context mounted');
        h.check(h.mounts[0].getAttribute('conversational-context') !== 'STALE context', 'stale binding used');
        """,
        setup=r"""
        h.stale = h.deferred();
        h.onContext = request => request.body.session_id === 'session-one' ? h.stale.promise : h.response(h.session);
        """,
    )


@pytest.mark.parametrize("state", ["ready", "connected", "ended"])
def test_refresh_events_preserve_healthy_and_user_ended_calls(browser, state):
    browser(
        """
        const state = """ + json.dumps(state) + r""";
        await h.until(() => h.mounts.length === 1 && /Ready/i.test(h.status()));
        const element = h.mounts[0];
        if (state !== 'ready') h.emit(element, 'conversation-started');
        if (state === 'ended') h.emit(element, 'conversation-ended');
        const status = h.status(), requests = h.requests.length;
        for (let i = 0; i < 5; i++) { h.noise(); await h.sleep(80); }
        h.check(h.mounts.length === 1 && h.destroys.length === 0 && element.isConnected, 'refresh disrupted a healthy/user-ended call');
        h.check(h.requests.length === requests && h.status() === status, 'refresh reinitialized healthy/user-ended call');
        h.switchTo(null);
        await h.until(() => h.destroys.length === 1 && !element.isConnected, 'leaving context did not destroy embed');
        h.check([...document.querySelectorAll('.dp-tavus-host')].every(host => host.closest('.panel').classList.contains('hidden')), 'Tavus panel visible on unrelated tab');
        h.check(!window.digitalProfessorTavus.speakText('Left context'), 'departed embed still accepts echo');
        """,
    )


def test_ready_error_loops_do_not_reset_budget_but_context_change_does(browser):
    browser(
        r"""
        for (let attempt = 1; attempt <= 3; attempt++) {
          await h.until(() => h.mounts.length === attempt && /Ready/i.test(h.status()));
          h.emit(h.mounts.at(-1), 'error', {message: 'temporary connection failure'});
        }
        await h.until(() => h.retry(), 'ready/error loop never exhausted budget');
        const requests = h.requests.length;
        for (let i = 0; i < 5; i++) { h.noise(); await h.sleep(80); }
        h.check(h.mounts.length === 3 && h.count('config') === 3 && h.requests.length === requests, 'ready event reset attempt budget');
        h.switchTo({mode: 'tutoring', session_id: 'fresh-session'});
        await h.until(() => h.mounts.length === 4 && /Ready/i.test(h.status()));
        h.check(h.mounts.at(-1).getAttribute('memory-stores') === 'deployment-fixture-tutoring-fresh-session', 'true context change did not reset budget');
        """,
    )


def test_assessment_face_choice_survives_retry_and_waits_for_cleanup(browser):
    browser(
        r"""
        const ouvunc = '9c271dfc-bd31-405e-9d42-fef04ed56c6b';
        const alisa = '05726aba-df97-4fe4-96eb-bbf14a534c76';
        const select = document.querySelector('#assessment select[aria-label="Change faces"]');
        h.check(select.value === '', 'assessment overrides configured default');
        h.check(!document.querySelector('#chat select'), 'tutoring gained a selector');
        const change = value => {
          select.value = value;
          select.dispatchEvent(new Event('change'));
        };
        await h.until(() => /Ready/i.test(h.status()));
        const old = h.mounts[0], gate = h.deferred();
        h.onDestroy = element => element === old ? gate.promise : Promise.resolve();
        change(alisa);
        await h.until(() => h.destroys.includes(old));
        h.check(select.disabled, 'selector unlocked during cleanup');
        change(ouvunc);
        h.check(select.value === alisa, 'disabled change replaced selection');
        h.noise(); await h.sleep(20);
        h.check(h.mounts.length === 1, 'face mounted before cleanup');
        gate.resolve();
        await h.until(() => h.mounts.length === 2 && /Ready/i.test(h.status()));
        const selected = h.mounts[1];
        h.check(!select.disabled && selected.getAttribute('deployment-id') === alisa, 'wrong selected face');
        h.emit(selected, 'error', {message: 'temporary connection failure'});
        await h.until(() => h.mounts.length === 3 && /Ready/i.test(h.status()));
        const retried = h.mounts[2];
        h.check(retried.getAttribute('deployment-id') === alisa, 'retry lost selected deployment');
        h.check(retried.getAttribute('memory-stores') === `${alisa}-assessment-assessment-one`, 'retry lost memory');
        for (const request of h.requests.filter(item => item.path.endsWith('/context'))) {
          h.check(JSON.stringify(request.body) === JSON.stringify(h.context), 'face altered DP context');
        }
        for (const state of ['connecting', 'connected', 'disconnecting']) {
          h.emit(retried, 'state-change', {state});
          h.check(select.disabled, 'selector unlocked while ' + state);
          change(ouvunc);
          h.check(select.value === alisa && h.mounts.length === 3, 'busy change remounted');
        }
        h.emit(retried, 'conversation-ended');
        h.check(!select.disabled, 'ended call did not unlock selector');
        change(ouvunc);
        await h.until(() => h.mounts.length === 4 && /Ready/i.test(h.status()));
        h.check(h.mounts[3].getAttribute('memory-stores') === `${ouvunc}-assessment-assessment-one`, 'original memory lost');
        """,
        setup="h.switchTo({mode: 'assessment', assessment_id: 'assessment-one'});",
    )
