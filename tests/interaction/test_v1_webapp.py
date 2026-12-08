"""HTTP checks for the V1 browser integration shell."""

import os
from pathlib import Path
import re
import shutil
import subprocess

from fastapi.testclient import TestClient
import pytest

from digital_professor.webapp.app import app


client = TestClient(app)


def test_status_distinguishes_working_and_future_capabilities() -> None:
    response = client.get("/api/status")

    assert response.status_code == 200
    capabilities = response.json()["capabilities"]
    assert capabilities["typed_multi_turn"] == "available"
    assert capabilities["course_ingestion"] == "available"
    assert capabilities["handwriting"] == "available_with_compatible_vision_provider"
    assert capabilities["assessments"] == "available"
    assert capabilities["office_hours"] == "future"


def test_tavus_config_is_disabled_without_deployment_id(monkeypatch) -> None:
    monkeypatch.delenv("TAVUS_DEPLOYMENT_ID", raising=False)

    response = client.get("/api/tavus/config")

    assert response.status_code == 200
    assert response.json() == {"enabled": False, "deployment_id": None}


def test_tavus_config_exposes_only_the_public_deployment_id(monkeypatch) -> None:
    monkeypatch.setenv("TAVUS_DEPLOYMENT_ID", "deployment-test")
    monkeypatch.setenv("TAVUS_API_KEY", "not-for-the-browser")

    response = client.get("/api/tavus/config")

    assert response.status_code == 200
    assert response.json() == {
        "enabled": True,
        "deployment_id": "deployment-test",
    }


def test_tavus_client_script_is_served() -> None:
    response = client.get("/static/tavus.js")

    assert response.status_code == 200
    assert "/api/tavus/context" in response.text
    assert "conversational-context" in response.text


def test_browser_shell_exposes_course_chat_and_provider_surfaces() -> None:
    response = client.get("/")

    assert response.status_code == 200
    assert "Course sources" in response.text
    assert "Tutoring chat" in response.text
    assert "Provider settings" in response.text
    assert "Start an adaptive course assessment" in response.text
    assert "Anonymous student ID" in response.text
    assert "Classwide knowledge gaps" in response.text
    assert "Save and open tutoring chat" in response.text
    assert "openAssessmentForCourse" in response.text
    assert 'id="assessmentNav"' in response.text
    assert 'id="assessmentChapterFrom"' in response.text
    assert 'id="assessmentChapterTo"' in response.text
    assert "setupAssessmentChapterRange" in response.text
    assert "transitionTutoringToAssessment" in response.text
    assert 'id="assessmentResponseForm"' in response.text
    assert 'id="assessmentResponseResult"' in response.text
    assert "renderAssessmentRetry(out)" in response.text
    assert "How did this question feel?" in response.text
    assert 'id="syllabusForm"' in response.text
    assert 'id="notesForm"' in response.text
    assert "katex" in response.text.lower()
    assert "typingBubble" in response.text
    assert "renderRichText" in response.text
    assert "Activity log" in response.text
    assert "Attach handwritten work" in response.text
    assert "loadActivity" in response.text
    assert "$$display equation$$" in response.text
    assert "Course match:" in response.text
    assert 'capture="environment"' in response.text
    assert "Take a photo" in response.text
    assert "drop a handwritten image or PDF here" in response.text
    assert "supportedHandwriting" in response.text
    assert "drop-active" in response.text
    assert 'id="handwritingProgress"' in response.text
    assert 'id="recognizedPreview"' in response.text
    assert "updateRecognizedPreview" in response.text
    assert 'id="courseProgress"' in response.text
    assert 'id="providerProgress"' in response.text
    assert "Model / version" in response.text
    assert 'id="consistencyOverride"' in response.text
    assert 'id="confirmMismatchButton"' in response.text
    assert "course_mismatch_confirmation_required" in response.text
    assert "Question Schema" not in response.text
    assert "Handoff log" not in response.text


def test_tavus_embed_script_uses_latest_and_has_assessment_panel() -> None:
    response = client.get("/static/tavus.js")

    assert response.status_code == 200
    assert "@tavus/embed@latest" in response.text
    assert "Tavus assessment" in response.text


def test_empty_message_is_rejected_before_the_pipeline() -> None:
    response = client.post("/api/sessions/missing/turns", json={"text": ""})

    assert response.status_code == 422


