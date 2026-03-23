import os
from pathlib import Path

import pulumi
import pulumi_digitalocean as digitalocean


config = pulumi.Config("ltp")
STACK = pulumi.get_stack()


def resolve_deploy_env() -> str:
    configured_env = config.get("environment")
    if configured_env:
        deploy_env = configured_env.strip().lower()
    else:
        deploy_env = STACK.strip().lower()

    if deploy_env not in {"stage", "prod"}:
        raise RuntimeError(
            "Set ltp:environment to either 'stage' or 'prod', or use a stack named 'stage' or 'prod'."
        )

    return deploy_env


ENV = resolve_deploy_env()
ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT_DIR / f"config-{ENV}"
RELEASE_DIR = ROOT_DIR / f"release-{ENV}"


def require_config(name: str) -> str:
    value = config.get(name)
    if value is None:
        raise RuntimeError(
            f"Missing required Pulumi config ltp:{name} for stack '{STACK}'. "
            f"Set it with: pulumi config set -s {STACK} ltp:{name} <value>"
        )
    return value


def require_int_config(name: str) -> int:
    value = require_config(name)
    try:
        return int(value)
    except ValueError as exc:
        raise RuntimeError(
            f"Pulumi config ltp:{name} for stack '{STACK}' must be an integer, got: {value}"
        ) from exc


REGION = require_config("region")
SIZE = require_config("size")
IMAGE = require_config("image")
SSH_KEY_NAME = require_config("sshKeyName")
SSH_PRIVATE_KEY_PATH = config.get("sshPrivateKeyPath")
DEFAULT_SSH_PRIVATE_KEY_PATH = Path.home() / ".ssh" / "id_ed25519"
VPC_UUID = require_config("vpcUuid")

EDGE_DROPLET_NAME = require_config("edgeDropletName")
DOMAIN_NAME = require_config("domainName")
RESERVED_IP = config.get("reservedIp")

BACKEND_DROPLET_NAME = require_config("backendDropletName")
BACKEND_BINARY_URL = config.get("backendBinaryUrl")
BACKEND_SERVICE_NAME = require_config("backendServiceName")
BACKEND_PORT = require_int_config("backendPort")
BACKEND_ROOT_DIR = "/root/backend"
BACKEND_LOCAL_BINARY_PATH = RELEASE_DIR / "backend" / "app"
BACKEND_START_COMMAND = require_config("backendStartCommand")
BACKEND_CONFIG_DIR = CONFIG_DIR / "backend"

FRONTEND_ROOT_DIR = "/root/frontend"
FRONTEND_SOURCE_PATH = RELEASE_DIR / "frontend"

ADDITIONAL_BACKEND_PRIVATE_IPS = [
    ip.strip()
    for ip in (config.get("additionalBackendPrivateIps") or "").split(",")
    if ip.strip()
]


def require_do_provider() -> tuple[digitalocean.Provider, pulumi.ResourceOptions, pulumi.InvokeOptions]:
    do_api_key = os.environ.get("DO_API_KEY") or os.environ.get("DIGITALOCEAN_TOKEN")
    if not do_api_key:
        raise RuntimeError("Set DO_API_KEY or DIGITALOCEAN_TOKEN before running pulumi.")

    provider = digitalocean.Provider("do-provider", token=do_api_key)
    return (
        provider,
        pulumi.ResourceOptions(provider=provider),
        pulumi.InvokeOptions(provider=provider),
    )


def lookup_ssh_key_id(invoke_opts: pulumi.InvokeOptions) -> str:
    return digitalocean.get_ssh_key(name=SSH_KEY_NAME, opts=invoke_opts).id


def load_ssh_private_key() -> str | None:
    if SSH_PRIVATE_KEY_PATH:
        return Path(SSH_PRIVATE_KEY_PATH).expanduser().read_text().strip()
    if DEFAULT_SSH_PRIVATE_KEY_PATH.exists():
        return DEFAULT_SSH_PRIVATE_KEY_PATH.read_text().strip()
    return None


def list_backend_config_files() -> list[Path]:
    if not BACKEND_CONFIG_DIR.exists():
        raise RuntimeError(f"Missing backend config directory: {BACKEND_CONFIG_DIR}")

    files = sorted(path for path in BACKEND_CONFIG_DIR.iterdir() if path.is_file())
    if not files:
        raise RuntimeError(f"No backend config files found in {BACKEND_CONFIG_DIR}")
    return files


def get_backend_local_binary_path() -> Path | None:
    if BACKEND_BINARY_URL:
        return None
    if not BACKEND_LOCAL_BINARY_PATH.exists():
        raise RuntimeError(
            "ltp:backendBinaryUrl is not set and local backend binary is missing: "
            f"{BACKEND_LOCAL_BINARY_PATH}"
        )
    return BACKEND_LOCAL_BINARY_PATH


def get_frontend_source_dir() -> Path:
    if not FRONTEND_SOURCE_PATH.exists():
        raise RuntimeError(f"Missing frontend source path: {FRONTEND_SOURCE_PATH}")

    source_dir = FRONTEND_SOURCE_PATH.resolve()
    if not source_dir.is_dir():
        raise RuntimeError(f"Frontend source path is not a directory: {source_dir}")
    if not (source_dir / "dist").is_dir():
        raise RuntimeError(f"Frontend release must contain a dist/ directory: {source_dir}")
    return source_dir


def render_swap_bootstrap(size: str = "4G") -> str:
    return f"""if [ ! -f /swapfile ]; then
  fallocate -l {size} /swapfile
  chmod 600 /swapfile
  mkswap /swapfile
fi
swapon /swapfile || true
grep -q '^/swapfile none swap sw 0 0$' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab"""
