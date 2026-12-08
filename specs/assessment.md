# Assessment Module — V1 Specification

**Status:** Draft V0.2 for team review
**Primary owner:** Jonathan  
**Related specifications:** [Architecture](architecture.md), [Shared Interfaces](interfaces.md), [Student Interaction](student-interaction.md), [Retrieval](rag-retrieval.md), [Tutoring Engine](tutoring-engine.md)

This document uses **MUST**, **SHOULD**, and **MAY** as normative requirements.
Assessment records defined here are module-owned proposals until promoted into
`interfaces.md`.

## 1. Purpose and scope

The Assessment module prepares a provider-generated question bank from Course
Context and course evidence, then runs a course-wide adaptive oral assessment
one question at a time. Lecture notes are primary evidence; textbook passages
may supplement them. The service freezes each validated question, answer key,
rubric, and citations before delivery, and uses a pseudonymous student ID to
track asked questions and provisional knowledge evidence across sessions.
After each result, the student rates the question **too easy**, **just right**,
or **too hard**. The next bank question uses that rating together with response
time, response quality, and relevant tutoring history.
In a course-wide assessment, a response below `0.80` receives passage-grounded
Socratic guidance and up to two retries (three attempts total). If the third
attempt is still below the threshold, Assessment records one final observation,
shows the supported answer, and advances without asking for a difficulty rating.
A correct or sufficiently complete response continues through the existing
difficulty-rating flow.

The module is built on the existing tutoring loop. It reuses:

- Interaction for typed/handwritten response capture and `StudentEvidence`;
- Retrieval for source selection and stable page/line citations;
- the Tutoring Engine's learner-state interpretation and pedagogical rules;
- Delivery for rendering questions, LaTeX, feedback, and controls; and
- the existing session activity trace for visible history and diagnostics.

### V1 scope

- One active assessment question per session.
- A course-scoped bank of up to three questions per supported knowledge point,
  generated automatically when a course is published or Course Context is
  approved. Approval returns without waiting for generation. Clients may poll
  progress for that source version; a second request for the same version
  reuses its pending build. A previous version's result must not enable Start
  or restore a student's question, score panel, or voice session in the new setup.
- Multiple-choice, true/false, and open-ended questions.
- Typed text and LaTeX responses; confirmed handwriting MAY use the existing
  Interaction pipeline.
- Adaptive difficulty using bounded, explainable signals.
- Up to three attempts per course-wide question, with answer-revealing feedback
  only after the final unsuccessful attempt.
- Non-binary response evaluation with dimension-level feedback.
- A scored question may ask the student to interpret an inline line or scatter
  plot. The app computes the figure from an equation, coordinate list, or
  numeric table in the retrieved notes. The question generator selects the
  computed figure by source key. Its relationship must be supported by an exact excerpt from a cited
  lecture-note passage. The student sees the axes and points with the prompt,
  and the grader uses the same figure throughout attempts.
- Lecture-note-first grounding; textbooks are supplemental, while syllabus
  administration details are excluded from question evidence.
- One quiz per pseudonymous student, course and frozen bank version. Its
  twentieth distinct scored question automatically submits it, across sessions.
- Cross-session provisional evidence for a pseudonymous student. A knowledge
  point is provisionally demonstrated after at least two observations, an
  average score of at least `0.80`, and no score below `0.65`; remaining
  questions for that point are skipped.
- A course-level cohort report with aggregate reinforcement counts and no
  student identifiers.
- Activity-log events for question delivery, response, evaluation, rating, and
  adaptation.

### Deferred work

- Executing or grading student code.
- Scored interpretation of arbitrary uploaded images and engineering diagrams.
- Formal mathematical verification. The local semantic rubric evaluator and
  the legacy lexical demo evaluator MUST both be described as provisional.
- Repeated attempts beyond the frozen three-question bank per knowledge point.
- Timed exams, grades, gradebook/LMS export, proctoring, and high-stakes use.
- Formal mastery certification or psychometrically calibrated item response
  theory.

## 2. Responsibilities and boundaries

### The Assessment module owns

- Starting, pausing, resuming, and ending an assessment session.
- Generating, validating, versioning, and freezing the course question bank.
- Selecting an unasked question for a concept that is not provisionally mastered,
  subject to the per-concept and per-session limits.
- Requesting lecture-note-first grounding for generation and evaluation, with
  textbook passages used only as supplemental evidence.
- Validating that every generated question and answer key is supported by its
  cited passages.
