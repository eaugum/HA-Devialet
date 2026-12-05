"""Self-audit of quality_scale.yaml."""

from pathlib import Path

import pytest
import yaml

QUALITY_SCALE = (
    Path(__file__).parent.parent / "custom_components/devialet/quality_scale.yaml"
)

RULES = {
    "bronze": [
        "action-setup",
        "appropriate-polling",
        "brands",
        "common-modules",
        "config-flow",
        "config-flow-test-coverage",
        "dependency-transparency",
        "docs-actions",
        "docs-conditions",
        "docs-high-level-description",
        "docs-installation-instructions",
        "docs-removal-instructions",
        "docs-triggers",
        "entity-event-setup",
        "entity-unique-id",
        "has-entity-name",
        "runtime-data",
        "test-before-configure",
        "test-before-setup",
        "unique-config-entry",
    ],
    "silver": [
        "action-exceptions",
        "config-entry-unloading",
        "docs-configuration-parameters",
        "docs-installation-parameters",
        "entity-unavailable",
        "integration-owner",
        "log-when-unavailable",
        "parallel-updates",
        "reauthentication-flow",
        "test-coverage",
    ],
    "gold": [
        "devices",
        "diagnostics",
        "discovery",
        "discovery-update-info",
        "docs-data-update",
        "docs-examples",
        "docs-known-limitations",
        "docs-supported-devices",
        "docs-supported-functions",
        "docs-troubleshooting",
        "docs-use-cases",
        "dynamic-devices",
        "entity-category",
        "entity-device-class",
        "entity-disabled-by-default",
        "entity-translations",
        "exception-translations",
        "icon-translations",
        "reconfiguration-flow",
        "repair-issues",
        "stale-devices",
    ],
    "platinum": ["async-dependency", "inject-websession", "strict-typing"],
}


def _rules() -> dict:
    return yaml.safe_load(QUALITY_SCALE.read_text())["rules"]


def _status(value) -> str:
    return value if isinstance(value, str) else value["status"]


def test_every_rule_is_listed_once():
    expected = {rule for rules in RULES.values() for rule in rules}
    assert set(_rules()) == expected


def test_statuses_are_valid():
    for name, value in _rules().items():
        if isinstance(value, str):
            assert value in {"done", "todo"}, name
            continue
        assert value["status"] in {"done", "todo", "exempt"}, name
        if value["status"] == "exempt":
            assert value.get("comment"), name


@pytest.mark.xfail(strict=True, reason="until Task 6")
def test_gold_is_reached():
    rules = _rules()
    for tier in ("bronze", "silver", "gold"):
        for name in RULES[tier]:
            assert _status(rules[name]) in {"done", "exempt"}, name
