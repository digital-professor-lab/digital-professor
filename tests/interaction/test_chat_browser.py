"""Execute the real chat page in local headless Chrome, without browser packages."""

import html
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[2]
PAGE = ROOT / "src/digital_professor/webapp/static/index.html"
CACHE = ROOT / ".cache/chat-validation"

BOOTSTRAP = """
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'">
<script>
localStorage.clear();
window.testLogs=[];
window.testUnhandled=[];
for(const level of ['warn','error']){
  console[level]=(...args)=>testLogs.push({level,text:args.map(x=>String(x?.stack||x)).join(' ')});
}
window.addEventListener('unhandledrejection',e=>{testUnhandled.push(String(e.reason));e.preventDefault()});
window.addEventListener('error',e=>testUnhandled.push(e.message));
window.fetch=async path=>Response.json(
  path.endsWith('/catalog')?{providers:[]}:path.endsWith('/status')?{provider:{}}:[]
);
</script>
"""

SETUP = r"""
const check=(value,message)=>{if(!value)throw Error(message)};
const tick=()=>new Promise(resolve=>setTimeout(resolve,0));
const until=async condition=>{
  for(let i=0;i<100;i++){if(condition())return;await new Promise(r=>setTimeout(r,10))}
  throw Error('Timed out waiting for browser state');
};
await startup;
testLogs.length=0;
const source={filename:'course.pdf',page_number:2,line_start:3,line_end:8,
  highlight_url:'/source-link-that-must-not-render'};
const answer={message:'$-\\cos^{2}(x) + \\frac{1}{2}$',sources:[source]};
const transcript=[
  {role:'student',content:'Explain the derivative'},
  {role:'assistant',content:answer.message,sources:[source]}
];
state.sessionId='fixture';
state.assessmentId=null;
$('#courseSelect').innerHTML='<option value="demo">Demo course</option>';
$('#startPanel').classList.add('hidden');
$('#chatPanel').classList.remove('hidden');
$('#chatMessages').textContent='';
window.digitalProfessorTavus.speakText=()=>Promise.resolve();
const realRefresh=window.digitalProfessorTavus.refreshTutoringSession;
window.digitalProfessorTavus.refreshTutoringSession=async()=>{};
const requests=[];
const reply=(data,status=200)=>Response.json(data,{status});
window.fetch=async(path,options={})=>{
  requests.push({path,options});
  if(path.endsWith('/turns'))return reply(answer);
  if(path.endsWith('/activity'))return reply({turns:[],events:[]});
  if(path==='/api/sessions')return reply({session_id:'recovered'});
  return reply({transcript});
};
const turnPosts=()=>requests.filter(r=>r.path.endsWith('/turns')&&r.options.method==='POST');
const assistantMessages=()=>document.querySelectorAll('#chatMessages .assistant:not(.typing)');
const noChatError=()=>check(!/Request failed|fixture technical/i.test($('#chatMessages').textContent),
  'technical failure leaked into chat');
const unlocked=()=>check(!$('#sendButton').disabled&&!$('#chatInput').readOnly&&
  !document.querySelector('#chatMessages .typing'),'composer or typing indicator stayed pending');
const noSources=()=>check(!document.querySelector(
  '#chatMessages a,#activityList a,#assessmentQuestionPanel a[href*="source-link-that-must-not-render"],#assessmentEvaluationPanel a[href*="source-link-that-must-not-render"],.sources'),
  'course source links were rendered');
const ancillaryStatus=()=>{
  const status=$('#turnProgressText');
  check(status.getAttribute('role')==='status','turn status is not accessible');
  check(/received|saved/i.test(status.textContent),'status does not acknowledge the saved response');
  check(/do not resend|don.t resend|no need to resend/i.test(status.textContent),
    'ancillary failure does not tell the student not to resend: '+status.textContent);
  check(!$('#turnProgressWrap').classList.contains('hidden'),'warning is hidden');
};
const logged=needle=>check(testLogs.some(entry=>entry.text.includes(needle)),
  'technical error missing from console: '+needle);
"""