- Freezing the question, answer key, rubric, and source set before delivery.
- Ensuring only one question is active at a time.
- Requesting evaluation of confirmed `StudentEvidence` against the frozen
  answer key/rubric and source set.
- Producing a non-binary score and dimension-level findings.
- Requesting and storing the student's perceived-difficulty rating.
- Computing the next difficulty decision and recording its signal breakdown.
- Persisting per-student observations under pseudonymous IDs and skipping
  remaining questions after the provisional mastery threshold is met.
- Reporting aggregate course-level concepts that need reinforcement without
  exposing student IDs.
- Publishing assessment events to the shared activity trace.

### The Assessment module does not own

- Recognizing handwriting or changing student content (Interaction).
- Deciding which passages are relevant (Retrieval).
- Parsing or indexing course documents (Course Context/Ingestion).
- General tutoring diagnosis or action selection (Tutoring Engine).
- Rendering controls, equations, or avatar behavior (Delivery).
- Treating response time or self-rating alone as proof of understanding.
- Writing grades to an official academic record.

### Boundary with the Tutoring Engine

Assessment orchestrates a question cycle and owns the assessment-specific
rubric result. After evaluation and student rating, it MUST emit an
`AssessmentEngineHandoff` through `record_assessment_result`. The handoff
contains factual evidence and references only: linked tutoring session,
question/evidence/evaluation IDs, concepts, dimension results, timing quality,
student rating, difficulty decision, and grounding references.

The Engine remains the owner of durable `LearnerState`, diagnosis, and the
choice of a targeted hint, retry, explanation, or follow-up question. The
Assessment module MAY identify the lowest-scoring rubric dimension as a
`recommended_focus`, but MUST NOT translate that observation into a tutoring
action. An `AssessmentEvaluation` is evidence that the Engine may incorporate;
it is not itself a mastery label.

## 3. Dependencies

| Dependency | Required capability |
|---|---|
| Course Context | Course, concept, and learning-objective identifiers; approved source inventory. |
| Retrieval | Course-scoped lecture-note/textbook retrieval with stable passage, page, line, version, and highlight references. |
| Interaction | Immutable `StudentSubmission`, confirmed `StudentEvidence`, response timing, attempt links, and handwriting confirmation. |
| Tutoring Engine | Relevant learner/tutoring history and response checking without changing the submitted evidence. |
| Delivery | Render question types, LaTeX, source links, feedback, and difficulty-rating controls. |
| Session/state store | Persist frozen question banks and pseudonymous per-student observations; retain active-session state and adaptation decisions. |
| SQLite assessment store | Persist source-versioned banks, response scores, asked question IDs, and aggregate cohort inputs locally. |
| Activity trace | Append student-visible summaries and optional diagnostic details. |
| Model provider | Structured generation/evaluation output with configured model/version and usage metadata. |

## 4. Inputs

| Input | Producer | Required validation/use |
|---|---|---|
| `AssessmentStartRequest` | Interaction/UI | Course, session, optional concept/objective, question-count goal, allowed formats. |
| Course/concept view | Course Context | IDs and versions MUST resolve to the active course. |
| `GroundingBundle` | Retrieval | Every passage MUST be from the active course and `lecture_notes` or `textbook`; lecture notes have priority. |
| Relevant `LearnerState` summary | Tutoring Engine | Use only evidence tied to the selected concept/objective; preserve confidence/limitations. |
| Tutoring history summary | Tutoring Engine/session trace | Use prior help level, attempts, concepts, and delivered actions; do not ingest private chain-of-thought. |
| `StudentEvidence` | Interaction | MUST be confirmed/valid and linked to the active assessment question and attempt. |
| Response timestamps | Interaction/session coordinator | Use server receipt/delivery timestamps; record interruptions or unknown timing. |
| `QuestionRating` | Student through Delivery/Interaction | Exactly one of `too_easy`, `just_right`, `too_hard`; optional comment. |
| Assessment configuration | System/instructor | Allowed formats, bounds, source policy, target length, timeout behavior, model/version. |

### 4.1 Required timing fields

Response time is measured from confirmed question delivery to response receipt:

```text
response_time_ms = response_received_at - question_presented_at
```

If delivery was not confirmed, the tab was backgrounded, the session was
resumed, or either timestamp is unavailable, timing quality MUST be `unknown`
or `interrupted`. Such timing MUST NOT increase difficulty or lower a score.

### 4.2 Source policy

