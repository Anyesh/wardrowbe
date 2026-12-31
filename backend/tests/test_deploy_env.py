import re
from pathlib import Path

import pytest
import yaml

from app.config import Settings

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_SERVICES = ("backend", "worker", "image-worker")
SETTINGS_KEYS = {name.upper() for name in Settings.model_fields}

# Read by docker-entrypoint.sh to remap appuser before the app starts, never by Settings.
ENTRYPOINT_KEYS = {"PUID", "PGID"}

# Boto3 reads these directly from the process environment.
AWS_CREDENTIAL_KEYS = {"AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"}
AWS_SDK_CONFIG_DEFAULTS = {
    "AWS_ENDPOINT_URL_S3": "",
    "AWS_REQUEST_CHECKSUM_CALCULATION": "when_supported",
    "AWS_RESPONSE_CHECKSUM_VALIDATION": "when_supported",
}
AWS_SDK_KEYS = AWS_CREDENTIAL_KEYS | AWS_SDK_CONFIG_DEFAULTS.keys()

# wardrobe-config is shared with the postgres and frontend Deployments, which read these.
K8S_NON_BACKEND_KEYS = {
    "POSTGRES_USER",
    "POSTGRES_DB",
    "NEXTAUTH_URL",
    "FORWARD_AUTH_LOGOUT_URL",
    "TINYAUTH_URL",
    "NODE_EXTRA_CA_CERTS",
}

DEPLOY_FILES = (
    "docker-compose.yml",
    "docker-compose.prod.yml",
    "docker-compose.dev.yml",
    *(f"k8s/{path.name}" for path in sorted((REPO_ROOT / "k8s").glob("*.yaml"))),
)


def _load_repo_yaml(relative_path):
    path = REPO_ROOT / relative_path
    if not path.exists():
        pytest.skip(f"{relative_path} is not available in this environment")
    return list(yaml.safe_load_all(path.read_text()))


@pytest.fixture(params=["docker-compose.yml", "docker-compose.prod.yml"])
def compose(request):
    (document,) = _load_repo_yaml(request.param)
    return document


def test_every_backend_service_merges_the_shared_env(compose):
    shared = compose["x-backend-env"]

    for name in BACKEND_SERVICES:
        env = compose["services"][name]["environment"]
        assert env.items() >= shared.items(), f"{name} must merge <<: *backend-env unchanged"


def test_background_removal_settings_are_shared_and_its_key_stays_on_the_image_worker(compose):
    shared = {"BG_REMOVAL_PROVIDER", "BG_REMOVAL_MODEL", "BG_REMOVAL_URL"}
    assert shared <= set(compose["x-backend-env"])

    for name in BACKEND_SERVICES:
        env = compose["services"][name]["environment"]
        assert ("BG_REMOVAL_API_KEY" in env) == (name == "image-worker"), name


def test_every_backend_service_can_reach_services_on_the_host(compose):
    # AI_BASE_URL and BG_REMOVAL_URL may point at host.docker.internal.
    for name in BACKEND_SERVICES:
        extra_hosts = compose["services"][name].get("extra_hosts", [])
        assert "host.docker.internal:host-gateway" in extra_hosts, name


def test_notification_settings_reach_the_worker(compose):
    worker_env = compose["services"]["worker"]["environment"]

    for key in ("APP_URL", "NTFY_SERVER", "NTFY_TOKEN", "SMTP_HOST"):
        assert key in worker_env


def test_every_compose_key_is_a_setting(compose):
    for name in BACKEND_SERVICES:
        keys = set(compose["services"][name]["environment"])
        unknown = keys - SETTINGS_KEYS - ENTRYPOINT_KEYS - AWS_SDK_KEYS
        assert not unknown, f"{name} passes unused environment keys: {sorted(unknown)}"


