import hashlib
import json
import os
import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.agents.agent_instructions import load_agent_section
from app.repositories.protected_memory import MemoryProtection
from app.schemas.models import GenerateRequest, GenerationSource, LlmModel, TestSuite


class OrganizationalMemory:
    """Repository-local, exact-match memory for validated test suites."""

    # Refresh suites generated under the former unconditional quotation-profile policy.
    # Existing records remain stored; stale versions are not reused for new generation.
    GENERATION_POLICY_VERSION = 2

    def __init__(
        self, path: Path, enabled: bool = True, *, protection: MemoryProtection | None = None
    ) -> None:
        self.path = path
        self.enabled = enabled
        self.protection = protection or MemoryProtection.from_environment()

    @staticmethod
    def key_for(request: GenerateRequest, *, include_standards: bool = True) -> str:
        normalized: dict[str, Any] = {
            "description": " ".join(request.description.casefold().split()),
            "additional_context": " ".join(request.additional_context.casefold().split()),
            "output_format": request.output_format.value,
            "generation_target": request.generation_target.value,
            "manual_testing_type": request.manual_testing_type.value,
            "llm_model": request.llm_model.value,
            # Request identity version; naming-policy refreshes retain this key for replacement.
            "schema_version": 8,
        }
        if include_standards:
            from app.agents.agent_instructions import policy_fingerprint
            from app.services.workspace_policy import standards

            normalized["feature_standards"] = standards("feature")
            normalized["agent_policy"] = policy_fingerprint()
        if (
            request.finance_product_id
            or request.finance_journey_ids
            or request.finance_calculation is not None
        ):
            normalized["finance_scope"] = {
                "product": request.finance_product_id,
                "journeys": sorted(request.finance_journey_ids),
                "grounded_context": request.additional_context,
            }
        value = json.dumps(normalized, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    def get(self, request: GenerateRequest) -> TestSuite | None:
        if not self.enabled or not self.path.exists():
            return None
        key = self.key_for(request)
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT suite_json, generation_policy_version FROM test_suite_memory "
                "WHERE memory_key = ?",
                (key,),
            ).fetchone()
            if row is None or row[1] != self.GENERATION_POLICY_VERSION:
                return None
            connection.execute(
                "UPDATE test_suite_memory SET last_accessed_at = ?, "
                "access_count = access_count + 1 "
                "WHERE memory_key = ?",
                (self._now(), key),
            )
            connection.commit()
        suite = TestSuite.model_validate_json(row[0])
        return suite.model_copy(
            update={
                "generation_source": GenerationSource.ORGANIZATIONAL_MEMORY,
                "memory_key": key[:12],
            }
        )

    def put(self, request: GenerateRequest, suite: TestSuite) -> TestSuite:
        if not self.enabled:
            return suite
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._restrict_permissions(self.path.parent, 0o700)
        key = self.key_for(request)
        stored = suite.model_copy(
            update={
                "generation_source": GenerationSource.COPILOT,
                "memory_key": key[:12],
            }
        )
        now = self._now()
        with closing(self._connect()) as connection:
            connection.execute(
                """INSERT INTO test_suite_memory
                   (memory_key, suite_json, created_at, last_accessed_at, access_count,
                    generation_policy_version)
                   VALUES (?, ?, ?, ?, 0, ?)
                   ON CONFLICT(memory_key) DO UPDATE SET
                     suite_json = excluded.suite_json,
                     created_at = excluded.created_at,
                     last_accessed_at = excluded.last_accessed_at,
                     generation_policy_version = excluded.generation_policy_version""",
                (key, stored.model_dump_json(), now, now, self.GENERATION_POLICY_VERSION),
            )
            connection.commit()
        return stored

    @classmethod
    def review_key_for(cls, request: GenerateRequest) -> str:
        # Review knowledge follows the requirement/testing mode across provider changes.
        return cls.key_for(
            request.model_copy(update={"llm_model": LlmModel.AUTO_FALLBACK}),
            include_standards=False,
        )

    @staticmethod
    def review_targets(suite: TestSuite, comments: str) -> set[str]:
        named = set(re.findall(r"(?<![\w-])TC-[\w-]+", comments, re.IGNORECASE))
        known = {case.id.casefold() for case in suite.test_cases}
        if any(name.casefold() not in known for name in named):
            raise ValueError("Review names an unknown test ID. Use an ID from the current suite.")
        return {
            case.id
            for case in suite.test_cases
            if re.search(r"(?<![\w-])" + re.escape(case.id) + r"(?![\w-])", comments, re.IGNORECASE)
            or (case.title and case.title.casefold() in comments.casefold())
        }

    def latest_targeted_review(self, request: GenerateRequest) -> tuple[TestSuite, set[str]] | None:
        if not self.enabled or not self.path.exists():
            return None
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT suite_json, comments, test_case_id FROM review_feedback "
                "WHERE request_key = ? "
                "ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (self.review_key_for(request),),
            ).fetchone()
        if row is None:
            return None
        suite = TestSuite.model_validate_json(row[0])
        targets = {row[2]} if row[2] else self.review_targets(suite, row[1])
        return (suite, targets) if targets else None

    def save_review(
        self,
        request: GenerateRequest,
        suite: TestSuite,
        comments: str,
        test_case_id: str | None = None,
    ) -> str:
        if not self.enabled:
            raise ValueError("Knowledge storage is disabled. Enable it before saving reviews.")
        if test_case_id is not None:
            if test_case_id not in {case.id for case in suite.test_cases}:
                raise ValueError("Review names an unknown test ID.")
        else:
            self.review_targets(suite, comments)
        if len({case.id for case in suite.test_cases}) != len(suite.test_cases):
            raise ValueError("Test IDs must be unique before submitting a review.")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._restrict_permissions(self.path.parent, 0o700)
        key = self.review_key_for(request)
        suite_json = suite.model_dump_json()
        review_id = hashlib.sha256(
            json.dumps([key, suite_json, comments, test_case_id]).encode("utf-8")
        ).hexdigest()
        with closing(self._connect()) as connection:
            connection.execute(
                "INSERT INTO review_feedback "
                "(review_id, request_key, comments, suite_json, created_at, test_case_id) "
                "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(review_id) DO NOTHING",
                (review_id, key, comments, suite_json, self._now(), test_case_id),
            )
            connection.commit()
        return review_id

    def with_reviews(self, request: GenerateRequest) -> GenerateRequest:
        if not self.enabled or not self.path.exists():
            return request
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT comments, suite_json, review_id, test_case_id FROM review_feedback "
                "WHERE request_key = ? "
                "ORDER BY created_at DESC, rowid DESC LIMIT 10",
                (self.review_key_for(request),),
            ).fetchall()
        if not rows:
            return request
        previous = TestSuite.model_validate_json(rows[0][1])
        # Prioritize named cases and bound reference details to keep regeneration prompts usable.
        review_text = "\n".join(row[0] for row in rows).casefold()
        ordered = sorted(
            previous.test_cases, key=lambda case: case.id.casefold() not in review_text
        )
        cases = [
            {
                "id": case.id,
                "title": case.title[:300],
                "mode": case.execution_mode.value,
                "objective": case.objective[:500],
                "steps": [
                    {"action": step.action[:500], "expected_result": step.expected_result[:500]}
                    for step in case.steps[:10]
                ],
                "gherkin": (case.gherkin or "")[:2000],
            }
            for case in ordered[:30]
        ]
        bounded_cases = []
        remaining = 30_000
        for case in cases:
            size = len(json.dumps(case, ensure_ascii=False))
            if size <= remaining:
                bounded_cases.append(case)
                remaining -= size
        context = load_agent_section("knowledge", "Review feedback policy") + json.dumps(
            {
                "reviews": [
                    {"review_id": row[2], "comments": row[0], "test_case_id": row[3]}
                    for row in reversed(rows)
                ],
                "previous_case_index": bounded_cases,
                "previous_case_count": len(previous.test_cases),
            },
            ensure_ascii=False,
        )
        # Including feedback in the cache identity prevents returning the pre-review suite.
        return request.model_copy(
            update={"additional_context": request.additional_context + "\n\n" + context}
        )

    def count(self) -> int:
        if not self.enabled or not self.path.exists():
            return 0
        with closing(self._connect()) as connection:
            return int(connection.execute("SELECT COUNT(*) FROM test_suite_memory").fetchone()[0])

    def entries(self, limit: int = 100) -> list[dict[str, object]]:
        """Return bounded metadata for suites available in organizational memory."""
        if not self.enabled or not self.path.exists():
            return []
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT memory_key, suite_json, created_at, last_accessed_at, access_count "
                "FROM test_suite_memory ORDER BY last_accessed_at DESC LIMIT ?",
                (max(1, min(limit, 200)),),
            ).fetchall()
        entries: list[dict[str, object]] = []
        for key, suite_json, created_at, last_accessed_at, access_count in rows:
            suite = TestSuite.model_validate_json(suite_json)
            entries.append(
                {
                    "memory_key": key[:12],
                    "feature": suite.feature_name,
                    "cases": len(suite.test_cases),
                    "created_at": created_at,
                    "last_accessed_at": last_accessed_at,
                    "access_count": access_count,
                }
            )
        return entries

    def entry(self, identifier: str) -> dict[str, object] | None:
        """Return one stored suite, including its persisted request result."""
        if not self.enabled or not self.path.exists():
            return None
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT memory_key, suite_json, created_at, last_accessed_at, access_count "
                "FROM test_suite_memory WHERE memory_key = ? OR memory_key LIKE ? LIMIT 1",
                (identifier, identifier + "%"),
            ).fetchone()
        if row is None:
            return None
        suite = TestSuite.model_validate_json(row[1])
        return {
            "memory_key": row[0][:12],
            "feature": suite.feature_name,
            "created_at": row[2],
            "last_accessed_at": row[3],
            "access_count": row[4],
            "suite": suite.model_dump(mode="json"),
        }

    def recall_workflow(self, key: str) -> str | None:
        if not self.enabled or not self.path.exists():
            return None
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT artifact_json FROM workflow_memory WHERE memory_key = ?", (key,)
            ).fetchone()
        return str(row[0]) if row else None

    def workflow_counts(self) -> dict[str, int]:
        """Count stored stage batches separately from complete test suites."""
        counts = {"stories": 0, "scenarios": 0}
        if not self.enabled or not self.path.exists():
            return counts
        with closing(self._connect()) as connection:
            for (artifact,) in connection.execute("SELECT artifact_json FROM workflow_memory"):
                try:
                    value = json.loads(artifact)
                except (TypeError, ValueError):
                    continue
                if isinstance(value, dict):
                    for stage in counts:
                        if isinstance(value.get(stage), list):
                            counts[stage] += 1
        return counts

    def remember_workflow(self, key: str, artifact: str) -> None:
        if not self.enabled:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._restrict_permissions(self.path.parent, 0o700)
        with closing(self._connect()) as connection:
            connection.execute(
                "INSERT INTO workflow_memory (memory_key, artifact_json) VALUES (?, ?) "
                "ON CONFLICT(memory_key) DO UPDATE SET artifact_json = excluded.artifact_json",
                (key, artifact),
            )
            connection.commit()

    def _connect(self) -> sqlite3.Connection:
        connection = self.protection.connect(self.path)
        try:
            self._restrict_permissions(self.path, 0o600)
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA synchronous=NORMAL")
            connection.execute("PRAGMA busy_timeout=5000")
            connection.execute(
                "CREATE TABLE IF NOT EXISTS workflow_memory "
                "(memory_key TEXT PRIMARY KEY, artifact_json TEXT NOT NULL)"
            )
            connection.execute(
                """CREATE TABLE IF NOT EXISTS test_suite_memory (
                     memory_key TEXT PRIMARY KEY,
                     suite_json TEXT NOT NULL,
                     created_at TEXT NOT NULL,
                     last_accessed_at TEXT NOT NULL,
                     access_count INTEGER NOT NULL DEFAULT 0,
                     generation_policy_version INTEGER NOT NULL DEFAULT 0
                   )"""
            )
            connection.execute(
                """CREATE TABLE IF NOT EXISTS review_feedback (
                     review_id TEXT PRIMARY KEY,
                     request_key TEXT NOT NULL,
                     comments TEXT NOT NULL,
                     suite_json TEXT NOT NULL,
                     created_at TEXT NOT NULL
                   )"""
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS review_feedback_request ON review_feedback(request_key)"
            )
            review_columns = {
                row[1] for row in connection.execute("PRAGMA table_info(review_feedback)")
            }
            if "test_case_id" not in review_columns:
                connection.execute("ALTER TABLE review_feedback ADD COLUMN test_case_id TEXT")
            columns = {row[1] for row in connection.execute("PRAGMA table_info(test_suite_memory)")}
            if "generation_policy_version" not in columns:
                connection.execute("BEGIN IMMEDIATE")
                columns = {
                    row[1] for row in connection.execute("PRAGMA table_info(test_suite_memory)")
                }
                if "generation_policy_version" not in columns:
                    connection.execute(
                        "ALTER TABLE test_suite_memory ADD COLUMN "
                        "generation_policy_version INTEGER NOT NULL DEFAULT 0"
                    )
                connection.commit()
            self.protection.prepare(connection)
            return connection
        except BaseException:
            connection.abort()
            raise

    @staticmethod
    def _restrict_permissions(path: Path, mode: int) -> None:
        """Apply least-privilege modes where POSIX permissions are available."""
        try:
            os.chmod(path, mode)
        except OSError:
            pass

    @staticmethod
    def _now() -> str:
        return datetime.now(UTC).isoformat()