An assessment evidence request MUST include:

```json
{
  "allowed_source_types": ["lecture_notes", "textbook"],
  "excluded_source_types": ["syllabus", "other"]
}
```

The Assessment module MUST validate the returned sources again. Course Context
may define scope, concepts, prerequisites, and learning goals, but administrative
syllabus text MUST NOT be used as evidence for a question, answer key,
correctness judgment, or explanation. Textbook passages may supplement notes
but MUST NOT override a conflicting lecture-note convention. A generated
question without sufficient passage support MUST not be delivered.

## 5. Functions and expected behavior

| Function | Receives | Returns | Expected behavior |
|---|---|---|---|
| `start_assessment` | Start request, course/session refs | `AssessmentSession` | Validate configuration and create a session with no active question. |
| `select_target` | Learner/tutoring history, prior assessment results | Target concept/objective | Prefer unresolved or weakly evidenced concepts; respect requested scope and avoid unsupported targets. |
| `compute_difficulty` | Correctness, response time, rating, history | `DifficultyDecision` | Combine bounded signals, apply guardrails, and record the rationale. |
| `request_course_evidence` | Target and course snapshot | `GroundingBundle` | Retrieve lecture notes first and textbook supplements; reject wrong-course, stale, syllabus, or unsupported passages. |
| `generate_question_bank` | Course Context scope, difficulty range, retrieved passages | Candidate bank | Generate up to three supported questions per concept with answer keys, rubrics, and citations. |
| `validate_question` | Candidate and grounding bundle | Frozen `AssessmentQuestion` or failure | Check format, answerability, uniqueness, source support, leakage, LaTeX, and schema validity. |
| `present_question` | Frozen question | `TutoringAction`/assessment delivery request | Reveal only display-safe fields; keep answer/rubric restricted. |
| `accept_response` | Confirmed `StudentEvidence` | Evaluation request | Enforce active-question/attempt links; never score raw or ambiguous recognition. |
| `evaluate_response` | Evidence, frozen key/rubric, same-version sources | `AssessmentEvaluation` | Identify correct, partial, incorrect, unsupported, and omitted elements and explain why. |
| `present_result` | Evaluation and safe citations | Feedback action | Show score band, findings, explanation, and lecture-note-first citations without exposing hidden model reasoning. |
| `record_question_rating` | Student rating | `QuestionRating` | Store the rating separately from correctness and mark the cycle complete. |
| `record_assessment_result` | Completed evaluation, rating, and difficulty decision | Engine acknowledgement and optional `TutoringAction` | Send factual evidence to the Engine; only the Engine updates learner state or selects a targeted intervention. Log Engine failures without losing the completed assessment cycle. |
| `choose_next_question` | Completed cycle, student progress, frozen bank | Next question or end | Skip mastered concepts; stop at 20 questions, bank exhaustion, or when all supported concepts are provisionally demonstrated. |
| `summarize_cohort` | Source-versioned course observations | Cohort knowledge-gap report | Report aggregate counts of reinforced/mixed concepts; never expose student identifiers. |
| `end_assessment` | Session state | `AssessmentSummary` plus course-progress view | Return completed count and current-session evidence; the companion view includes cumulative coverage, unasked/unsupported points, and limitations without claiming certified mastery. |

### Course question bank and provisional progress

On publication, or after Course Context review, the configured DP provider
MUST generate exactly three questions for each concept with sufficient
lecture-note/textbook evidence. Course Context supplies scope, prerequisites,
and learning goals; it does not supply administrative question content.
Lecture-note passages are retrieved first and remain authoritative when
textbook passages conflict. Every question MUST cite its supporting passages,
and its answer key and rubric MUST be schema-validated before the bank is
persisted with the source version. A generation failure or unsupported concept
MUST remain visible; the system MUST NOT fall back to template questions.
At most three concepts are processed concurrently. A malformed concept response
gets one correction attempt. Each validated set of three, or a determination
that no eligible passages exist, is checkpointed against the exact course and
source version. A failed build retains those checkpoints for an explicit retry;
neither an incomplete build nor checkpoints for another version unlock assessment.

