import base64
import hashlib
import io
import tarfile
from pathlib import Path

import pulumi
import pulumi_digitalocean as digitalocean
from pulumi_command.remote import Command, CommandArgs, ConnectionArgs, CopyToRemote, CopyToRemoteArgs

from common import (
    BACKEND_BINARY_URL,
    BACKEND_DROPLET_NAME,
    BACKEND_PORT,
    BACKEND_ROOT_DIR,
    BACKEND_SERVICE_NAME,
    BACKEND_START_COMMAND,
    ENV,
    IMAGE,
    REGION,
    SIZE,
    VPC_UUID,
    get_backend_local_binary_path,
    list_backend_config_files,
    load_ssh_private_key,
    render_swap_bootstrap,
)


def render_backend_user_data() -> str:
    return f"""#!/bin/bash
set -euxo pipefail

export DEBIAN_FRONTEND=noninteractive

apt-get update
apt-get install -y ca-certificates curl python3
{render_swap_bootstrap()}
install -d -m 755 {BACKEND_ROOT_DIR}

cat <<'EOF' > /etc/default/{BACKEND_SERVICE_NAME}
PORT={BACKEND_PORT}
EOF

cat <<'EOF' > /etc/systemd/system/{BACKEND_SERVICE_NAME}.service
[Unit]
Description={BACKEND_SERVICE_NAME}
After=network.target network-online.target
Wants=network-online.target

[Service]
Type=simple
EnvironmentFile=/etc/default/{BACKEND_SERVICE_NAME}
EnvironmentFile=-{BACKEND_ROOT_DIR}/service.env
WorkingDirectory={BACKEND_ROOT_DIR}
ExecStart={BACKEND_START_COMMAND}
Restart=on-failure
RestartSec=2s

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable {BACKEND_SERVICE_NAME}
systemctl restart {BACKEND_SERVICE_NAME} || true
"""


def build_backend_config_archive_base64() -> str:
    files = list_backend_config_files()
    archive_buffer = io.BytesIO()
    with tarfile.open(fileobj=archive_buffer, mode="w:gz") as tar:
        for file_path in files:
            tar.add(file_path, arcname=file_path.name)
    return base64.b64encode(archive_buffer.getvalue()).decode("ascii")


def compute_backend_config_hash() -> str:
    digest = hashlib.sha256()
    for file_path in list_backend_config_files():
        digest.update(file_path.name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(file_path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def compute_file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def render_backend_sync_script() -> str:
    download_binary_block = ""
    if BACKEND_BINARY_URL:
        download_binary_block = f"""
curl -fsSL "{BACKEND_BINARY_URL}" -o {BACKEND_ROOT_DIR}/app
chmod 755 {BACKEND_ROOT_DIR}/app
"""

    return f"""bash -lc '
set -euxo pipefail
until [ -f /etc/systemd/system/{BACKEND_SERVICE_NAME}.service ]; do
  sleep 5
done
install -d -m 755 {BACKEND_ROOT_DIR}
find {BACKEND_ROOT_DIR} -mindepth 1 -maxdepth 1 -type f ! -name app -delete
tmp_archive="$(mktemp)"
base64 -d > "$tmp_archive"
tar -xzf "$tmp_archive" -C {BACKEND_ROOT_DIR}
rm -f "$tmp_archive"
{download_binary_block}
chmod 755 {BACKEND_ROOT_DIR}/app
if [ -x {BACKEND_ROOT_DIR}/app ]; then
  systemctl restart {BACKEND_SERVICE_NAME}
else
  systemctl stop {BACKEND_SERVICE_NAME} || true
fi
'"""


class BackendServer(pulumi.ComponentResource):
    def __init__(
        self,
        name: str,
        *,
        ssh_key_id: str,
        opts: pulumi.ResourceOptions | None = None,
    ) -> None:
        super().__init__("leaveThePod:infra:BackendServer", name, None, opts)

        child_opts = pulumi.ResourceOptions(parent=self).merge(opts)
        resource_prefix = f"leave-the-pod-{ENV}-backend"

        self.droplet = digitalocean.Droplet(
            f"{name}-droplet",
            name=BACKEND_DROPLET_NAME,
            region=REGION,
            size=SIZE,
            image=IMAGE,
            user_data=render_backend_user_data(),
            graceful_shutdown=True,
            monitoring=True,
            ipv6=True,
            ssh_keys=[str(ssh_key_id)],
            tags=[BACKEND_DROPLET_NAME, f"leave-the-pod-{ENV}", resource_prefix],
            vpc_uuid=VPC_UUID,
            opts=child_opts,
        )

        self.private_ip = self.droplet.ipv4_address_private
        self.public_ip = self.droplet.ipv4_address
        self.remote_path = BACKEND_ROOT_DIR

        private_key = load_ssh_private_key()
        connection_kwargs: dict[str, pulumi.Input[str]] = {
            "host": self.droplet.ipv4_address,
            "user": "root",
        }
        if private_key:
            connection_kwargs["private_key"] = pulumi.Output.secret(private_key)

        connection = ConnectionArgs(**connection_kwargs)
        backend_archive = build_backend_config_archive_base64()
        backend_config_hash = compute_backend_config_hash()
        local_binary_path = get_backend_local_binary_path()
        binary_trigger = BACKEND_BINARY_URL or ""

        binary_sync_dependencies: list[pulumi.Resource] = [self.droplet]
        if local_binary_path is not None:
            binary_trigger = compute_file_hash(local_binary_path)
            self.copy_backend_binary = CopyToRemote(
                f"{name}-copy-backend-binary",
                args=CopyToRemoteArgs(
                    connection=connection,
                    remote_path=f"{BACKEND_ROOT_DIR}/app",
                    source=pulumi.FileAsset(str(local_binary_path)),
                    triggers=[compute_file_hash(local_binary_path), self.droplet.ipv4_address],
                ),
                opts=pulumi.ResourceOptions(
                    parent=self,
                    depends_on=[self.droplet],
                ),
            )
            binary_sync_dependencies.append(self.copy_backend_binary)

        self.sync_backend_assets = Command(
            f"{name}-sync-backend-assets",
            args=CommandArgs(
                connection=connection,
                create=render_backend_sync_script(),
                update=render_backend_sync_script(),
                stdin=backend_archive,
                triggers=[backend_config_hash, binary_trigger],
            ),
            opts=pulumi.ResourceOptions(
                parent=self,
                depends_on=binary_sync_dependencies,
            ),
        )

        self.register_outputs(
            {
                "privateIp": self.private_ip,
                "publicIp": self.public_ip,
                "backendPath": self.remote_path,
            }
        )