def test_s3_configuration_is_shared_by_the_backend_services(compose):
    env = compose["x-backend-env"]
    assert env["IMAGE_STORAGE_BACKEND"] == "${IMAGE_STORAGE_BACKEND:-local}"
    assert {"S3_BUCKET", "S3_REGION", "S3_PREFIX"} | AWS_SDK_KEYS <= env.keys()
    for key, default in AWS_SDK_CONFIG_DEFAULTS.items():
        assert env[key] == f"${{{key}:-{default}}}"
    assert AWS_SDK_KEYS.isdisjoint(compose["services"]["frontend"]["environment"])


def test_compose_leaves_ai_timeout_default_to_settings(compose):
    assert compose["x-backend-env"]["AI_TIMEOUT"] == "${AI_TIMEOUT:-}"


def test_compose_leaves_ai_ui_switch_to_follow_internal_ai(compose):
    assert compose["x-backend-env"]["AI_UI_ENABLED"] == "${AI_UI_ENABLED:-}"


USER_SERVICE_SWITCHES = ("USER_AI_ENDPOINTS_ENABLED", "USER_NOTIFICATION_CHANNELS_ENABLED")


@pytest.mark.parametrize("key", USER_SERVICE_SWITCHES)
def test_compose_passes_the_user_service_switches_on_by_default(compose, key):
    assert compose["x-backend-env"][key] == f"${{{key}:-true}}"


@pytest.mark.parametrize("key", USER_SERVICE_SWITCHES)
def test_k8s_has_the_user_service_switches_on_by_default(key):
    (configmap,) = _load_repo_yaml("k8s/configmap.yaml")
    assert configmap["data"][key] == "true"


def _k8s_container(filename):
    deployment = next(
        doc for doc in _load_repo_yaml(f"k8s/{filename}") if doc and doc["kind"] == "Deployment"
    )
    (container,) = deployment["spec"]["template"]["spec"]["containers"]
    return container


def test_k8s_backend_deployments_load_the_whole_configmap():
    for filename in ("backend.yaml", "worker.yaml", "image-worker.yaml"):
        container = _k8s_container(filename)
        assert {"configMapRef": {"name": "wardrobe-config"}} in container.get("envFrom", [])
        assert not any(
            "configMapKeyRef" in entry.get("valueFrom", {}) for entry in container["env"]
        ), f"{filename} must take ConfigMap keys through envFrom, not one key at a time"


def test_k8s_backend_deployments_share_secret_env():
    names = {
        filename: {entry["name"] for entry in _k8s_container(filename)["env"]}
        for filename in ("backend.yaml", "worker.yaml", "image-worker.yaml")
    }

    backend_only = {"OIDC_CLIENT_ID", "OIDC_CLIENT_SECRET", "FORWARD_AUTH_SECRET"}
    assert names["backend.yaml"] - backend_only == names["worker.yaml"]
    assert names["image-worker.yaml"] - {"BG_REMOVAL_API_KEY"} == names["worker.yaml"]


@pytest.mark.parametrize("filename", ["backend.yaml", "worker.yaml", "image-worker.yaml"])
def test_k8s_s3_credentials_use_optional_secret_keys(filename):
    env = {entry["name"]: entry for entry in _k8s_container(filename)["env"]}
    for name in AWS_CREDENTIAL_KEYS:
        assert env[name]["valueFrom"]["secretKeyRef"] == {
            "name": "wardrobe-secrets",
            "key": name.lower().replace("_", "-"),
            "optional": True,
        }

    frontend = _k8s_container("frontend.yaml")
    assert AWS_CREDENTIAL_KEYS.isdisjoint(entry["name"] for entry in frontend["env"])
    (configmap,) = _load_repo_yaml("k8s/configmap.yaml")
    assert AWS_CREDENTIAL_KEYS.isdisjoint(configmap["data"])


def test_every_k8s_configmap_key_is_read():
    (configmap,) = _load_repo_yaml("k8s/configmap.yaml")

    unknown = (
        set(configmap["data"])
        - SETTINGS_KEYS
        - ENTRYPOINT_KEYS
        - K8S_NON_BACKEND_KEYS
        - AWS_SDK_CONFIG_DEFAULTS.keys()
    )
    assert not unknown, f"wardrobe-config holds keys nothing reads: {sorted(unknown)}"