For each pseudonymous student ID and source version, a bank question is reserved
when presented so overlapping sessions do not issue it twice; an observation is
stored only after a response is scored. An unanswered presentation consumes a
question slot but supplies no mastery evidence. At the end of each response,
provisional mastery is recomputed from all that student's observations for the
concept. At least two observations, an average score of `0.80` or higher, and
no score below `0.65` are required for a mastery-based skip. Selection favors
topics with the fewest directly scored questions, avoiding already-seen titles
and presentations where possible. A stable student- and bank-specific tie-break
varies topic selection; the nearest available difficulty is chosen within the
topic. A fresh quiz with enough eligible topics targets 20 different concepts.
If fewer remain, the selector can revisit unmastered direct targets.
The first 20 distinct scored questions across sessions form
the student's quiz. Each contributes its final score with equal weight. On the
twentieth score, Assessment skips the difficulty rating and returns the final
report; reopening the same quiz shows that report, not another question.
Unanswered presentations and intermediate retries do not count. An early exit
or an exhausted bank with fewer than 20 scores has no official grade.
Concepts without
sufficient sources, concepts not reached before the session limit, and
exhausted concepts below threshold MUST be reported as unsupported or
insufficient evidence, not as mastered.

An optional local semantic checker examines the student's own explanations,
including on an explicitly selected objective answer. At resolution it may
record an unasked additional concept only with a high-confidence, consistent
judgment supported by an actual student quote and a quote in that concept's
frozen lecture-note/textbook sources. The primary observation is committed
first; a bounded background worker verifies additional coverage without holding
the student's session lock or delaying the next question. A subsequent transaction
attaches verified evidence only to that committed evaluation and only if the
topic has still not been presented. Pending, interrupted or failed checks
never change a grade or skip a topic. Links store evidence IDs, passage IDs
and quote offsets, not another copy of the answer. These concepts are skipped
for this student and source version, but do not add grade slots or certify
mastery. Bare choices, unsupported or uncertain claims, or an unavailable
checker cannot produce skips. Reports distinguish direct, additionally
explained, and unassessed concepts, and label single-question signals as tentative.

`POST /api/courses/{course_id}/assessment-report` with a pseudonymous
`student_id` reads `quiz_report` without starting a session. Its overall
score is in `[0,1]` (null before completion); it lists strengths, reinforcement
needs, mixed evidence, and coverage. Course-wide session responses expose the
same report inside `course_progress`. Historical records are not rewritten.

The cohort's `quiz_results` counts each completed student once, averages those
students' final scores, and summarizes their evidence per concept. Students
with fewer than 20 scored questions are excluded from this official summary.
Separately, after every scored response, the cohort report MUST update live aggregate
per-concept counts for students with insufficient, mixed, reinforced, or
provisionally demonstrated evidence. Student IDs MUST NOT be included in the
cohort response.

### 5.1 One-question-at-a-time state machine

```mermaid
stateDiagram-v2
    [*] --> BankBuilding: course published / Course Context approved
    BankBuilding --> BankReady: grounded questions validated
    BankBuilding --> BankIncomplete: source or generation failure
    BankReady --> Ready: student starts assessment
    Ready --> Active: select unasked question + difficulty
    Active --> Evaluating: confirmed StudentEvidence received
    Evaluating --> AwaitingRating: result delivered
    AwaitingRating --> Ready: rating and observation recorded
    Ready --> Complete: mastery, bank exhaustion, limit, or stop
    Active --> Paused: timeout / delivery failure
```

The system MUST NOT generate or expose question N+1 while question N is
`Active`, `Evaluating`, or `AwaitingRating`.

### 5.2 Question formats

| Format | Required behavior |
|---|---|
| Multiple choice | 2–5 choices; one best answer unless explicitly marked multi-select; plausible note-grounded distractors; no trick wording. |
| True/false | One precise proposition; answer key includes the note-grounded reason and, when false, a corrected statement. |
| Open ended | With local semantic grading enabled, compare each frozen required idea to the learner's meaning, using the expected answer, reviewed terminology and cited passages. Equivalent wording and notation earn the same credit. |

Question and response content SHOULD use `$...$` for inline LaTeX and `$$...$$`
for standalone equations. Delivery MUST render the source text safely while the
canonical record retains the original LaTeX.

### 5.3 Non-binary correctness

When local semantic grading is enabled for a course-wide open answer, the
grader interprets each frozen required element using the reference, course
terminology and cited passages. Non-missing judgments must cite words in that
answer. The backend awards 1, 0.5 or 0 per criterion and uses their mean as the
rubric signal, without a word-count penalty. Malformed or unsubstantiated
judgments leave the same attempt available; they are not lexical failures.
Confirmed additional coverage is never an input to this grade.