@pytest.fixture
def browser_page(tmp_path: Path):
    # Fail before launching Chrome if pytest was not given a project-local basetemp.
    assert tmp_path.resolve().is_relative_to(CACHE.resolve()), (
        "Run with TMPDIR=$PWD/.cache/chat-validation and "
        "--basetemp=.cache/chat-validation/pytest-chat"
    )
    browsers = (
        shutil.which("chromium"),
        shutil.which("google-chrome"),
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    )
    chrome = next((path for path in browsers if path and Path(path).is_file()), None)
    if not chrome or (hasattr(os, "geteuid") and os.geteuid() == 0):
        pytest.skip("Requires a local Chromium browser running as a non-root user")

    def run(scenario: str) -> None:
        script = (
            '<output id="chat-test-outcome">not finished</output><script>(async()=>{'
            + SETUP
            + scenario
            + """
            await tick();
            check(testUnhandled.length===0,'Unhandled browser errors: '+testUnhandled.join('; '));
            document.getElementById('chat-test-outcome').textContent='passed';
            })().catch(error=>{
              document.getElementById('chat-test-outcome').textContent=String(error.stack||error);
            });</script>
            """
        )
        page = tmp_path / "chat.html"
        page.write_text(
            PAGE.read_text().replace("<head>", "<head>" + BOOTSTRAP).replace(
                "</body>", "<script>" + PAGE.with_name("class-tools.js").read_text() + "</script>" + script + "</body>"
            )
        )
        env = dict(os.environ, TMPDIR=str(tmp_path), TMP=str(tmp_path), TEMP=str(tmp_path))
        result = subprocess.run(
            [
                chrome, "--headless", "--no-first-run", "--disable-background-networking",
                "--disable-sync", "--disable-component-update",
                f"--user-data-dir={tmp_path / 'profile'}", "--virtual-time-budget=6500",
                "--dump-dom", page.as_uri(),
            ],
            capture_output=True, text=True, timeout=30, check=True, env=env,
        )
        outcome = re.search(r'<output id="chat-test-outcome">([^<]*)</output>', result.stdout)
        assert outcome and html.unescape(outcome[1]) == "passed", (
            html.unescape(outcome[1]) if outcome else "No browser result: " + result.stderr[-2000:]
        )

    return run


def test_speech_math_and_plain_prose_execute_in_browser(browser_page):
    browser_page(r"""
    const cases=[
      ['$-\\cos^{2}(x) + \\frac{1}{2}$','negative cosine squared of x plus start fraction 1 over 2 end fraction'],
      ['$-\\cos(x^2)$','negative cosine of x squared'],
      ['$-\\cos(x)^2$','negative cosine squared of x'],
      ['$-\\cos{x}^2$','negative cosine of x squared'],
      ['$\\ln{e}^x$','natural log of e to the power of x'],
      ['$\\frac{1}{\\frac{x}{y}}$','start fraction 1 over start fraction x over y end fraction end fraction'],
      ['$\\sin^2(x) + x^3 + y^{4}$','sine squared of x plus x cubed plus y to the power of 4'],
      ['a * b / c + d','a times b over c plus d'],
      ['$\\alpha + \\beta + \\gamma + \\delta + \\theta + \\pi$',
        'alpha plus beta plus gamma plus delta plus theta plus pi'],
      ['$\\ln x + \\log y + \\exp z + \\sqrt{4}$',
        'natural log of x plus log of y plus exponential of z plus square root of 4 end root'],
      ['$\\arcsin x + \\arccos y + \\arctan z$','arc sine of x plus arc cosine of y plus arc tangent of z'],
      ['$\\tan^3(x) + \\sec^4(y) + \\csc^5(z) + \\cot^6(t)$',
        'tangent cubed of x plus secant to the power of 4 of y plus cosecant to the power of 5 of z plus cotangent to the power of 6 of t'],
      ['$\\dfrac{d}{dx} + \\frac{d}{dx}$','derivative with respect to x plus derivative with respect to x'],
      ['$\\dfrac{3}{4} \\cdot x \\times y \\pm z \\mp t + \\infty$',
        'start fraction 3 over 4 end fraction times x times y plus or minus z minus or plus t plus infinity'],
      ['$\\left x\\right\\, +\\; y\\!$','x plus y'],
      [' \n Explain   this\tstep. \n','Explain this step.'],
      ['The cosine of an angle is useful. Please explain this step.',
        'The cosine of an angle is useful. Please explain this step.']
    ];
    for(const [input,expected] of cases){
      const actual=toTavusSpeech(input);
      check(actual===expected,JSON.stringify(input)+' produced '+JSON.stringify(actual)+' not '+JSON.stringify(expected));
      check(toTavusSpeech(actual)===actual,'speech was not idempotent: '+JSON.stringify(actual));
    }
    let spoken;
    const speech=Promise.resolve('voice completed');
    window.digitalProfessorTavus.speakText=text=>{spoken=text;return speech};
    check(speakForTavus(answer.message)===speech,'speech Promise was discarded');
    check(spoken===cases[0][1],'speakForTavus did not convert the message');
    const questionSpeech=assessmentQuestionSpeech({
      prompt_latex:'Compare $-\\cos^2(x)$ with $-\\cos(x^2)$.',
      choices:[{choice_id:'A',content_latex:'$\\ln(x)$'}]
    },20,20);
    check(questionSpeech==='Question 20 of 20. Compare negative cosine squared of x with negative cosine of x squared. A: natural log of x',
      'assessment speech lost math scope or the active question count: '+questionSpeech);
    check(speakForTavus(questionSpeech)===speech&&spoken===questionSpeech,
      'assessment speech changed on repeat normalization');
    """)