def test_slow_final_attempt_advances_once_and_lost_reply_can_be_checked(tmp_path: Path) -> None:
    browsers = (shutil.which("chromium"), shutil.which("google-chrome"),
                "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    chrome = next((p for p in browsers if p and Path(p).is_file()), None)
    if not chrome or (hasattr(os, "geteuid") and os.geteuid() == 0):
        pytest.skip("Requires a local Chromium browser running as a non-root user")
    # Exercise the actual page; hold each network response independently, without a model or live quiz.
    bootstrap = """<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'">
    <script>window.fetch=async p=>Response.json(p.endsWith('/catalog')?{providers:[]}:p.endsWith('/status')?{provider:{}}:[])</script>"""
    scenario = r"""
    <output id="outcome">not finished</output><script>
    (async()=>{
      const check=(v,m)=>{if(!v)throw Error(m)};
      const until=condition=>new Promise(resolve=>{
        if(condition()){resolve();return}
        const observer=new MutationObserver(()=>{if(condition()){observer.disconnect();resolve()}});
        observer.observe($('#assessment'),{subtree:true,attributes:true,childList:true});
      });
      ++assessmentView;state.assessmentId='fixture';state.assessmentCourseId='demo';
      const q=n=>({assessment_question_id:'question-'+n,question_type:'open_ended',prompt_latex:'Question '+n,
                    choices:[],concept_ids:['concept'],difficulty_level:3});
      const snapshot=n=>({status:'active',question:q(n),question_number:n,question_limit:20});
      const progress=pending=>({course_id:'demo',source_version:'frozen',student_id:'anon-ui',concepts:[],coverage_pending_count:pending,
        quiz_report:{scored_question_count:8,question_limit:20,direct_concept_count:8,covered_concept_count:pending?8:9,additional_concepts:pending?[]:['Median']}});
      let finishAnswer,finishActivity,staleSnapshot,posts=0,savedQuestion=9;
      window.fetch=(path,opts={})=>{
        if(path.endsWith('/responses')){
          posts++;if(posts===3)return Promise.resolve(Response.json({detail:{code:'open_grade_unavailable',message:'No grade or attempt was recorded.'}},{status:503}));
          return posts===1?new Promise(r=>finishAnswer=r):Promise.reject(Error('connection lost'))
        }
        if(path.endsWith('/activity')&&posts===2)return Promise.resolve(Response.json({events:[
          {event:'assessment_response_received',details:{question_id:'question-9',attempt_number:1}}
        ]}));
        if(path.endsWith('/activity'))return new Promise(r=>finishActivity=r);
        if(path.endsWith('/fixture'))return posts?Promise.resolve(Response.json(snapshot(savedQuestion))):new Promise(r=>staleSnapshot=r);
        if(path.endsWith('/assessment-report'))return Promise.resolve(Response.json(progress(0)));
        return Promise.resolve(Response.json({concepts:[]}));
      };
      renderSavedAssessment({...snapshot(8),retry_required:true,attempt_number:2,max_attempts:3,retry_prompt:'Old guidance'});
      const form=$('#assessmentResponseForm'),input=$('#assessmentResponse'),submit=$('#submitAssessmentResponse');
      check(submit.textContent==='Submit final attempt','last attempt not identified');
      const oldRefresh=window.digitalProfessorTavus.refreshAssessment();
      input.value='Final answer';form.requestSubmit();form.requestSubmit();
      check(posts===1&&submit.disabled&&$('#endAssessmentButton').disabled&&input.readOnly,'duplicate submission or unlocked input');
      check(form.getAttribute('aria-busy')==='true'&&!$('#assessmentAnswerPending').classList.contains('hidden'),'no pending indicator');
      check(submit.textContent.includes('Checking final')&&!$('#assessmentResponseResult').textContent.includes('Old guidance'),'stale retry prompt');
      window.digitalProfessorTavus.showVoiceTranscript('assessment','late transcript');
      check(input.value==='Final answer','voice overwrote pending answer');
      finishAnswer(Response.json({...snapshot(9),retry_limit_reached:true,final_feedback:'Three attempts used.',
                                  evaluation:{correctness_score:0.15,grounding_refs:[]},course_progress:progress(1)}));
      await until(()=>form.dataset.questionId==='question-9');
      check(!submit.disabled&&!input.readOnly&&finishActivity,'next question waiting on activity');
      check($('#assessmentResponseResult').textContent.includes('Now on question 9 of 20'),'automatic advance not announced');
      check($('#assessmentStudentProgress').textContent.includes('in the background'),'no coverage pending notice');
      input.value='Draft for the next question';
      await until(()=>$('#assessmentStudentProgress').textContent.includes('Median'));
      check(input.value==='Draft for the next question'&&form.dataset.questionId==='question-9','background evidence replaced a draft or question');
      staleSnapshot(Response.json({...snapshot(8),retry_required:true,attempt_number:2,max_attempts:3,retry_prompt:'Old guidance'}));
      await oldRefresh;
      check(form.dataset.questionId==='question-9','stale voice refresh rolled back the question');
      finishActivity(Response.json({events:[]}));
      input.value='Another answer';form.requestSubmit();
      const lookup=$('#checkAssessmentAnswer');
      await until(()=>!lookup.classList.contains('hidden'));
      check(submit.disabled,'unknown outcome allowed blind retry');
      lookup.click();
      await until(()=>$('#assessmentResponseResult').textContent.includes('server received this attempt'));
      check(posts===2&&submit.disabled&&input.value==='Another answer','in-flight attempt was lost or resubmitted');
      savedQuestion=10;lookup.click();
      await until(()=>form.dataset.questionId==='question-10');
      check(posts===2&&!submit.disabled,'status check reposted the answer or did not recover');
      input.value='My explanation';form.requestSubmit();
      await until(()=>$('#assessmentResponseResult').textContent.includes('No grade or attempt was recorded'));
      check(posts===3&&!submit.disabled&&!input.readOnly&&input.value==='My explanation'&&lookup.classList.contains('hidden'),'grader outage consumed the draft or locked the attempt');
      $('#outcome').textContent='passed';
    })().catch(e=>document.getElementById('outcome').textContent=e.message);
    </script>"""
    page = tmp_path / "quiz.html"
    page.write_text(client.get("/").text.replace("<head>", "<head>"+bootstrap).replace("</body>", scenario+"</body>"))
    run = subprocess.run(
        [chrome, "--headless", "--no-first-run", "--disable-background-networking", "--disable-sync",
         "--disable-component-update", f"--user-data-dir={tmp_path / 'profile'}", "--virtual-time-budget=6500",
         "--dump-dom", page.as_uri()], capture_output=True, text=True, timeout=30, check=True,
    )
    outcome = re.search(r'<output id="outcome">([^<]*)</output>', run.stdout)
    assert outcome and outcome[1] == "passed", outcome[1] if outcome else "No browser result"