`correctness_score` is a bounded value in `[0.0, 1.0]`, supported by explicit
rubric dimensions rather than an unsupported model confidence. Recommended V1
dimensions are:

| Dimension | Meaning | Example weight |
|---|---|---:|
| `concept` | Correct underlying concept or claim | 0.35 |
| `method` | Appropriate approach or reasoning path | 0.25 |
| `execution` | Algebra, arithmetic, logic, or factual execution | 0.25 |
| `communication` | Required explanation, units, notation, or justification | 0.15 |

Weights MUST be frozen with the question and sum to `1.0`. A dimension result
contains `earned` in `[0,1]`, `status` (`correct`, `partial`, `incorrect`,
`omitted`, `not_applicable`), a concise explanation, and supporting source
references. The total is the weighted sum of applicable dimensions. Question
types MAY use different weights, but the rubric cannot change after delivery.

The evaluation MUST distinguish:

- mathematically/conceptually correct content;
- partially correct reasoning;
- a correct result with unsupported or wrong reasoning;
- an incorrect result with useful intermediate work;
- omitted evidence; and
- insufficient evidence to judge.

### 5.4 Difficulty adaptation

V1 difficulty is an ordinal level `1..5`. The next level changes by at most one
step per completed question. The decision uses four bounded signals:

1. **Response quality:** rubric score and which dimensions failed.
2. **Response time:** relative to an item expectation and, when available, the
   student's rolling median for the same format—not a universal speed target.
3. **Student rating:** `too_easy`, `just_right`, or `too_hard`.
4. **Tutoring history:** recent help level, retries, unresolved concept gaps,
   and prior demonstrated evidence for the selected concept.

Recommended starting rule:

- Increase one level only when correctness is at least `0.80`, no critical
  dimension is incorrect, and the combined timing/rating/history signal does
  not indicate excessive difficulty.
- Decrease one level when correctness is below `0.50`, a prerequisite gap is
  active, or the student reports `too_hard` with supporting evidence.
- Otherwise keep the level unchanged.

The student rating can influence the next question but MUST NOT alter the score
of the completed response. Fast responses alone MUST NOT increase difficulty;
slow or interrupted responses alone MUST NOT decrease correctness. Every
decision records the input signals, missing signals, chosen level, and bounded
rationale.

### 5.5 Question generation and validation

Before delivery, the module MUST verify:

1. The target concept and objective belong to the active course/version.
2. At least one supporting lecture-note or textbook passage exists, with
   lecture-note sources preferred.
3. All answer-key claims and required explanation elements resolve to those
   passages.
4. No syllabus or disallowed source passage is present.
5. The prompt is answerable without unseen information.
6. The answer key is unique enough for the selected format.
7. Distractors are plausible but not also correct under the cited sources.
8. LaTeX is syntactically renderable or safely shown as source text.
9. The question does not reveal its answer through wording, metadata, sources,
   or a prior activity-log event.
10. The question is not a near-duplicate of another question in the frozen bank.

### 5.6 Evaluation and feedback

Evaluation MUST use the frozen question, frozen rubric, confirmed evidence, and
the same source-content versions used when the question was generated. It MUST
return:

- what was correct;
- what was partially correct;
- what was incorrect or missing;
- why, in student-facing language;
- the rubric-derived score and limitations;
- relevant lecture-note-first citations with page/line/highlight links; and
- whether human review or a tutoring handoff is recommended.

The student-facing explanation MUST NOT cite the syllabus. If the retrieved
source set cannot support the judgment, return `insufficient_grounding` and do
not invent an explanation or silently switch to general model knowledge.

## 6. Outputs and records

All records use the common envelope and identifiers in `interfaces.md`.
Their machine-readable contracts are:

| Record | JSON Schema |
|---|---|
| `AssessmentSession` | [`schemas/assessment-session.schema.json`](schemas/assessment-session.schema.json) |
| `AssessmentQuestion` | [`schemas/assessment-question.schema.json`](schemas/assessment-question.schema.json) |
| `AssessmentEvaluation` | [`schemas/assessment-evaluation.schema.json`](schemas/assessment-evaluation.schema.json) |
| `QuestionRating` | [`schemas/question-rating.schema.json`](schemas/question-rating.schema.json) |
| `DifficultyDecision` | [`schemas/difficulty-decision.schema.json`](schemas/difficulty-decision.schema.json) |
| `AssessmentSummary` | [`schemas/assessment-summary.schema.json`](schemas/assessment-summary.schema.json) |