@pytest.mark.parametrize("newer_draft", [False, True])
def test_successful_form_keeps_pending_and_newer_draft(browser_page, newer_draft):
    browser_page("const newerDraft=" + json.dumps(newer_draft) + ";" + r"""
    let finish;
    const fetchNormally=window.fetch;
    window.fetch=(path,options={})=>{
      if(path.endsWith('/turns')){
        requests.push({path,options});
        return new Promise(resolve=>finish=resolve);
      }
      return fetchNormally(path,options);
    };
    let spoken;
    window.digitalProfessorTavus.speakText=text=>{spoken=text;return Promise.resolve()};
    $('#chatInput').value='Explain the derivative';
    $('#chatForm').requestSubmit();
    check(turnPosts().length===1&&$('#sendButton').disabled,'form did not issue exactly one pending request');
    check($('#chatInput').value==='Explain the derivative','pending draft was cleared');
    if(newerDraft)$('#chatInput').value='My next question';
    finish(reply(answer));
    await until(()=>!$('#sendButton').disabled);
    await tick();
    check($('#chatInput').value===(newerDraft?'My next question':''),'success erased a newer draft or did not clear submitted text');
    check(document.querySelectorAll('#chatMessages .student').length===1&&assistantMessages().length===1,
      'successful form duplicated or omitted a conversation bubble');
    check(assistantMessages()[0].textContent.includes('\\cos'),'math response was lost');
    check(spoken==='negative cosine squared of x plus start fraction 1 over 2 end fraction','math speech failed');
    check(turnPosts().length===1,'successful turn was posted again');
    noChatError();noSources();unlocked();
    """)


@pytest.mark.parametrize("failure", ["post", "http", "recovery-create", "recovery-post", "other-404"])
def test_request_failures_preserve_draft_without_assistant_error(browser_page, failure):
    browser_page("const failure=" + json.dumps(failure) + ";" + r"""
    window.fetch=async(path,options={})=>{
      requests.push({path,options});
      if(path==='/api/sessions'){
        if(failure==='recovery-create')throw Error('fixture technical recovery create');
        return reply({session_id:'recovered'});
      }
      if(path.endsWith('/turns')){
        if(failure==='post')throw Error('fixture technical POST');
        if(failure==='http')return reply({detail:'fixture technical upstream'},503);
        if(failure==='other-404')return reply({detail:'fixture technical route missing'},404);
        if(path.includes('/fixture/'))return reply({detail:'Session not found'},404);
        return reply({detail:'fixture technical recovered POST'},503);
      }
      return reply({turns:[]});
    };
    const draft='Explain the derivative';
    $('#chatInput').value=draft;
    $('#chatForm').requestSubmit();
    await until(()=>!$('#sendButton').disabled);
    check($('#chatInput').value===draft,'request failure lost the draft');
    check(assistantMessages().length===0,'request failure created an assistant message');
    check(document.querySelectorAll('#chatMessages .student').length===1,'request failure duplicated student input');
    const creates=requests.filter(r=>r.path==='/api/sessions');
    check(creates.length===(failure.startsWith('recovery')?1:0),'incorrect session recovery count');
    check(turnPosts().length===(failure==='recovery-post'?2:1),'request replayed unexpectedly');
    const status=$('#turnProgressText');
    check(status.getAttribute('role')==='status','failure is not an accessible non-chat status');
    check(/retry|try again|connection|draft|send again/i.test(status.textContent),'failure status is not actionable');
    check(!$('#turnProgressWrap').classList.contains('hidden'),'failure status hidden');
    logged('fixture technical');noChatError();unlocked();
    """)


