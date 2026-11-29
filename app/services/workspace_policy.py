"""Shared, reloadable project rules and generation standards."""

import json
import os
import re
import tempfile
from pathlib import Path

from pydantic import TypeAdapter

from app.core.config import Settings, get_settings
from app.schemas.models import BusinessRule, GenerateRequest

WORKSPACE = Path(__file__).resolve().parents[2] / "workspace"
RULES_PATH = WORKSPACE.parent / ".github" / "agents" / "business-rules.agent.md"
RULES_START = "<!-- shared-business-rules:start -->"
RULES_END = "<!-- shared-business-rules:end -->"


def _rule_document() -> tuple[str, str, str]:
    if RULES_PATH.stat().st_size > 200_000:
        raise ValueError("Shared business rules exceed 200 KB")
    content = RULES_PATH.read_text(encoding="utf-8")
    if content.count(RULES_START) != 1 or content.count(RULES_END) != 1:
        raise ValueError("Business Rules Agent must contain one shared-business-rules section")
    before, body = content.split(RULES_START)
    if RULES_END not in body:
        raise ValueError("Shared business rule section markers are out of order")
    body, after = body.split(RULES_END)
    return before, body, after


def standards(name: str) -> str:
    if name not in {"automation", "feature"}:
        raise ValueError("Unknown standards file")
    return (WORKSPACE / f"{name}-standards.md").read_text(encoding="utf-8")


def _profile_rules_path(settings: Settings | None) -> Path | None:
    if settings is None or settings.agent_profile == "auto-finance-quotation":
        return None
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", settings.agent_profile):
        raise ValueError("Invalid domain profile")
    return settings.user_database_path.parent / "profile-rules" / f"{settings.agent_profile}.json"


def load_business_rules(settings: Settings | None = None) -> list[BusinessRule]:
    path = _profile_rules_path(settings)
    if path is not None:
        return validate_rules(json.loads(path.read_text(encoding="utf-8"))) if path.exists() else []
    _, body, _ = _rule_document()
    entries: list[dict[str, str]] = []
    for line in body.strip("\n").splitlines():
        match = re.fullmatch(r"- (BR-[A-Za-z0-9_-]+): (.*)", line)
        if match:
            entries.append({"id": match[1], "description": match[2]})
        elif line.startswith("  ") and entries:
            entries[-1]["description"] += "\n" + line[2:]
        elif line.strip():
            raise ValueError("Shared rules must use '- BR-ID: description' Markdown bullets")
    return validate_rules(entries)


def validate_rules(value: object) -> list[BusinessRule]:
    rules = TypeAdapter(list[BusinessRule]).validate_python(value)
    if len(rules) > 100 or len({r.id for r in rules}) != len(rules):
        raise ValueError("Business rules must have unique IDs and contain at most 100 rules")
    return rules


def save_business_rules(rules: list[BusinessRule], settings: Settings | None = None) -> None:
    validate_rules(rules)
    path = _profile_rules_path(settings)
    if path is not None:
        content = json.dumps([rule.model_dump(mode="json") for rule in rules])
        path.parent.mkdir(parents=True, exist_ok=True)
        _write_rules(path, content)
        return
    before, _, after = _rule_document()
    bullets = []
    for rule in rules:
        description = rule.description.replace("\n", "\n  ")
        if RULES_START in description or RULES_END in description or "\r" in description:
            raise ValueError("Rule descriptions cannot contain section markers or carriage returns")
        bullets.append(f"- {rule.id}: {description}")
    content = before + RULES_START + "\n" + "\n".join(bullets) + "\n" + RULES_END + after
    _write_rules(RULES_PATH, content)


def _write_rules(path: Path, content: str) -> None:
    if len(content.encode("utf-8")) > 200_000:
        raise ValueError("Shared business rules exceed 200 KB")
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as stream:
        temporary = Path(stream.name)
        stream.write(content)
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def apply_rules(request: GenerateRequest, settings: Settings | None = None) -> GenerateRequest:
    settings = settings or get_settings()
    if (
        request.finance_product_id
        or request.finance_journey_ids
        or request.finance_calculation is not None
    ):
        from app.services.finance_domain import ground_request, load_domain_pack

        if not settings.auto_finance_domain_enabled:
            raise ValueError("Auto-finance domain pack is disabled")
        request = ground_request(request, load_domain_pack(settings.auto_finance_domain_path))
    rules = {rule.id: rule for rule in load_business_rules(settings)}
    # Existing API clients may still supply request-specific rules. Never override shared rules.
    for rule in request.business_rules:
        if rule.id in rules and rules[rule.id] != rule:
            raise ValueError(f"Rule {rule.id} conflicts with the shared business rules")
        rules[rule.id] = rule
    return request.model_copy(update={"business_rules": validate_rules(list(rules.values()))})


def without_tags(value: str) -> str:
    """Remove Gherkin tag lines while preserving doc-string payloads."""
    lines = []
    delimiter = None
    for line in value.splitlines():
        stripped = line.strip()
        if stripped.startswith(('"""', "```")):
            token = stripped[:3]
            delimiter = None if delimiter == token else token if delimiter is None else delimiter
        if delimiter is not None or not stripped.startswith("@"):
            lines.append(line)
    return "\n".join(lines)