Implementation MUST additionally check cross-record and arithmetic invariants
that JSON Schema cannot fully express: record-specific IDs equal `record_id`,
rubric weights sum to `1.0`, choice/rationale IDs resolve, `line_end >=
line_start`, score totals match frozen weights, and next difficulty differs by
at most one level.

### 6.1 `AssessmentSession`

| Field | Required | Description |
|---|---:|---|
| `assessment_session_id`, `course_id`, `session_id`, `user_id` | Yes | Identity and scope. |
| `status` | Yes | `ready`, `active`, `awaiting_rating`, `paused`, `complete`, `failed`. |
| `allowed_question_types` | Yes | V1 subset of `multiple_choice`, `true_false`, `open_ended`. |
| `target_scope` | Yes | Requested concepts/objectives or course-wide scope. |
| `current_difficulty` | Yes | Integer `1..5`. |
| `active_question_id` | No | At most one. |
| `completed_question_ids` | Yes | Ordered IDs. |
| `course_context_version`, `retrieval_snapshot_id` | Yes | Frozen course/index versions. |

### 6.2 `AssessmentQuestion`

| Field | Visibility | Description |
|---|---|---|
| `assessment_question_id`, `assessment_session_id`, `question_id`, `attempt_id` | Shared | Stable links. |
| `concept_ids`, `objective_ids`, `difficulty_level`, `question_type` | Shared | Target and presentation metadata. |
| `prompt_latex`, `choices` | Student-safe | Delivered question content. |
| `figure` | Student-safe, optional | Line or scatter plot with axis labels and numeric points, frozen with the question. |
| `answer_key`, `rubric`, `distractor_rationales` | Restricted | Frozen evaluation material; MUST NOT reach student UI before submission. |
| `grounding_passage_ids`, `content_versions` | Shared/restricted view | Exact lecture-note/textbook support. Student-facing links MAY appear after evaluation. |
| `expected_time_ms` | Restricted/diagnostic | Optional adaptation reference, never a correctness threshold. |
| `status` | Shared | `candidate`, `validated`, `active`, `answered`, `evaluated`, `closed`, `invalid`. |

### 6.3 `AssessmentEvaluation`

| Field | Required | Description |
|---|---:|---|
| `evaluation_id`, `assessment_question_id`, `evidence_id` | Yes | Exact evaluated response. |
| `correctness_score` | Yes | Rubric-derived `[0,1]` score. |
| `dimension_results` | Yes | Earned value, status, explanation, and source refs per dimension. |
| `correct_elements`, `partial_elements`, `incorrect_elements`, `omitted_elements` | Yes | Factual result breakdown. |
| `feedback_latex` | Yes | Student-facing explanation with safe LaTeX. |
| `grounding_refs` | Yes | Lecture-note-first passage/page/line/highlight references. |
| `response_time_ms`, `timing_quality` | Yes | Timing observation and quality. |
| `review_status` | Yes | `not_required`, `recommended`, `required`. |
| `limitations` | Yes | Missing evidence, checker limits, or grounding limits. |

### 6.4 `QuestionRating`

| Field | Required | Description |
|---|---:|---|
| `rating_id`, `assessment_question_id`, `evaluation_id` | Yes | Links rating to the completed result. |
| `perceived_difficulty` | Yes | `too_easy`, `just_right`, or `too_hard`. |
| `comment` | No | Optional student explanation. |
| `submitted_at` | Yes | Timestamp. |

### 6.5 `DifficultyDecision`

Contains the prior and next levels, correctness signal, timing signal/quality,
student rating, tutoring-history summary reference, missing signals, bounded
rationale, and policy version. It MUST be reproducible from stored inputs and
MUST NOT contain private model chain-of-thought.

### 6.6 `AssessmentSummary`

Contains current-session question count, format/difficulty history,
concept-level evidence, source versions, and limitations. The companion
course-progress view combines the student's source-versioned observations
across sessions and lists remaining/unsupported questions. Both outputs MUST
distinguish `insufficient_evidence` from provisional mastery and MUST NOT
represent a score threshold as certified mastery.

## 7. Integration and handoffs