def test_k8s_s3_sdk_configuration_defaults():
    (configmap,) = _load_repo_yaml("k8s/configmap.yaml")
    assert AWS_SDK_CONFIG_DEFAULTS.items() <= configmap["data"].items()


def test_compose_gives_the_frontend_the_backends_forward_auth_secret(compose):
    # The frontend checks the proxy secret too, so both must read the same value.
    services = compose["services"]
    assert (
        services["frontend"]["environment"]["FORWARD_AUTH_SECRET"]
        == services["backend"]["environment"]["FORWARD_AUTH_SECRET"]
    )


def test_k8s_gives_the_frontend_the_backends_forward_auth_secret():
    def secret_ref(filename):
        (entry,) = (
            entry
            for entry in _k8s_container(filename)["env"]
            if entry["name"] == "FORWARD_AUTH_SECRET"
        )
        return entry["valueFrom"]["secretKeyRef"]

    assert secret_ref("frontend.yaml") == secret_ref("backend.yaml")


@pytest.mark.parametrize("relative_path", DEPLOY_FILES)
def test_no_deploy_file_turns_off_node_tls_verification(relative_path):
    path = REPO_ROOT / relative_path
    if not path.exists():
        pytest.skip(f"{relative_path} is not available in this environment")
    assert "NODE_TLS_REJECT_UNAUTHORIZED" not in path.read_text()


def test_compose_frontend_takes_extra_ca_certs_empty_by_default(compose):
    frontend_env = compose["services"]["frontend"]["environment"]
    assert frontend_env["NODE_EXTRA_CA_CERTS"] == "${NODE_EXTRA_CA_CERTS:-}"


def test_k8s_frontend_takes_extra_ca_certs_from_the_configmap():
    (configmap,) = _load_repo_yaml("k8s/configmap.yaml")
    env = {entry["name"]: entry for entry in _k8s_container("frontend.yaml")["env"]}

    assert configmap["data"]["NODE_EXTRA_CA_CERTS"] == ""
    assert env["NODE_EXTRA_CA_CERTS"]["valueFrom"]["configMapKeyRef"] == {
        "name": "wardrobe-config",
        "key": "NODE_EXTRA_CA_CERTS",
        "optional": True,
    }


@pytest.mark.parametrize("key", ["AI_VISION_ENABLED", "AI_TEXT_ENABLED", "AI_UI_ENABLED"])
def test_k8s_capability_switches_inherit_the_master_switch(key):
    (configmap,) = _load_repo_yaml("k8s/configmap.yaml")
    assert configmap["data"].get(key, "") == "", f"{key} must stay unset so it inherits"


def _frontend_oidc_keys_read_by_source():
    source_dirs = [REPO_ROOT / "frontend" / name for name in ("app", "lib")]
    if not all(path.is_dir() for path in source_dirs):
        pytest.skip("frontend sources are not available in this environment")
    return {
        key
        for directory in source_dirs
        for path in directory.rglob("*.ts*")
        for key in re.findall(r"process\.env\.(OIDC_[A-Z_]+)", path.read_text())
    }


def test_frontend_gets_every_oidc_key_it_reads_in_compose_and_k8s():
    expected = _frontend_oidc_keys_read_by_source()
    assert expected, "the frontend should read at least OIDC_ISSUER_URL"

    passed = {
        path: {
            key
            for key in _load_repo_yaml(path)[0]["services"]["frontend"]["environment"]
            if key.startswith("OIDC_")
        }
        for path in ("docker-compose.yml", "docker-compose.prod.yml")
    }
    passed["k8s/frontend.yaml"] = {
        entry["name"]
        for entry in _k8s_container("frontend.yaml")["env"]
        if entry["name"].startswith("OIDC_")
    }

    for path, keys in passed.items():
        assert keys == expected, f"{path} frontend OIDC env differs from what the frontend reads"
