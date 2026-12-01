import json
from pathlib import Path

import yaml

from app.repository import Repository


ROOT = Path(__file__).resolve().parents[1]


def test_compose_defines_separate_web_worker_and_shared_storage():
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))
    services = compose["services"]

    assert set(services) == {"postgres", "web", "worker", "migrate", "backup"}
    assert services["web"]["depends_on"]["postgres"]["condition"] == "service_healthy"
    assert services["worker"]["command"][:3] == ["python", "-m", "app.worker"]
    assert services["worker"]["depends_on"]["web"]["condition"] == "service_healthy"
    assert services["web"]["volumes"] == services["worker"]["volumes"]
    assert "studio-data" in compose["volumes"]
    assert "postgres-data" in compose["volumes"]
    assert "postgres-backups" in compose["volumes"]
    assert services["migrate"]["command"] == ["python", "-m", "app.migrations", "upgrade"]
    assert "pg_dump --format=custom" in services["backup"]["command"][-1]


def test_dockerfile_runs_as_non_root_with_healthcheck():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")

    assert "USER studio" in dockerfile
    assert "HEALTHCHECK" in dockerfile
    assert "/health/ready" in dockerfile
    assert "pip install '.[manim,observability]'" in dockerfile


def test_ci_runs_tests_audit_and_container_build():
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    jobs = workflow["jobs"]
    test_steps = "\n".join(str(step) for step in jobs["test"]["steps"])

    assert "pytest -q" in test_steps
    assert "pip-audit" in test_steps
    assert "docker/build-push-action" in str(jobs["container"])


def test_observability_templates_are_valid():
    prometheus = yaml.safe_load((ROOT / "deploy/observability/prometheus.yml").read_text())
    alerts = yaml.safe_load((ROOT / "deploy/observability/alerts.yml").read_text())
    dashboard = json.loads((ROOT / "deploy/observability/grafana-dashboard.json").read_text())

    assert prometheus["scrape_configs"][0]["static_configs"][0]["targets"] == ["web:8000"]
    assert len(alerts["groups"][0]["rules"]) >= 6
    assert dashboard["uid"] == "code-video-studio"
    assert len(dashboard["panels"]) >= 6


def test_schema_migration_ledger_is_idempotent(tmp_path):
    database = tmp_path / "migration.db"
    first = Repository(database).migration_status()
    second = Repository(database).migration_status()

    assert first["up_to_date"] is True
    assert first["current_version"] == Repository.SCHEMA_VERSION
    assert second["applied"] == first["applied"]