@pytest.mark.parametrize("newer_draft", [False, True])
def test_failed_direct_turn_returns_undefined_and_preserves_initial_question(browser_page, newer_draft):
    browser_page("const newerDraft=" + json.dumps(newer_draft) + ";" + r"""
    $('#chatInput').value=newerDraft?'A newer draft':'';
    window.fetch=async()=>{throw Error('fixture technical initial turn')};
    const out=await sendTurn('Initial question');
    check(out===undefined,'failed turn returned success');
    check($('#chatInput').value===(newerDraft?'A newer draft':'Initial question'),
      'failed initial question was lost or overwrote a newer draft');
    check(assistantMessages().length===0,'initial turn failure appeared as an assistant');
    logged('fixture technical initial turn');noChatError();unlocked();
    """)


@pytest.mark.parametrize(
    "failure",
    ["voice-sync", "voice-async", "refresh", "refresh-network", "activity", "activity-network", "transition"],
)
def test_ancillary_failure_keeps_success_and_never_reposts(browser_page, failure):
    browser_page("const failure=" + json.dumps(failure) + ";" + r"""
    const error=Object.assign(Error('fixture technical '+failure),{status:404});
    error.message+=' Session not found';
    if(failure==='voice-sync')window.digitalProfessorTavus.speakText=()=>{throw error};
    if(failure==='voice-async')window.digitalProfessorTavus.speakText=()=>Promise.reject(error);
    if(failure==='refresh')window.digitalProfessorTavus.refreshTutoringSession=()=>Promise.reject(error);
    if(failure==='activity')loadActivity=async()=>{throw error};
    if(failure==='transition')transitionTutoringToAssessment=async()=>{throw error};
    if(failure==='refresh-network'||failure==='activity-network'){
      const fetchNormally=window.fetch;
      if(failure==='refresh-network')window.digitalProfessorTavus.refreshTutoringSession=realRefresh;
      window.fetch=(path,options={})=>{
        if(path===(failure==='refresh-network'?'/api/sessions/fixture':'/api/sessions/fixture/activity')){
          requests.push({path,options});return Promise.reject(error);
        }
        return fetchNormally(path,options);
      };
    }
    const out=await sendTurn('Explain the derivative');
    await until(()=>testLogs.some(entry=>entry.text.includes('fixture technical')));
    check(out?.message===answer.message,'ancillary failure changed successful return value');
    check(turnPosts().length===1&&!requests.some(r=>r.path==='/api/sessions'),
      'ancillary Session-not-found error triggered recovery or repost');
    check(assistantMessages().length===1&&document.querySelectorAll('#chatMessages .student').length===1,
      'ancillary failure duplicated or lost a bubble');
    ancillaryStatus();logged('fixture technical');noChatError();unlocked();
    """)


def test_successful_recovery_uses_same_ancillary_error_handling(browser_page):
    browser_page(r"""
    const fetchNormally=window.fetch;
    window.fetch=(path,options={})=>{
      if(path==='/api/sessions/fixture/turns'){
        requests.push({path,options});return Promise.resolve(reply({detail:'Session not found'},404));
      }
      return fetchNormally(path,options);
    };
    window.digitalProfessorTavus.speakText=()=>Promise.reject(
      Object.assign(Error('fixture technical Session not found in voice'),{status:404})
    );
    const out=await sendTurn('Explain the derivative');
    check(out?.message===answer.message,'recovered success became a failure');
    check(state.sessionId==='recovered'&&localStorage.getItem('digitalProfessorSessionId')==='recovered',
      'recovered session was not persisted');
    check(turnPosts().length===2&&requests.filter(r=>r.path==='/api/sessions').length===1,
      'successful recovery replayed a saved turn');
    check(turnPosts().every(r=>JSON.parse(r.options.body).text==='Explain the derivative'),
      'recovery changed preserved student input');
    check(assistantMessages().length===1&&document.querySelectorAll('#chatMessages .student').length===1,
      'recovery duplicated conversation');
    ancillaryStatus();logged('fixture technical');noChatError();unlocked();
    """)


