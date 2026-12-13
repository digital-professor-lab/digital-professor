# Digital Professor

**Company:** Entagile

**Team:** Jonathan Ma, Sean Song, Ovunc Eker, Yining Li

Digital Professor is a course-aware tutoring system that captures student work,
grounds assistance in instructor-provided course material, tracks evidence of
student understanding, and returns an appropriate tutoring action. The
architecture is intended to remain course-agnostic; Calculus is the current
reference course for implementation and validation.

## In plain words

Digital Professor is a study tutor that has read the course. An instructor
uploads the syllabus and the textbook or lecture notes; the system reads them
and keeps track of every page. A student then brings a problem, for example
"differentiate sin(x²)", and works on it with the tutor in a chat.

How a session goes:

1. **The tutor gets the student started.** It asks how the student would begin
   and gives no hint yet.
2. **When the student is stuck, help comes in small steps.** The first time it
   points at what to look at. The second time it names the method and attaches
   the passage from the course textbook that states it, with the page number,
   so the student learns the way the course teaches it.
3. **The student does the solving.** The tutor never gives the final answer or
   does a step of the problem for the student, even when asked directly.
4. **Answers are checked by computation.** For derivatives, integrals and
   limits a math library verifies the student's answer. Every tutor reply is
   checked before it is sent: no answer given away, no method named too early,
   and new math in the reply is re-checked by a second model call.

Students can type, use math notation, photograph handwritten work, or speak
through the optional Tavus digital-human channel.
Everything the tutor does is recorded step by step for review (the **Run log**).

What makes it different from asking a general chatbot: it follows the course's
own material and methods, cites the exact textbook page, and is built to make
the student think rather than hand over solutions.

Current limits: this is a development demo. It runs on one computer, keeps data
only for testing, has no student accounts, and has been tested on Calculus I.
The Tavus channel requires an active deployment and remains optional; without
one, the text and browser-microphone paths continue to work.

