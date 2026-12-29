"""Tests for the Home Assistant add-on entrypoint helpers."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path


RUN_SCRIPT = Path(__file__).parents[1] / "addon" / "labtether" / "run.sh"
RUN_HELPERS = RUN_SCRIPT.parent / "lib"


def entrypoint_source():
    return RUN_SCRIPT.read_text() + "\n".join(p.read_text() for p in sorted(RUN_HELPERS.glob("*.sh")))


ADDON_CONFIG = Path(__file__).parents[1] / "addon" / "labtether" / "config.json"
DOCKERFILE = Path(__file__).parents[1] / "addon" / "labtether" / "Dockerfile"
CI_WORKFLOWS = tuple((Path(__file__).parents[1] / ".github" / "workflows").glob("*.yml"))
DEV_REQUIREMENTS = Path(__file__).parents[1] / "requirements-dev.txt"
TLS_CONNECTOR_SCRIPT = Path(__file__).parent / "verify_ha_cross_tls_connector.sh"


def test_run_script_has_valid_bash_syntax():
    for script in (RUN_SCRIPT, *RUN_HELPERS.glob("*.sh")):
        subprocess.run(["bash", "-n", script], check=True)


def test_hub_drops_to_dedicated_nonroot_user_with_scoped_writable_paths():
    run_script = entrypoint_source()
    dockerfile = DOCKERFILE.read_text()

    assert "useradd --system --uid 10001 --gid 10001" in dockerfile
    assert 'exec setpriv --reuid="${hub_uid}" --regid="${hub_gid}" --clear-groups -- /usr/local/bin/labtether-hub-rs' in run_script
    assert "chown root:root /data" in run_script
    assert "chmod 0711 /data" in run_script
    assert 'chown -RhP postgres:postgres "${pgdata}"' in run_script
    assert 'readonly ROOT_STATE_DIR="/data/labtether-addon-root"' in run_script
    assert 'chown -RhP root:root "${path}"' in run_script
    for path in ("/data/certs", "/data/agent-release", "/data/backups", "/run/labtether", "/ca"):
        assert path in run_script


def test_root_bootstrap_never_sources_hub_writable_state():
    """Legacy shell state may run only after dropping to the Hub user."""
    run_script = entrypoint_source()

    assert 'readonly STATE_JSON_FILE="${ROOT_STATE_DIR}/runtime.json"' in run_script
    assert 'setpriv --reuid="${hub_uid}" --regid="${hub_gid}" --clear-groups --' in run_script
    assert 'source "$1"' in run_script
    assert 'source "${LEGACY_STATE_ENV_FILE}"' not in run_script
    assert 'source "${STATE_JSON_FILE}"' not in run_script
    assert "state_json_is_valid" in run_script
    assert "logs never show secret values" in run_script


def test_container_build_inputs_are_digest_pinned_and_validated():
    dockerfile = DOCKERFILE.read_text()
    base_arg_pattern = re.compile(r"^ARG BUILD_FROM=.+-base-debian:trixie@sha256:[0-9a-f]{64}$", re.MULTILINE)

    assert len(base_arg_pattern.findall(dockerfile)) == 1
    assert re.search(r"^ARG HUB_IMAGE=scratch$", dockerfile, re.MULTILINE)
    assert "intentionally non-runnable sentinel" in dockerfile
    assert "AS reference-validator" in dockerfile
    assert "COPY --from=reference-validator /immutable-inputs-verified" in dockerfile
    assert "/usr/local/bin/labtether-hub-rs" in dockerfile
    assert "/app/console" not in dockerfile


def test_ci_actions_and_python_test_dependencies_are_immutable():
    action_pattern = re.compile(r"^\s*uses:\s*[^\s]+@([^\s#]+)", re.MULTILINE)
    for workflow in CI_WORKFLOWS:
        refs = action_pattern.findall(workflow.read_text())
        assert refs, f"expected actions in {workflow}"
        assert all(re.fullmatch(r"[0-9a-f]{40}", ref) for ref in refs)

    requirements = DEV_REQUIREMENTS.read_text()
    assert "--hash=sha256:" in requirements
    assert "homeassistant==" not in requirements
    for line in DEV_REQUIREMENTS.with_suffix(".in").read_text().splitlines():
        requirement = line.strip()
        if not requirement or requirement.startswith("#"):
            continue
        assert re.fullmatch(r"[\w.-]+==[\w.+-]+", requirement)
        assert re.search(rf"^{re.escape(requirement)}(?:\s|$)", requirements, re.MULTILINE)


def test_blank_admin_password_never_generates_a_password():
    run_script = entrypoint_source()

    assert 'require_or_generate "LABTETHER_ADMIN_PASSWORD"' not in run_script
    assert 'LABTETHER_ADMIN_PASSWORD="${ADMIN_PASSWORD_OPT:-${PROCESS_ADMIN_PASSWORD}}"' in run_script
    assert 'persist_state_value "LABTETHER_ADMIN_PASSWORD"' not in run_script


def test_addon_publishes_v3_port_8443_and_dynamic_webui_protocol():
    """Open Web UI must open https:// when TLS is on and http:// when TLS is off."""
    config = json.loads(ADDON_CONFIG.read_text())
    run_script = RUN_SCRIPT.read_text()

    assert config["ingress"] is False
    assert config["webui"] == "[PROTO:tls]://[HOST]:[PORT:8443]/"
    assert config["options"]["tls"] is True
    assert config["schema"]["tls"] == "bool"
    assert "tls_mode" not in config["options"]
    assert "tls_mode" not in config["schema"]
    assert config["ports"] == {"8443/tcp": 8443}
    assert "export LABTETHER_HTTP_PORT=8443" in run_script
    assert "export LABTETHER_HTTPS_PORT=8443" in run_script
    assert 'read_option_string "tls_mode"' in run_script

    # Match Home Assistant Supervisor's RE_WEBUI expansion directly.
    supervisor_re = re.compile(
        r"^(?:(?P<s_prefix>https?)|\[PROTO:(?P<t_proto>\w+)\])"
        r":\/\/\[HOST\]:\[PORT:(?P<t_port>\d+)\](?P<s_suffix>.*)$"
    )
    match = supervisor_re.match(config["webui"])
    assert match is not None
    proto_opt = match.group("t_proto")
    port = config["ports"][f"{match.group('t_port')}/tcp"]
    assert proto_opt in config["options"]
    for tls_enabled, expected_scheme in ((True, "https"), (False, "http")):
        proto = "https" if tls_enabled else "http"
        assert f"{proto}://[HOST]:{port}{match.group('s_suffix')}" == f"{expected_scheme}://[HOST]:8443/"