def test_successful_form_clears_submitted_draft_despite_voice_failure(browser_page):
    browser_page(r"""
    window.digitalProfessorTavus.speakText=()=>Promise.reject(Error('fixture technical voice failure'));
    $('#chatInput').value='Explain the derivative';
    $('#chatForm').requestSubmit();
    await until(()=>!$('#sendButton').disabled);
    await tick();
    check($('#chatInput').value==='','saved turn left a resendable submitted draft');
    check(turnPosts().length===1&&assistantMessages().length===1,'voice failure changed chat success');
    ancillaryStatus();logged('fixture technical voice failure');noChatError();unlocked();
    """)


def test_start_failure_is_non_chat_and_keeps_initial_question(browser_page):
    browser_page(r"""
    $('#initialQuestion').value='My original question';
    window.fetch=async()=>{throw Error('fixture technical session creation')};
    await $('#startButton').onclick();
    check($('#initialQuestion').value==='My original question','session creation failure lost initial input');
    check(!$('#startButton').disabled,'session creation failure locked start controls');
    check($('#startResult').textContent.length>0,'session creation failure has no non-chat status');
    check(assistantMessages().length===0,'session creation failure became an assistant message');
    noChatError();
    """)


def test_restored_voice_refreshed_and_activity_transcripts_have_no_sources(browser_page):
    browser_page(r"""
    window.fetch=async(path,options={})=>{
      requests.push({path,options});
      if(path.endsWith('/activity'))return reply({
        turns:[{turn_id:'turn-1',input:'Explain the derivative',recognized_input:'Explain the derivative',
          output:answer.message,sources:[source],decision_summary:{}}],
        events:[{event:'assessment_evaluated',details:{
          evaluation:{correctness_score:0.5,feedback_latex:'Try factoring.',grounding_refs:[source]}}}]
      });
      return reply({transcript});
    };
    localStorage.setItem('digitalProfessorSessionId','fixture');
    await restoreSession();
    check(assistantMessages().length===1,'saved transcript did not restore');
    check($('#activityList').textContent.includes('Explain the derivative'),'tutoring activity did not render');
    noSources();
    state.assessmentId='assessment-fixture';
    transcript.push({role:'assistant',content:'A voice response',sources:[source]});
    $('#chatInput').value='Unsent draft';
    await realRefresh(20);
    check(assistantMessages().length===2&&$('#chatMessages').textContent.includes('A voice response'),
      'shared voice transcript did not refresh');
    check($('#activityList').textContent.includes('Try factoring.'),'assessment activity did not render');
    check($('#chatInput').value==='Unsent draft','voice refresh erased a draft');
    const originalBubble=assistantMessages()[0];
    await realRefresh();
    check(assistantMessages()[0]===originalBubble,'unchanged transcript ignored fingerprint cache');
    check(requests.filter(r=>r.path==='/api/sessions/fixture').slice(1).every(r=>r.options.cache==='no-store'),
      'voice refresh did not bypass network cache');
    noSources();
    """)


def test_refresh_rendering_errors_are_not_swallowed_as_network_failures(browser_page):
    browser_page(r"""
    const originalBubble=bubble;
    bubble=()=>{throw Error('fixture render defect')};
    let caught;
    try{await realRefresh()}catch(error){caught=error}
    bubble=originalBubble;
    check(caught?.message==='fixture render defect','rendering defect was swallowed by refresh network catch');
    """)


def test_assessment_feedback_and_retry_have_no_source_links(browser_page):
    browser_page(r"""
    const question={assessment_question_id:'q1',question_type:'open_ended',prompt_latex:'Factor x.',
      concept_ids:['factoring'],difficulty_level:3,choices:[]};
    const evaluation={correctness_score:0.5,feedback_latex:'Try factoring.',grounding_refs:[source]};
    renderAssessmentQuestion(question,1,5);
    renderAssessmentRetry({question,question_number:1,question_limit:5,attempt_number:1,max_attempts:3,
      retry_prompt:'Try again.',evaluation});
    check($('#assessmentResponseResult').textContent.includes('Try again.'),'retry guidance disappeared');
    noSources();
    renderAssessmentRetryLimit({question,question_number:2,question_limit:5,evaluation,
      final_feedback:'Review factoring.',course_progress:null});
    noSources();
    renderAssessmentEvaluation(evaluation);
    check($('#assessmentFeedback').textContent.includes('Try factoring.'),'assessment feedback disappeared');
    renderStudentCourseProgress({
      quiz_report:{scored_question_count:1,question_limit:5},
      concepts:[{concept_name:'Factoring',additional_evidence:{citation:source}}],
      coverage_pending_count:0
    });
    check($('#assessmentStudentProgress').textContent.includes('Factoring'),'grounded concept progress disappeared');
    noSources();
    """)