```mermaid
sequenceDiagram
    participant UI as Delivery/UI
    participant A as Assessment
    participant C as Course Context
    participant R as Retrieval
    participant P as Configured Provider
    participant I as Interaction
    participant T as Tutoring Engine
    participant L as Activity Trace

    C->>A: Course Context + eligible source versions
    A->>R: Lecture-note-first evidence request per supported concept
    R-->>A: GroundingBundle + source locations
    A->>P: Generate up to three candidate questions per concept
    P-->>A: Candidate questions and answer keys
    A->>A: Validate and persist source-versioned frozen bank
    UI->>A: AssessmentStartRequest
    A->>C: Resolve course concepts + source version
    A->>T: Request relevant learner/tutoring summary
    A->>A: Select unasked question for an unmastered concept
    A->>UI: Display-safe AssessmentQuestion
    UI-->>I: Student response
    I-->>A: Confirmed StudentEvidence + timing
    A->>A: Evaluate against frozen rubric and source set
    A->>UI: AssessmentEvaluation + citations
    UI-->>A: QuestionRating
    A->>A: Update student evidence and cohort counts
    A->>A: DifficultyDecision
    A->>L: Question, response, result, rating, adaptation events
    A->>UI: Next question or summary + course progress
```

### 7.1 Interaction contract

Interaction sends only confirmed `StudentEvidence` tied to the active
assessment question. Raw OCR, unresolved ambiguity, or a response for a stale
question MUST be rejected before evaluation. Assessment returns the next
display action to the coordinator; it does not capture input directly.

### 7.2 Retrieval contract

Assessment supplies active course/version, target concepts, intended operation
(`assessment_generation` or `assessment_evaluation`), and the source allowlist.
Retrieval returns only eligible passages or a structured no-support/failure
status. Assessment validates the source types and versions before use.

### 7.3 Delivery contract

Delivery receives display-safe question or feedback content plus available
response controls. It returns `DeliveryResult` with presentation time/status.
Delivery MUST NOT receive answer keys before the student response is closed and
MUST NOT compute correctness or choose difficulty.

### 7.4 Activity-log contract

The student-visible Activity log SHOULD show:

- question type, concept, difficulty, and delivered prompt;
- preserved response and confirmed transcription when different;
- response-time value only when policy permits showing it;
- correctness score and dimension-level result;
- concise feedback and note citations;
- perceived-difficulty rating; and
- the next difficulty level with a short policy rationale.

Restricted answer keys, distractor rationales, raw model output, and private
diagnostic data MUST not appear before response closure. Diagnostic logging MAY
record model/version, latency, token use, estimated cost, retrieval/query IDs,
and validation failures under the shared logging configuration.

## 8. Expected failures

| Failure | Detection/response | Downstream behavior |
|---|---|---|
| No lecture-note/textbook support | Mark the concept unsupported in the bank. | Do not generate a question for it; report it as unassessed. |
| Retrieval returns syllabus or `other` content | Return `source_policy_violation`; log passage IDs. | Reject the source set; do not use administrative syllabus content as question evidence. |
| Generated question is ambiguous or has multiple correct answers | Return `question_validation_failed`; retry within budget. | Never deliver invalid candidate. |
| Provider output or question-bank persistence fails | Store a visible failure status and safe error summary. | Do not fall back to template questions; allow an explicit retry. |
| Question bank is exhausted or the 20-question session limit is reached | End with a course-progress view. | Mark remaining knowledge as insufficient evidence, not mastered. |
| Answer/rubric leakage | Return `content_leakage_detected`. | Block delivery and regenerate within budget. |
| Unconfirmed handwriting ambiguity | Return `confirmation_required`. | Interaction asks student to confirm; no score. |
| Stale/wrong question response | Return `question_link_mismatch`. | Preserve submission; do not evaluate against another question. |
| Missing/interrupted timing | Mark `timing_quality=unknown/interrupted`. | Continue evaluation; exclude timing from adaptation. |
| Unsupported response or insufficient evidence | Return `insufficient_evidence`. | Explain what is needed; do not force binary incorrect. |
| Evaluation lacks source support | Return `insufficient_grounding`. | Do not invent correctness explanation; recommend review/tutoring. |
| Model/checker disagreement | Mark `review_required`; preserve both bounded results. | Do not present high-confidence judgment until resolved by policy/human review. |
| Delivery failure | Keep question/result pending and retry same ID. | Do not advance or start timing until confirmed delivery. |
| Rating omitted or times out | Record `rating_skipped` per policy. | Default to conservative no-change adaptation; do not fabricate rating. |
| Concurrent next-question request | Return `active_question_exists`. | Return existing active question; do not create another. |

## 9. Logging and observability

Minimum operational events:

- `assessment_started`
- `assessment_target_selected`
- `assessment_grounding_received`
- `assessment_question_validated`
- `assessment_question_presented`
- `assessment_response_received`
- `assessment_evaluated`
- `assessment_feedback_presented`
- `assessment_rating_recorded` or `assessment_rating_skipped`
- `assessment_difficulty_decided`
- `assessment_completed`, `assessment_paused`, or `assessment_failed`

Each event MUST include record IDs, session/course/question/attempt links,
producer/version, timestamp, status, and correlation ID. Operational records
needed to resume the quiz remain enabled even when diagnostic logging is off.

Optional diagnostics include retrieval scores, prompt/model versions, raw
structured provider output subject to retention policy, validation attempts,
latency by component, token counts, and estimated cost. Never log API keys,
private chain-of-thought, or unrestricted student artifacts.

## 10. Example cycle

1. The learner has partial tutoring evidence for the chain rule and starts an
   assessment at difficulty 2.
2. Assessment retrieves only chain-rule passages from the lecture notes.
3. It freezes and presents one open-ended question using LaTeX.
4. The student submits a confirmed handwritten response in 95 seconds.
5. Evaluation awards concept `1.0`, method `0.7`, execution `0.5`, and
   communication `0.7`, producing a weighted total of `0.755` and explaining the
   sign error with note citations.
6. The student rates the question `just_right`.
7. The policy retains difficulty 2 because the response is partially correct;
   it selects a reinforcement question targeting execution rather than raising
   difficulty.
8. The Activity log shows the question, confirmed response, dimension result,
   note citations, rating, and short adaptation rationale.

### 10.1 Example record fragments

```json
{
  "record_type": "AssessmentEvaluation",
  "assessment_question_id": "aq-17",
  "evidence_id": "evidence-42",
  "correctness_score": 0.755,
  "dimension_results": [
    {"dimension": "concept", "earned": 1.0, "status": "correct"},
    {"dimension": "method", "earned": 0.7, "status": "partial"},
    {"dimension": "execution", "earned": 0.5, "status": "partial"},
    {"dimension": "communication", "earned": 0.7, "status": "partial"}
  ],
  "response_time_ms": 95000,
  "timing_quality": "valid",
  "grounding_refs": ["passage-notes-p14-l8-l20"],
  "review_status": "not_required",
  "limitations": []
}
```

```json
{
  "record_type": "DifficultyDecision",
  "assessment_question_id": "aq-17",
  "previous_level": 2,
  "next_level": 2,
  "student_rating": "just_right",
  "policy_version": "assessment-difficulty-v1",
  "rationale": "Keep level; reinforce execution after a partially correct response."
}
```

## 11. V1 acceptance scenarios

1. Publishing a supported course produces three source-grounded questions per
   supported knowledge point, with lecture notes preferred, frozen rubrics,
   and no syllabus administration details.
2. A confirmed response produces a reproducible non-binary score, explains
   right/partial/wrong elements, and cites source page/line locations.
3. An ambiguous handwritten response remains unscored until confirmation.
4. A `too_hard` rating affects only the next difficulty decision, not the
   completed score.
5. Missing or interrupted timing does not lower correctness or independently
   change difficulty.
6. A wrong-course, syllabus, or stale-version passage blocks generation; a
   textbook passage may supplement but cannot override lecture notes.
7. Refreshing/reconnecting restores the one active question without generating
   a duplicate.
8. Question, response, result, rating, and adaptation appear in Activity log in
   order without leaking the answer before response closure.
9. Two qualifying observations provisionally demonstrate a concept and skip its
   remaining questions across sessions; the SQLite store preserves the progress.
10. The assessment stops at 20 questions, and the cohort report updates
    aggregate reinforcement counts without exposing student IDs.
11. A concept without sufficient course-source support is marked unassessed and
   offers a safe fallback rather than using general model knowledge.

## 12. Open questions

1. Should assessment evaluation be a dedicated Tutoring Engine port or a
   constrained action-card path through the existing port?
2. Which component owns durable cross-question concept performance: Assessment
   session state or `LearnerState`?
3. Who defines initial difficulty when there is no tutoring history?
4. Which checker types are required for V1 open-ended mathematics, and when is
   human review mandatory?
5. Should source links be revealed immediately after each result or only after
   the learner completes a retry?
6. What minimum number/diversity of observations is required before an
   assessment summary may say more than `insufficient_evidence`?
7. Which assessment records should be promoted into `interfaces.md` before
   implementation begins?