def test_addon_bundles_pg16_pg18_and_pg19_for_safe_inplace_upgrade():
    dockerfile = DOCKERFILE.read_text()
    run_script = RUN_SCRIPT.read_text()
    pg_helper = (RUN_HELPERS / "postgres.sh").read_text()
    migrate_helper = (RUN_HELPERS / "migrate-v2.sh").read_text()

    for pkg in (
        "postgresql-16=16.16-1.pgdg13+1",
        "postgresql-client-16=16.16-1.pgdg13+1",
        "postgresql-18=18.7-1.pgdg13+5",
        "postgresql-client-18=18.7-1.pgdg13+5",
        "postgresql-19=19.0-2.pgdg13+1",
        "postgresql-client-19=19.0-2.pgdg13+1",
    ):
        assert pkg in dockerfile
    assert "source /usr/local/lib/labtether-addon/postgres.sh" in run_script
    assert "source /usr/local/lib/labtether-addon/migrate-v2.sh" in run_script
    assert "/usr/lib/postgresql/16/bin" in pg_helper
    assert "/usr/lib/postgresql/18/bin" in pg_helper
    assert "/usr/lib/postgresql/19/bin" in pg_helper
    assert "check_upgrade_disk_headroom" in pg_helper
    assert "--no-data-checksums" in pg_helper
    assert "--data-checksums" in pg_helper
    assert "assert_safe_pg_dir" in pg_helper
    assert "unsupported local postgres major version" in pg_helper
    assert "labtether-hub-rs import-v2" in migrate_helper


def test_cross_tls_verifier_rejects_http_before_reading_tokens():
    """The credential recipient must be authenticated before secret reads."""
    result = subprocess.run(
        ["bash", TLS_CONNECTOR_SCRIPT],
        check=False,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "LABTETHER_QA_HUB_API_KEY_FILE": "/nonexistent/unused",
            "LABTETHER_QA_HUB_URL": "http://127.0.0.1:8080",
        },
    )

    assert result.returncode != 0
    assert "must use verified HTTPS" in result.stderr