To try it, follow the five steps in
[`docs/notes/CONFIGURATION.md`](docs/notes/CONFIGURATION.md#1-quick-start).

## V1 implementation

Product code lives in [`src/digital_professor`](src/digital_professor). Work
under `research/` remains reference material or a component prototype until it
is deliberately promoted into the product package.

The implementation follows the contracts and boundaries in:

- [`specs/architecture.md`](specs/architecture.md)
- [`specs/interfaces.md`](specs/interfaces.md)
- [`specs/student-interaction.md`](specs/student-interaction.md)
- [`specs/course-context.md`](specs/course-context.md)
- [`specs/rag-retrieval.md`](specs/rag-retrieval.md)
- [`specs/tutoring-engine.md`](specs/tutoring-engine.md)

The current integrated demo is:

```text
Uploaded syllabus and notes -> normalized pages/chunks -> course retrieval
                                                         |
StudentSubmission -> StudentEvidence -> stateful Tutoring Engine -> mock Delivery
        ^                                  |                       |
        \------ linked follow-up turn -----+------ DeliveryResult -+
```

The root package is divided by specification ownership:

| Package | Current responsibility |
|---|---|
| `interaction` | Preserve typed or handwritten input, handle recognition and confirmation, construct factual `StudentEvidence`, coordinate handoffs, and record trace events. |
| `course_context` | Parse syllabus, lecture notes, and textbooks; preserve page/line mappings; publish a course workspace; and build a partial runtime Question Schema. |
| `retrieval` | Index the ingested course blocks at publication and answer one `RetrievalRequest` per turn through Retrieval V1 (`retrieval_tool`), returning passages with document, version, page, line, and source-view links. Falls back to a keyword index when Retrieval V1 is not installed. |
| `tutoring` / `runtime` | Maintain a session, link follow-up evidence, optionally call an OpenAI-compatible model, produce `TutoringAction`, and apply state only after confirmed delivery. |
| `assessment` | Generate a source-grounded course question bank at publication; run one-question-at-a-time adaptive assessments with up to three guided attempts per question; retain pseudonymous student evidence in SQLite; skip provisionally mastered concepts; and report individual progress plus cohort knowledge gaps. |

Delivery remains mocked. Course workspaces, indexes, and sessions are
in-memory and reset when the server restarts (with `DP_KEEP_COURSES=1`,
published courses are saved and restored). Assessment question banks and
pseudonymous student/cohort observations are stored locally in
`.cache/assessment.sqlite3` by default. Assessment bank generation requires the
configured DP provider; failures remain visible and do not fall back to the
legacy template question generator.

## Repository setup

### Requirements

- Git
- Python 3.11 or newer for the installation below, including the retrieval package
- A shell that can activate a Python virtual environment

Node.js is only required for the earlier browser prototype under `research/`;
it is not required for the root V1 test suite.

### Clone and create the environment

```bash
git clone https://github.com/digital-professor-lab/digital-professor.git
cd digital-professor
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m pip install -e "research/knowledge-retrieval/retrieval-tool[test]"
```

Retrieval V1 over uploaded course material is optional. Without the two steps
below the demo still runs and uses its keyword index.

```bash
# Week 3 search code, pinned commit, into retrieval-tool/.week3 (ignored by git)
bash research/knowledge-retrieval/retrieval-tool/scripts/setup_week3.sh
# packages that code imports, plus the BGE and Qwen query encoders
python -m pip install -e "research/knowledge-retrieval/retrieval-tool[postgres,embeddings]"
```

On Windows PowerShell, activate the environment with:

```powershell
.venv\Scripts\Activate.ps1
```

### Verify the checkout

Follow the ordered [`V1 testing plan`](docs/notes/V1_TESTING_PLAN.md) when
validating a candidate for team review.

Run the environment and product tests from the repository root. Browser tests
use a local Chrome or Chromium installation and require a project-local
temporary directory. Reserve the following test directory for pytest.

```bash
mkdir -p .cache/chat-validation
TMPDIR="$PWD/.cache/chat-validation" PYTHONPATH=src:research/knowledge-retrieval/retrieval-tool \
  python -m pytest tests -q -rs --basetemp=.cache/chat-validation/pytest-chat
```

Run only the integrated tutoring-turn and shared-contract checks:

```bash
PYTHONPATH=src:research/knowledge-retrieval/retrieval-tool \
  python -m pytest tests/interaction/test_initial_integration.py \
                  tests/test_spec_contracts.py -v
```

### Run the integrated demo

Copy the provider template and add a key if model-generated tutoring responses
are needed. The template starts with OpenRouter and DeepSeek V4.1 Flash, so one
`OPENROUTER_API_KEY` covers the tutor and the Jev passage judge. The key stays
server-side. Every setting is explained in
[`docs/notes/CONFIGURATION.md`](docs/notes/CONFIGURATION.md).

```bash
cp .env.example .env
# Edit .env and set only the provider API key.
```

```bash
PYTHONPATH=src:research/knowledge-retrieval/retrieval-tool \
  uvicorn digital_professor.webapp.app:app --reload
```

Open <http://127.0.0.1:8000>. Upload one syllabus in the syllabus section, then
upload one or more notes/textbook files in the notes section. Select **Start DP
and build retrieval**. A file placed in the wrong step (for example the
textbook as the syllabus) is rejected at once with a message saying where it
belongs. Chat stays unavailable until parsing,
page/line normalization, chunking, and retrieval indexing finish. The app then
opens Course Context review if needed, then opens tutoring chat with the published course selected.

### Reproduce the report's sample tutoring exchange

For the local check, leave provider keys blank and start the server with
`DP_RETRIEVAL_MODE=keyword` before the launch command. Use the two files in
[`sampleCourse/`](sampleCourse/) from the repository root.

1. Upload `636_IntroDataScience.pdf` as the syllabus and `636_main.pdf` as the notes.
2. Select **Start DP and build retrieval**. If the cross-listed course title is
   misread, change it to **Introduction to Data Science** under **Published
   courses** and select **Save name**.
3. In **Tutoring chat**, ask “Why is the median more robust to outliers than the
   mean?” Select **Start tutoring** and send “I am stuck and need help.”
   followed by “I am still stuck.”
4. Check the page named in the hint against PDF page 11 of `636_main.pdf`
   (printed page 10, Section 1.5, Proposition 1.5.1).

The local check uses keyword search. The optional Retrieval V1 integration
currently fails a source-link validation test because it supplies a relative
path where the schema expects a full URL. The local check does not require
that package's search service. Generating a quiz requires a configured provider.

### Course and session behavior

Before publication, ingestion compares course identity signals from the
syllabus against each notes/textbook file. A conflicting explicit course number
or explicit course-title header pauses publication and displays the conflict.
The user may explicitly confirm that the materials belong together; the
published workspace is then labeled **override confirmed** and preserves the
conflict in its audit notes. Files without an identifiable course marker are
allowed but the workspace is labeled **partially verified** with a review note.
Matching identifiers produce **verified** status. This is a guardrail rather
than a semantic proof that every passage belongs to the course.

Use **Provider settings** to select the provider, model, compatible endpoint,
token pricing, and handwriting model. The app never accepts or returns the API
key. Follow-up turns reuse the same session and link to the prior action.
Hints can name a page. The API returns source locations, but chat and quiz
feedback do not render clickable citations. An extracted course name can be corrected from the
published-course card. Student and tutor messages render inline TeX written as
`$x^2$`, display TeX written as `$$x^2$$`, and code written between backticks.
The tutoring model is instructed to return mathematical expressions using
these delimiters. The tutoring surface expands with the browser window.
Handwritten PNG, JPEG, WebP, or PDF work can be selected from the `+` button or
dragged directly onto the conversation/composer. OCR output remains editable
as LaTeX and has a live rendered preview before confirmation as evidence.

### Use the demo from a phone or tablet

Start the backend on the computer's local-network interface:

```bash
PYTHONPATH=src:research/knowledge-retrieval/retrieval-tool \
  .venv/bin/uvicorn digital_professor.webapp.app:app \
  --host 0.0.0.0 --port 8000
```

On macOS, find the computer's Wi-Fi address with:

```bash
ipconfig getifaddr en0
```

If that returns nothing, try `ipconfig getifaddr en1`. Connect the computer and
mobile device to the same trusted Wi-Fi network, then open
`http://<computer-ip>:8000` in Safari or Chrome. For example, if the command
prints `192.168.1.42`, open `http://192.168.1.42:8000`. Do not expose this
development server directly to the public internet.

Before testing on mobile, confirm that `http://127.0.0.1:8000` works on the
computer. Then, from the mobile device:

1. Upload the syllabus and notes and prepare the course.
2. Start a tutoring session.
3. Select `+`, then **Take a photo** to photograph handwritten work or
   **Choose image or PDF** to select an existing file.
4. Wait for recognition, edit the extracted LaTeX, and inspect the live preview.
5. Select **Confirm and continue** to create Student Evidence and continue the
   tutoring turn.

Drag-and-drop depends on browser and operating-system support and is mainly
intended for desktop and tablet use. On an iPhone, use the camera or file
picker. The layout uses the mobile viewport, horizontal navigation, touch-sized
controls, safe-area spacing, and 16-pixel form fields to avoid iOS input zoom.

Camera availability depends on the device, browser, and its camera permission.
The original image is preserved before recognition, and the student must review
the transcription before it becomes evidence.

If the phone or tablet cannot connect:

- Keep the backend terminal running and verify the IP address has not changed.
- Confirm both devices are on the same non-guest Wi-Fi network.
- Temporarily disconnect VPNs that may prevent local-network access.
- Allow incoming Python/Uvicorn connections if macOS shows a firewall prompt.
- Open `http://<computer-ip>:8000/api/status` on the mobile device to distinguish
  a network problem from a page-rendering problem.

### Provider and model selection

The provider screen supports OpenRouter, DeepSeek, Anthropic Claude, OpenAI,
local Ollama, and a custom OpenAI-compatible endpoint. Each profile supplies its default base URL
and `.env` key-variable name. The UI never accepts or returns the key itself.

1. Put the applicable key in `.env` (`OPENROUTER_API_KEY`, `DEEPSEEK_API_KEY`,
   `ANTHROPIC_API_KEY`, or `OPENAI_API_KEY`). Ollama does not require one.
2. Select a provider and enter an exact model/version identifier.
3. Select **Test provider and load models**. The backend calls the provider's
   model-list endpoint and populates the model/version suggestions.
4. Select or enter the desired model/version and apply the settings.

The model-list endpoint reports identifiers available to the account, but it
does not guarantee that every listed model supports chat or vision. Handwriting
requires a model and compatible endpoint supporting image input and structured
Responses output. OpenAI documents the model-list behavior in its
[Models API reference](https://developers.openai.com/api/reference/resources/models/methods/list).

Visible progress bars report the current client-side stage for syllabus and
notes upload, course preparation, tutoring turns, provider checks, and
handwriting recognition. Their intermediate percentages are stage indicators.
Question-bank preparation separately reports how many knowledge points the
backend has checked.

### Run an assessment

After publishing a course with Course Context and lecture notes/textbook
material, open **Assessments**. The app generates and validates three questions
per supported knowledge point when the course is published; lecture notes take
priority and textbooks supplement them. If Course Context needs review, choose
**Save and open tutoring chat**. To take a quiz, open **Assessments**. It
shows progress for the approved version, including after a refresh, and enables
**Start course assessment** when its bank is ready. Do not re-upload or save
again to check progress. Each completed knowledge point is saved locally. If
the provider returns malformed questions, the app requests one correction for
that point; after a repeated failure it stops issuing new requests. Choose
**Resume question bank** (or **Generate or retry question bank** if nothing was
saved) to process only unfinished points for the same course version. Partial
results are never used to assess a student.
Switching courses or approving a new context opens a clean setup screen, without
deleting recorded scores. Refreshing an active course-wide assessment resumes
it only for the same student, course and question-bank version.

1. Select the course and keep the browser-generated anonymous student ID (or
   copy it to continue progress on another device). Do not use a name or email.
2. Choose a starting difficulty and start the course-wide assessment. Questions
   come from the same frozen bank for all students. An ID-specific ordering
   prioritizes distinct, not-yet-tested topics, choosing the nearest available
   difficulty within the selected topic. Eligible topics are revisited only
   when breadth is exhausted.
3. Submit one response. Typed responses pass through the same immutable
   `StudentSubmission` and `StudentEvidence` pipeline used by tutoring.
4. Review the score and rubric feedback. When prompted, rate the
   question **too easy**, **just right**, or **too hard**. The next question is
   selected from the frozen bank, with difficulty changing by at most one level.
5. After at least two observations for a knowledge point, an average score of
   `0.80` or higher and no score below `0.65` mark it as provisionally mastered;
   its remaining questions are skipped. The assessment asks at most three
   questions per point. After **20 distinct scored questions per student and
   course version**, the quiz is submitted automatically, with no last rating.
   Returning with the same ID shows the final score out of 100, strengths,
   mixed evidence, and concepts needing reinforcement. Unassessed concepts
   are not graded. Early exits can continue where eligible questions remain.
6. Use **Next student** for a fresh anonymous ID, or enter a returning
   student's ID in setup. The class average gives each **completed** quiz
   equal weight. Below 20 scores, progress is saved but does not affect that
   average. Completed-quiz concept counts and live classwide knowledge gaps
   are shown separately; neither report lists classmates' IDs.

With `DP_ASSESSMENT_SEMANTIC_GRADING=1`, course-wide open answers are checked
for meaning in **one local rubric-grading call per attempt**. Valid paraphrases,
short answers and equivalent notation can receive full credit. Each frozen
criterion counts equally (full, half, or no credit), supported by the learner's
own words. If the result cannot be substantiated, no attempt or grade is
recorded. Multiple-choice and true/false grading remain deterministic.
With the model installed, its opt-in regression can be run with
`DP_TEST_LOCAL_RUBRIC=1 PYTHONPATH=src python -m pytest tests/assessment -k real_local_grader`.

Independently, with `DP_ASSESSMENT_SEMANTIC_COVERAGE=1`, a localhost-only Ollama checker
can also recognize a topic explained in the student's own words, including
after an explicit choice (e.g. `B, because ...`). Primary feedback, advancement
and quiz submission do not wait for background coverage verification.
**Checking final attempt…** refers to grading this answer; a separate notice
shows any pending ungraded coverage checks and refreshes the report when done.
If the result cannot be confirmed, **Check saved question** reads the session
without resubmitting. A verified additional
topic is skipped for this student and bank only. It adds coverage, **not** a
question, grade, or mastery observation. Mentions, echoes, uncertain matches
and service failures do not remove questions. The report distinguishes directly
tested topics, additional verified coverage, and tentative single-question signals.

Course Context defines assessment scope but administrative syllabus details are
not used as question evidence. Provider-generated questions and answer keys are
validated and frozen against retrieved sources. Both the semantic and lexical
demo evaluators produce provisional evidence, not formal certification. Changes
to the evaluator do not retroactively regrade saved answers or rebuild banks.

The browser stores the active session ID in local storage and reloads the
server-side transcript after a page refresh. This survives browser refreshes,
but not a backend restart because the current session repository is in memory.

Operational handoff events and generated Question Schema records are written
only to backend files under `logs/YYYY-MM-DD/<session-id>/`, with timestamped
filenames; they are not displayed or served by the student UI. Turning
diagnostics on additionally records source details, model/timing/token metadata,
configured cost estimates, and explicit issues. Handwritten images or
PDFs can be transcribed by a compatible configured vision model, but the student
must confirm or correct the transcription before it enters the tutoring flow.
The **Activity log** sidebar item reads a bounded session summary from these
backend files: preserved/recognized input, the selected action and policy phase,
and output. Backend records retain source locations and typed input even with
diagnostics off and distinguish OCR output from confirmed text.
Office Hours remains a placeholder; Assessments is available for published
courses with a ready question bank.
See [`docs/notes/INTEGRATED_DEMO.md`](docs/notes/INTEGRATED_DEMO.md) for details.

The handwriting unit tests use a deterministic recognizer and do not require a
paid provider. Live handwriting recognition is optional and requires a
compatible provider/model and, when applicable, its server-side key; never
commit a key or an `.env` file.

### Run a classroom quiz

Install the updated dependencies with `.venv/bin/python -m pip install -r requirements.txt`.
On a trusted classroom network, start the app from the repository root:

```sh
PYTHONPATH=src .venv/bin/python -m uvicorn digital_professor.webapp.app:app --host 0.0.0.0 --port 8000
```

1. On the professor's computer, open the app using its Wi-Fi address, e.g. `http://192.168.1.20:8000`. The phone and computer must be able to reach each other.
2. Publish the course, approve Course Context, and generate the assessment bank.
3. In **Provider settings**, enable **Professor mode**. Open **Class activity**, select the course, and create a quiz activity.
4. Students scan the QR code and press **Start course assessment**. Each browser gets a separate anonymous identity for that activity. Reopening the link in the same browser resumes saved progress. Students receive adaptive questions from the same course bank.
5. Leave **Class activity** open to see attendance and topics ordered by lowest observed mean score. Each student contributes one average per topic. Topics appear after a scored response. The professor setting controls the view only; anyone with network access can use the demo APIs.

**Plot in chat.** After course setup, enter a function (for example, `y=2x^2-1 from -2 to 2`) or coordinate pairs in the tutoring composer and select **Plot in chat** or **Plot**. You can also send a request such as “Plot the displacement table from lecture.” The app computes the points locally, draws a labeled graph in the reply, and keeps it in the conversation for follow-up questions. Functions use the interval you enter or default to −5 through 5. For a request based on notes, the tutor needs an explicit function, coordinate list, or two-column numeric table in the matched passage. To discuss a chart image, attach it and confirm the recognized observations. New scored questions can use plots the app builds from cited lecture notes. Saved quiz items retain the figure they were graded against.

**Retrieval.** Publishing builds a course-local graph of concepts, prerequisites, terms, and source passages for keyword retrieval. Searches rank matching passages, favoring the active concept and then its direct prerequisites. Citations retain the original page and lines. The optional Retrieval V1 backend also indexes records by course and scope for reuse across searches.

**Avatar.** Tutoring and assessment both default to `TAVUS_DEPLOYMENT_ID`. To enable additional faces, set `DP_TAVUS_AVATARS` using the example in `.env.example` and configure each deployment's PAL with the live gateway URL and credentials. If a reply is delayed, check the avatar status, the gateway terminal for `POST /chat/completions`, and the main server for `POST /api/tavus/internal-turn`.

## Contributing

Read these documents before changing product code:

1. The applicable module specification under [`specs/`](specs/).
2. [`resources/AI_CODING_AGENT_GUIDELINES.md`](resources/AI_CODING_AGENT_GUIDELINES.md).
3. [`resources/PULL_REQUEST_WORKFLOW.md`](resources/PULL_REQUEST_WORKFLOW.md).
4. [`.github/pull_request_template.md`](.github/pull_request_template.md).

### Branching rules

- Do not commit directly to `main`.
- Start from the latest reviewed `main`.
- Use one Jira ticket and one focused purpose per branch.
- Name branches `<initials>/<Jira-ID>_<short-description>`, for example
  `jm/JDP-55_init-implementation`.
- Start commit messages and PR titles with the Jira ID, for example
  `JDP-55: Implement initial integrated tutoring turn`.

```bash
git switch main
git pull --ff-only origin main
git switch -c jm/JDP-55_init-implementation
```

### Pull requests and review

- Use the repository PR template and describe resulting behavior, affected
  interfaces, tests, limitations, and material AI assistance.
- Run relevant automated and manual checks and include their exact results.
- Review the complete diff and run `git diff --check` before requesting review.
- Obtain at least one teammate approval before merging.
- Request review from affected module owners when changing shared schemas,
  architecture, or cross-module interfaces.
- Do not commit credentials, `.env` files, virtual environments, generated
  builds, raw student data, or machine-specific paths.

### AI-assisted coding

AI-generated work is draft work. The contributor remains responsible for its
correctness, security, scope, and maintainability. Contributors must:

- begin with the applicable specification and preserve module ownership;
- keep requests and commits narrow enough for human review;
- understand and review every generated change;
- verify external APIs and dependencies rather than accepting invented ones;
- use synthetic or de-identified data and never expose secrets or student data;
- test meaningful behavior, including validation and structured failures;
- disclose material AI assistance in the PR; and
- never let an agent approve or merge its own work.

Stop and involve the appropriate teammate when specifications conflict, a
shared interface must change, privacy or retention is unclear, or the proposed
implementation moves responsibilities between modules.

## Project status

### Completed

- Established shared architecture, interface, Course Context, Retrieval,
  Student Interaction, and Tutoring Engine specifications.
- Added the Python environment smoke test and contributor workflow.
- Implemented typed `StudentSubmission` and factual `StudentEvidence` records
  with immutable original-input preservation.
- Implemented handwriting upload, recognition provenance, ambiguity review,
  student correction, and confirmation before semantic use.
- Implemented attempt, revision, prior-action, and evidence links.
- Added a read-only Question Schema store backed by the Calculus examples.
- Connected the initial Tutoring Engine to Retrieval V1's local fixture path.
- Added minimal Learner State creation, grounded probe/explain actions, mock
  Delivery, delivery-result recording, and trace events.
- Added executable tests for required shared-record fields and module
  boundaries.
- Added Jira-linked branching, peer-reviewed PRs, and AI-assisted coding rules.
- Added syllabus/notes ingestion, source-linked retrieval, stateful follow-up
  turns, provider validation, configurable diagnostics, and the integrated UI.
- Added the first policy-driven Tutoring Engine machinery: phase, help level,
  action selection, pending Learner State, and delivery-committed state updates.
- Connected Retrieval V1 to uploaded courses: ingested blocks are embedded with
  the Week 3 encoders (BGE, Qwen) and searched with the Week 3 hybrid search;
  passages keep their page, line and highlight links.
- Rebuilt the Tutoring Engine as policy 3.0: one hard rule (the student does the
  solving), no hint in the opening reply, the method and the textbook passage
  from the second time the student is stuck, computed answer checks, and reply
  checks. See `docs/notes/INTEGRATED_DEMO.md` for how it differs from the spec.
- Published courses are cached on disk and restored when the demo restarts.
- Added the Jev passage judge: before the tutor cites a textbook passage, Jev
  checks which candidate states the rule (textbook text only is sent).
- Added upload checks that reject a file placed in the wrong course-setup step.
- Hid the Question Schema card (which contains the correct approach) from the
  student page; it remains in the developer Run log.
- Made syllabus-scoped textbook ingestion optional (`DP_TEXTBOOK_SCOPE=on`);
  the whole textbook is ingested by default.
- Added the configuration guide `docs/notes/CONFIGURATION.md`.
- Added provider-generated, source-versioned assessment banks with lecture-note
  priority, adaptive course-wide assessment, pseudonymous SQLite progress,
  provisional mastery skips, cohort knowledge-gap summaries, and an
  Assessment-to-Engine evidence handoff.

### Next

The following specification work is not yet implemented in the root product:

- Replace heuristic Course Context extraction and the partial runtime Question
  Schema with the full validation and instructor-review workflow.
- Implement `QuestionStart`, question reopening, idempotency, and the complete
  question/session state lifecycle.
- Replace the deterministic Tutoring Engine slice with the specified decision
  workflow, action cards, help ladders, math checks, reply checks, safe
  fallbacks, and full failure behavior.
- Replace lexical in-memory search with the specified Retrieval tool loop,
  embedding index, evidence check, and citation validator.
- Extend provisional response scoring with formal mathematical verification
  while preserving frozen rubrics and the lecture-note-first source boundary.
- Implement Delivery as a product module, including structured presentation
  failures, retries, accessibility adaptations, and the avatar handoff.
- Add durable course/session/trace storage, retention rules, authentication,
  and authorization. Active sessions remain in memory; question banks and
  pseudonymous assessment observations are persisted locally.
- Complete recorded-voice input. Real-time voice/video interaction remains
  deferred.
- Expand schema validation and compatibility checks for every shared record.
- Add end-to-end Calculus scenarios for correct, partial, incorrect,
  insufficient-evidence, prerequisite-gap, retry, and reassessment states.

### Future considerations

- Model selection, routing, token use, provider cost, latency, and fallback
  behavior.
- Hosting, public deployment, authentication, authorization, and scaling.
- Student privacy, consent, retention, deletion, redaction, and institutional
  review requirements.
- Course-material copyright, instructor controls, provenance, and source
  publication workflows.
- Accessibility across text, handwriting, speech, avatar, and mobile clients.
- Evaluation of recognition quality, grounding, tutoring reliability, answer
  leakage, consistency, learning outcomes, and human-review burden.
- Monitoring, audit trails, incident response, rate limits, and operational
  support.
- Versioning and migration of interfaces, prompts, policies, indexes, and
  Learner State.

See [`docs/CHANGELOG.md`](docs/CHANGELOG.md) for project history.
See [`docs/reports/INTEGRATED_DEMO_TEST_RESULTS.md`](docs/reports/INTEGRATED_DEMO_TEST_RESULTS.md)
for the latest integrated-demo validation and remaining manual provider checks.
