"""Local SQLite storage for generated assessment banks and anonymous cohort evidence."""

from __future__ import annotations

import json
import sqlite3
from uuid import uuid4
from pathlib import Path
from typing import Any

from .mastery import QUIZ_QUESTION_LIMIT, evidence_status, final_quiz_score
from .models import AdditionalCoverage


class QuestionNotPending(ValueError):
    """A finalized or unreserved question cannot contribute another grade."""


class SQLiteAssessmentStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 30000")
        return connection

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS class_activities (
                    id TEXT PRIMARY KEY, course_id TEXT NOT NULL, version TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS class_members (
                    activity_id TEXT NOT NULL, browser_id TEXT NOT NULL, student_id TEXT NOT NULL UNIQUE,
                    PRIMARY KEY (activity_id, browser_id)
                );
            """)
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS assessment_question_banks (
                    course_id TEXT NOT NULL,
                    source_version TEXT NOT NULL,
                    status TEXT NOT NULL,
                    bank_json TEXT,
                    error_message TEXT,
                    generated_at TEXT NOT NULL,
                    PRIMARY KEY (course_id, source_version)
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS assessment_bank_checkpoints (
                    course_id TEXT NOT NULL,
                    source_version TEXT NOT NULL,
                    concept_id TEXT NOT NULL,
                    questions_json TEXT NOT NULL,
                    PRIMARY KEY (course_id, source_version, concept_id)
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS assessment_observations (
                    evaluation_id TEXT PRIMARY KEY,
                    assessment_id TEXT NOT NULL,
                    course_id TEXT NOT NULL,
                    source_version TEXT NOT NULL,
                    student_id TEXT NOT NULL,
                    concept_id TEXT NOT NULL,
                    question_id TEXT NOT NULL,
                    score REAL NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS assessment_observations_cohort_idx
                ON assessment_observations (course_id, source_version, concept_id, student_id)
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS assessment_student_questions (
                    course_id TEXT NOT NULL,
                    source_version TEXT NOT NULL,
                    student_id TEXT NOT NULL,
                    concept_id TEXT NOT NULL,
                    question_id TEXT NOT NULL,
                    assessment_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (course_id, source_version, student_id, question_id)
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS assessment_additional_coverage (
                    course_id TEXT NOT NULL, source_version TEXT NOT NULL, student_id TEXT NOT NULL,
                    concept_id TEXT NOT NULL, evaluation_id TEXT NOT NULL, evidence_id TEXT NOT NULL,
                    passage_id TEXT NOT NULL, student_start INTEGER NOT NULL, student_end INTEGER NOT NULL,
                    source_start INTEGER NOT NULL, source_end INTEGER NOT NULL,
                    PRIMARY KEY (course_id, source_version, student_id, concept_id)
                )
                """
            )

    def create_activity(self, course_id: str, version: str) -> str:
        activity_id = uuid4().hex
        with self._connect() as db:
            db.execute("INSERT INTO class_activities VALUES (?, ?, ?)", (activity_id, course_id, version))
        return activity_id

    def activity(self, activity_id: str) -> dict | None:
        with self._connect() as db:
            row = db.execute("SELECT * FROM class_activities WHERE id=?", (activity_id,)).fetchone()
        return dict(row) if row else None

    def join_activity(self, activity_id: str, browser_id: str) -> str:
        with self._connect() as db:
            db.execute("INSERT INTO class_members VALUES (?, ?, ?) ON CONFLICT(activity_id,browser_id) DO NOTHING",
                       (activity_id, browser_id, "student-" + uuid4().hex))
            return db.execute("SELECT student_id FROM class_members WHERE activity_id=? AND browser_id=?",
                              (activity_id, browser_id)).fetchone()[0]

    def is_member(self, activity_id: str, student_id: str) -> bool:
        with self._connect() as db:
            return db.execute("SELECT 1 FROM class_members WHERE activity_id=? AND student_id=?",
                              (activity_id, student_id)).fetchone() is not None

    def activity_results(self, activity_id: str) -> dict:
        with self._connect() as db:
            joined = db.execute("SELECT COUNT(*) FROM class_members WHERE activity_id=?", (activity_id,)).fetchone()[0]
            rows = db.execute("""
                WITH observations AS (
                    SELECT o.*, ROW_NUMBER() OVER (
                        PARTITION BY o.student_id,o.question_id ORDER BY o.created_at,o.evaluation_id
                    ) AS attempt
                    FROM class_activities a JOIN class_members m ON m.activity_id=a.id
                    JOIN assessment_observations o ON o.course_id=a.course_id
                        AND o.source_version=a.version AND o.student_id=m.student_id
                    WHERE a.id=?
                ), student_means AS (
                    SELECT concept_id, student_id, AVG(score) AS score FROM observations
                    WHERE attempt=1 GROUP BY concept_id, student_id
                )
                SELECT concept_id, COUNT(*) AS students, AVG(score) AS mean_score
                FROM student_means GROUP BY concept_id ORDER BY mean_score, concept_id
            """, (activity_id,)).fetchall()
        return {"joined": joined, "topics": [dict(row) for row in rows]}

    def save_question_bank(
        self,
        *,
        course_id: str,
        source_version: str,
        status: str,
        generated_at: str,
        bank: dict[str, Any] | None = None,
        error_message: str | None = None,
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO assessment_question_banks
                    (course_id, source_version, status, bank_json, error_message, generated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(course_id, source_version) DO UPDATE SET
                    status=excluded.status,
                    bank_json=excluded.bank_json,
                    error_message=excluded.error_message,
                    generated_at=excluded.generated_at
                """,
                (
                    course_id,
                    source_version,
                    status,
                    json.dumps(bank, ensure_ascii=False, sort_keys=True) if bank is not None else None,
                    error_message,
                    generated_at,
                ),
            )
            if status in {"ready", "ready_with_gaps"}:
                connection.execute(
                    "DELETE FROM assessment_bank_checkpoints WHERE course_id = ? AND source_version = ?",
                    (course_id, source_version),
                )

    def save_bank_checkpoint(
        self, course_id: str, source_version: str, concept_id: str, questions: list[dict[str, Any]]
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO assessment_bank_checkpoints (course_id, source_version, concept_id, questions_json)"
                " VALUES (?, ?, ?, ?)",
                (course_id, source_version, concept_id, json.dumps(questions, ensure_ascii=False)),
            )

    def bank_checkpoints(self, course_id: str, source_version: str) -> dict[str, list[dict[str, Any]]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT concept_id, questions_json FROM assessment_bank_checkpoints"
                " WHERE course_id = ? AND source_version = ?",
                (course_id, source_version),
            ).fetchall()
        return {row["concept_id"]: json.loads(row["questions_json"]) for row in rows}

    def bank_checkpoint_count(self, course_id: str, source_version: str) -> int:
        with self._connect() as connection:
            return connection.execute(
                "SELECT COUNT(*) FROM assessment_bank_checkpoints WHERE course_id = ? AND source_version = ?",
                (course_id, source_version),
            ).fetchone()[0]

    def load_question_bank(self, course_id: str, source_version: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT bank_json FROM assessment_question_banks
                WHERE course_id = ? AND source_version = ? AND status IN ('ready', 'ready_with_gaps')
                """,
                (course_id, source_version),
            ).fetchone()
        if row is None or row["bank_json"] is None:
            return None
        bank = json.loads(row["bank_json"])
        return bank if isinstance(bank, dict) else None

    def question_bank_status(self, course_id: str, source_version: str) -> dict[str, Any]:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT status, bank_json, error_message, generated_at
                FROM assessment_question_banks
                WHERE course_id = ? AND source_version = ?
                """,
                (course_id, source_version),
            ).fetchone()
        if row is None:
            return {"status": "not_generated", "question_count": 0}
        bank = json.loads(row["bank_json"]) if row["bank_json"] else {}
        bank_concepts = bank.get("concepts", []) if isinstance(bank, dict) else []
        return {
            "status": row["status"],
            "question_count": len(bank.get("questions", [])) if isinstance(bank, dict) else 0,
            "supported_concept_count": sum(
                item.get("status") == "supported"
                for item in bank_concepts
                if isinstance(item, dict)
            ),
            "unsupported_concepts": bank.get("unsupported_concepts", []) if isinstance(bank, dict) else [],
            "error": row["error_message"],
            "generated_at": row["generated_at"],
        }

    @staticmethod
    def _scored_count(connection: sqlite3.Connection, course_id: str, source_version: str, student_id: str) -> int:
        return connection.execute(
            """SELECT COUNT(DISTINCT question_id) FROM assessment_observations
               WHERE course_id = ? AND source_version = ? AND student_id = ?""",
            (course_id, source_version, student_id),
        ).fetchone()[0]

    def quiz_completed(self, course_id: str, source_version: str, student_id: str) -> bool:
        with self._connect() as connection:
            return self._scored_count(connection, course_id, source_version, student_id) >= QUIZ_QUESTION_LIMIT

    def record_observation(
        self,
        *,
        evaluation_id: str,
        assessment_id: str,
        course_id: str,
        source_version: str,
        student_id: str,
        concept_id: str,
        question_id: str,
        score: float,
        created_at: str,
    ) -> int | None:
        """Return the new quiz count, or None if another session already finished it."""
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            count = self._scored_count(connection, course_id, source_version, student_id)
            if count >= QUIZ_QUESTION_LIMIT:
                return None
            updated = connection.execute(
                """UPDATE assessment_student_questions SET status = 'answered'
                   WHERE course_id = ? AND source_version = ? AND student_id = ? AND question_id = ?
                     AND assessment_id = ? AND status = 'presented'""",
                (course_id, source_version, student_id, question_id, assessment_id),
            )
            if not updated.rowcount:
                raise QuestionNotPending("This question is no longer awaiting a score.")
            connection.execute(
                """
                INSERT INTO assessment_observations
                    (evaluation_id, assessment_id, course_id, source_version, student_id,
                     concept_id, question_id, score, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    evaluation_id,
                    assessment_id,
                    course_id,
                    source_version,
                    student_id,
                    concept_id,
                    question_id,
                    score,
                    created_at,
                ),
            )
            return count + 1

    def record_verified_coverage(
        self, evaluation_id: str, additional: list[AdditionalCoverage]
    ) -> list[AdditionalCoverage]:
        """Only attach to a committed score. A topic reserved in the meantime stays active."""
        accepted = []
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            parent = connection.execute(
                "SELECT course_id, source_version, student_id FROM assessment_observations WHERE evaluation_id=?",
                (evaluation_id,),
            ).fetchone()
            if parent is None:
                raise LookupError("Coverage has no finalized primary evaluation.")
            for match in additional:
                scope = (*parent, match.concept_id)
                cursor = connection.execute(
                    """INSERT INTO assessment_additional_coverage
                       (course_id, source_version, student_id, concept_id, evaluation_id, evidence_id,
                        passage_id, student_start, student_end, source_start, source_end)
                       SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                       WHERE NOT EXISTS (SELECT 1 FROM assessment_student_questions
                           WHERE course_id=? AND source_version=? AND student_id=? AND concept_id=?)
                       ON CONFLICT(course_id, source_version, student_id, concept_id) DO NOTHING""",
                    (*scope, evaluation_id, match.evidence_id, match.passage_id, *match.student_span, *match.source_span, *scope),
                )
                if cursor.rowcount:
                    accepted.append(match)
        return accepted

    def record_question_asked(
        self,
        *,
        course_id: str,
        source_version: str,
        student_id: str,
        concept_id: str,
        question_id: str,
        assessment_id: str,
        created_at: str,
        expected_presentations: int | None = None,
    ) -> bool:
        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO assessment_student_questions
                    (course_id, source_version, student_id, concept_id, question_id,
                     assessment_id, status, created_at)
                SELECT ?, ?, ?, ?, ?, ?, 'presented', ?
                WHERE (SELECT COUNT(DISTINCT question_id) FROM assessment_observations
                       WHERE course_id = ? AND source_version = ? AND student_id = ?) < ?
                  AND NOT EXISTS (SELECT 1 FROM assessment_additional_coverage
                       WHERE course_id=? AND source_version=? AND student_id=? AND concept_id=?)
                  AND (? IS NULL OR (SELECT COUNT(*) FROM assessment_student_questions
                       WHERE course_id=? AND source_version=? AND student_id=? AND concept_id=?) = ?)
                """,
                (
                    course_id,
                    source_version,
                    student_id,
                    concept_id,
                    question_id,
                    assessment_id,
                    created_at,
                    course_id,
                    source_version,
                    student_id,
                    QUIZ_QUESTION_LIMIT,
                    course_id, source_version, student_id, concept_id,
                    expected_presentations, course_id, source_version, student_id, concept_id, expected_presentations,
                ),
            )
        return cursor.rowcount == 1

    @staticmethod
    def _quiz_observations(
        connection: sqlite3.Connection, course_id: str, source_version: str, student_id: str | None = None
    ) -> list[sqlite3.Row]:
        # Older versions allowed more sessions after question 20. Never rewrite their
        # history; grade the first 20 distinct, resolved questions for each student.
        return connection.execute(
            """
            WITH answers AS (
                SELECT student_id, concept_id, question_id, score, created_at, evaluation_id,
                       ROW_NUMBER() OVER (PARTITION BY student_id, question_id ORDER BY created_at, evaluation_id) AS attempt
                FROM assessment_observations WHERE course_id = ? AND source_version = ?
                AND (? IS NULL OR student_id = ?)
            ), questions AS (
                SELECT *, ROW_NUMBER() OVER (PARTITION BY student_id ORDER BY created_at, evaluation_id) AS position
                FROM answers WHERE attempt = 1
            )
            SELECT student_id, concept_id, question_id, score FROM questions
            WHERE position <= ? ORDER BY student_id, position
            """,
            (course_id, source_version, student_id, student_id, QUIZ_QUESTION_LIMIT),
        ).fetchall()

    def student_progress(
        self,
        *,
        course_id: str,
        source_version: str,
        student_id: str,
    ) -> dict[str, dict[str, Any]]:
        with self._connect() as connection:
            rows = self._quiz_observations(connection, course_id, source_version, student_id)
            asked_rows = connection.execute(
                """
                SELECT concept_id, question_id
                FROM assessment_student_questions
                WHERE course_id = ? AND source_version = ? AND student_id = ? AND status = 'presented'
                """,
                (course_id, source_version, student_id),
            ).fetchall()
            additional = connection.execute(
                """SELECT concept_id, evaluation_id, evidence_id, passage_id, student_start, student_end,
                          source_start, source_end FROM assessment_additional_coverage
                   WHERE course_id=? AND source_version=? AND student_id=?""",
                (course_id, source_version, student_id),
            ).fetchall()
        progress: dict[str, dict[str, Any]] = {}
        for row in rows:
            item = progress.setdefault(
                row["concept_id"], {"scores": [], "asked_question_ids": set()}
            )
            item["scores"].append(float(row["score"]))
            item["asked_question_ids"].add(row["question_id"])
        for row in asked_rows:
            item = progress.setdefault(
                row["concept_id"], {"scores": [], "asked_question_ids": set()}
            )
            item["asked_question_ids"].add(row["question_id"])
        for row in additional:
            item = progress.setdefault(row["concept_id"], {"scores": [], "asked_question_ids": set()})
            item["additional_evidence"] = dict(row)
        return progress

    def cohort_summary(
        self,
        *,
        course_id: str,
        source_version: str,
        concepts: dict[str, str],
    ) -> dict[str, Any]:
        with self._connect() as connection:
            rows = self._quiz_observations(connection, course_id, source_version)
            additional = connection.execute(
                "SELECT concept_id, student_id FROM assessment_additional_coverage WHERE course_id=? AND source_version=?",
                (course_id, source_version),
            ).fetchall()

        per_student: dict[tuple[str, str], list[float]] = {}
        quiz_scores: dict[str, list[float]] = {}
        for row in rows:
            key = (row["concept_id"], row["student_id"])
            per_student.setdefault(key, []).append(float(row["score"]))
            quiz_scores.setdefault(row["student_id"], []).append(float(row["score"]))

        finished = {
            student: grade for student, scores in quiz_scores.items()
            if (grade := final_quiz_score(scores)) is not None
        }
        additional_students: dict[str, set[str]] = {}
        for row in additional:
            additional_students.setdefault(row["concept_id"], set()).add(row["student_id"])

        by_concept: dict[str, list[tuple[str, list[float]]]] = {}
        for (concept_id, student_id), scores in per_student.items():
            by_concept.setdefault(concept_id, []).append((student_id, scores))

        report = []
        completed_concepts = []
        for concept_id, concept_name in concepts.items():
            students = by_concept.get(concept_id, [])
            final_labels = [evidence_status(scores) for student, scores in students if student in finished]
            extra = additional_students.get(concept_id, set())
            final_extra = len(extra.intersection(finished))
            if final_labels or final_extra:
                completed_concepts.append({
                    "concept_id": concept_id, "concept_name": concept_name,
                    "students_with_evidence": len(final_labels),
                    "strength_count": final_labels.count("consistently_demonstrated"),
                    "reinforcement_count": final_labels.count("needs_reinforcement"),
                    "mixed_count": final_labels.count("mixed"),
                    "insufficient_count": final_labels.count("insufficient_evidence"),
                    "also_explained_count": final_extra,
                    "first_positive_count": sum(student in finished and len(scores) == 1 and scores[0] >= 0.8 for student, scores in students),
                    "first_review_count": sum(student in finished and len(scores) == 1 and scores[0] < 0.8 for student, scores in students),
                })
            statuses = [evidence_status(scores) for _, scores in students]
            averages = [sum(scores) / len(scores) for _, scores in students if scores]
            needs_reinforcement = statuses.count("needs_reinforcement")
            mixed = statuses.count("mixed")
            report.append(
                {
                    "concept_id": concept_id,
                    "concept_name": concept_name,
                    "students_with_evidence": len(students),
                    "also_explained_count": len(extra),
                    "provisionally_mastered": statuses.count("consistently_demonstrated"),
                    "needs_reinforcement": needs_reinforcement,
                    "mixed": mixed,
                    "insufficient_evidence": statuses.count("insufficient_evidence"),
                    "average_score": round(sum(averages) / len(averages), 4) if averages else None,
                    "attention_needed": needs_reinforcement + mixed,
                }
            )
        report.sort(
            key=lambda item: (
                -item["attention_needed"],
                item["average_score"] if item["average_score"] is not None else 2.0,
                item["concept_id"],
            )
        )
        return {
            "course_id": course_id,
            "source_version": source_version,
            "student_count": len(quiz_scores),
            "quiz_results": {
                "completed_student_count": len(finished),
                "average_score": round(sum(finished.values()) / len(finished), 4) if finished else None,
                "concepts": completed_concepts,
            },
            "concepts": report,
            "limitations": [
                "Provisional evidence uses assessment responses only and is not certified mastery."
            ],
        }