def test_plot_tools_and_class_share_controls(browser_page):
    browser_page(r"""
    check(!document.querySelector('.figure-practice'),'unrelated practice widget on page');
    const figure={x_label:'Time (min)',y_label:'Volume (L)',kind:'line',points:[[0,2],[1,6],[2,10]]};
    window.fetch=async(path,options={})=>{
      if(path.endsWith('/turns')){check(JSON.parse(options.body).text==='Plot the volume table from lecture','plot action ignored draft');return reply({message:'Compare two points in the notes.',figure});}
      if(path.endsWith('/activity'))return reply({turns:[],events:[]});
      if(path.endsWith('/class-activities'))return reply({id:'class-demo'});
      if(path.endsWith('/results'))return reply({joined:2,topics:[{name:'Derivatives',students:2,mean_score:0.5}]});
      throw Error('Unexpected request '+path);
    };
    $('#chatInput').value='the volume table from lecture';
    $('#plotDraft').click();
    await until(()=>$('#chatMessages .assistant .chat-figure svg'));
    check($('#chatMessages .assistant .chat-figure svg'),'missing inline figure in tutor reply');
    const q={assessment_question_id:'q1',concept_ids:[],choices:[],difficulty_level:2,question_type:'open_ended',prompt_latex:'Interpret the graph.',figure};
    renderAssessmentQuestion(q);
    check($('#assessmentFigure svg')?.getAttribute('aria-label').includes('Volume'),'scored item missing figure');
    renderAssessmentQuestion({...q,figure:null});
    check(!$('#assessmentFigure svg'),'previous figure leaked into the next question');
    state.courses=[{course_id:'demo',course_name:'Calculus'}];
    $('#professorMode').click();
    $('#classNav').click();
    $('#openClass').click();
    await until(()=>$('#classResults').textContent.includes('50%'));
    check($('#classJoin img').src.endsWith('/class-demo/qr'),'missing join QR');
    """)


def test_source_rendering_removed_but_course_ingestion_retained():
    page = PAGE.read_text()
    assert "addSources" not in page
    # Verified extra coverage links belong in the progress report, outside chat.
    chat = page[page.index('id="chatPanel"'):page.index('id="assessmentStartPanel"')]
    assert "highlight_url" not in chat
    assert "Relevant passages from your course material" not in page
    for surface in ('id="syllabusForm"', 'id="notesForm"', "Course sources", "FormData"):
        assert surface in page


def test_publication_and_context_review_open_tutoring(browser_page):
    browser_page(r"""
    const course={course_id:'published',course_name:'Mechanics',documents:[],course_context_status:'validated'};
    const cc={Course:{},Concept:[],Module:[],LearningObjective:[]};
    window.fetch=async(path,options={})=>{
      if(path.startsWith('/api/course-setup/publish'))return reply(course);
      if(path.startsWith('/api/courses?'))return reply([course]);
      if(path==='/api/status')return reply({ready_for_query:true,provider:{}});
      if(path.endsWith('/course-context'))return reply({status:options.method==='PATCH'?'reviewed':course.course_context_status,course_context:cc,review:{items:[]}});
      throw Error('Unexpected request '+path);
    };
    await prepareCourse();
    check($('#chat').classList.contains('active') && $('#courseSelect').value==='published','publish did not open the correct chat');
    check(!state.sessionId && !$('#startPanel').classList.contains('hidden'),'previous chat still active');
    switchTab('courses');
    course.course_context_status='review_required';
    await prepareCourse();
    check($('#courses').classList.contains('active') && document.getElementById('svr-save-published'),'review gate was bypassed');
    await saveStepReview('published');
    check($('#chat').classList.contains('active') && $('#courseSelect').value==='published','review did not open chat');
    """)
