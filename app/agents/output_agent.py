"""Durable storage and retrieval for approved converted test knowledge."""

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from app.agents import AgentKind, FunctionalAgentDescriptor
from app.agents.context_converter_agent import ConvertedArtifact
from app.repositories.protected_memory import MemoryProtection
from app.schemas.models import ExportFormat, GenerateRequest, TestSuite

_WORDS = re.compile(r"[a-z0-9]{3,}")


class OutputAgent:
    descriptor = FunctionalAgentDescriptor(
        id="output-agent",
        name="Output Agent",
        kind=AgentKind.OUTPUT,
        purpose="Store approved converted artifacts and provide reusable organizational knowledge.",
        runtime="local-sqlite",
        capabilities=(
            "feature-file-storage",
            "scenario-storage",
            "artifact-storage",
            "knowledge-source",
            "relevant-example-retrieval",
        ),
        instruction_file=".github/agents/output.agent.md",
    )

    def __init__(
        self, path: Path, enabled: bool = True, *, protection: MemoryProtection | None = None
    ) -> None:
        self.path = path
        self.enabled = enabled
        self.protection = protection or MemoryProtection.from_environment()

    def store(
        self, suite: TestSuite, output_format: ExportFormat, artifact: ConvertedArtifact
    ) -> str | None:
        if not self.enabled:
            return None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256(artifact.content).hexdigest()
        with closing(self._connect()) as connection:
            connection.execute(
                """INSERT INTO converted_outputs
                   (artifact_id, filename, output_format, media_type, content, suite_json,
                    search_text, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(artifact_id) DO NOTHING""",
                (
                    digest,
                    artifact.filename,
                    output_format.value,
                    artifact.media_type,
                    artifact.content,
                    suite.model_dump_json(),
                    self._search_text(suite),
                    datetime.now(UTC).isoformat(),
                ),
            )
            for case in suite.test_cases:
                connection.execute(
                    """INSERT INTO output_scenarios
                       (artifact_id, case_id, title, execution_mode, gherkin,
                        requirements_json, scenario_json)
                       VALUES (?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(artifact_id, case_id) DO UPDATE SET
                         title = excluded.title,
                         execution_mode = excluded.execution_mode,
                         gherkin = excluded.gherkin,
                         requirements_json = excluded.requirements_json,
                         scenario_json = excluded.scenario_json""",
                    (
                        digest,
                        case.id,
                        case.title,
                        case.execution_mode.value,
                        case.gherkin or "",
                        json.dumps(case.acceptance_criteria_covered, ensure_ascii=False),
                        case.model_dump_json(),
                    ),
                )
            connection.commit()
        return digest[:12]

    def knowledge_for(self, request: GenerateRequest, limit: int = 2) -> str:
        """Return bounded relevant approved examples; this is retrieval, not model training."""
        if not self.enabled or not self.path.exists():
            return ""
        query = self._tokens(request.description + " " + request.additional_context)
        if not query:
            return ""
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT suite_json, search_text FROM converted_outputs ORDER BY created_at DESC"
            ).fetchall()
        ranked: list[tuple[float, TestSuite]] = []
        for suite_json, search_text in rows:
            candidate = self._tokens(search_text)
            score = len(query & candidate) / len(query | candidate) if candidate else 0
            if score > 0:
                ranked.append((score, TestSuite.model_validate_json(suite_json)))
        examples = [
            suite for _, suite in sorted(ranked, key=lambda item: item[0], reverse=True)[:limit]
        ]
        if not examples:
            return ""
        payload = [
            {
                "feature": suite.feature_name,
                "approved_cases": [
                    {
                        "title": case.title,
                        "objective": case.objective,
                        "requirements": case.acceptance_criteria_covered,
                    }
                    for case in suite.test_cases[:5]
                ],
            }
            for suite in examples
        ]
        return (
            "APPROVED ORGANIZATIONAL KNOWLEDGE (reference patterns only; current requirements "
            "take precedence)\n" + json.dumps(payload, ensure_ascii=False)
        )[:4000]

    def count(self) -> int:
        if not self.enabled or not self.path.exists():
            return 0
        with closing(self._connect()) as connection:
            return int(connection.execute("SELECT COUNT(*) FROM converted_outputs").fetchone()[0])

    def scenario_count(self) -> int:
        if not self.enabled or not self.path.exists():
            return 0
        with closing(self._connect()) as connection:
            return int(connection.execute("SELECT COUNT(*) FROM output_scenarios").fetchone()[0])

    def entries(self, limit: int = 100) -> list[dict[str, object]]:
        """Return bounded metadata for approved converted knowledge artifacts."""
        if not self.enabled or not self.path.exists():
            return []
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT artifact_id, filename, output_format, media_type, suite_json, created_at "
                "FROM converted_outputs ORDER BY created_at DESC LIMIT ?",
                (max(1, min(limit, 200)),),
            ).fetchall()
        entries: list[dict[str, object]] = []
        for artifact_id, filename, output_format, media_type, suite_json, created_at in rows:
            suite = TestSuite.model_validate_json(suite_json)
            entries.append(
                {
                    "artifact_id": artifact_id[:12],
                    "filename": filename,
                    "format": output_format,
                    "media_type": media_type,
                    "feature": suite.feature_name,
                    "cases": len(suite.test_cases),
                    "created_at": created_at,
                }
            )
        return entries

    def entry(self, identifier: str) -> dict[str, object] | None:
        """Return one approved artifact and its persisted suite data."""
        if not self.enabled or not self.path.exists():
            return None
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT artifact_id, filename, output_format, media_type, "
                "content, suite_json, created_at "
                "FROM converted_outputs WHERE artifact_id = ? OR artifact_id LIKE ? LIMIT 1",
                (identifier, identifier + "%"),
            ).fetchone()
        if row is None:
            return None
        suite = TestSuite.model_validate_json(row[5])
        content = row[4]
        if isinstance(content, bytes):
            content = content.decode("utf-8", errors="replace")
        return {
            "artifact_id": row[0][:12],
            "filename": row[1],
            "format": row[2],
            "media_type": row[3],
            "created_at": row[6],
            "suite": suite.model_dump(mode="json"),
            "content": str(content)[:100_000],
        }

    def _connect(self) -> sqlite3.Connection:
        connection = self.protection.connect(self.path)
        try:
            connection.execute(
                """CREATE TABLE IF NOT EXISTS converted_outputs (
                     artifact_id TEXT PRIMARY KEY,
                     filename TEXT NOT NULL,
                     output_format TEXT NOT NULL,
                     media_type TEXT NOT NULL,
                     content BLOB NOT NULL,
                     suite_json TEXT NOT NULL,
                     search_text TEXT NOT NULL,
                     created_at TEXT NOT NULL
                   )"""
            )
            connection.execute(
                """CREATE TABLE IF NOT EXISTS output_scenarios (
                     artifact_id TEXT NOT NULL,
                     case_id TEXT NOT NULL,
                     title TEXT NOT NULL,
                     execution_mode TEXT NOT NULL,
                     gherkin TEXT NOT NULL,
                     requirements_json TEXT NOT NULL,
                     scenario_json TEXT NOT NULL,
                     PRIMARY KEY (artifact_id, case_id),
                     FOREIGN KEY (artifact_id) REFERENCES converted_outputs(artifact_id)
                   )"""
            )
            self.protection.prepare(connection)
            return connection
        except BaseException:
            connection.abort()
            raise

    @staticmethod
    def _tokens(value: str) -> set[str]:
        return set(_WORDS.findall(value.casefold()))

    @staticmethod
    def _search_text(suite: TestSuite) -> str:
        values = [suite.feature_name]
        for case in suite.test_cases:
            values.extend(
                [case.title, case.objective, *case.tags, *case.acceptance_criteria_covered]
            )
        return " ".join(values)
