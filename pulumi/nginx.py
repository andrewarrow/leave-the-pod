from pathlib import Path
import hashlib
import io
import tarfile

import pulumi
import pulumi_digitalocean as digitalocean
from pulumi_command.remote import Command, CommandArgs, ConnectionArgs, CopyToRemote, CopyToRemoteArgs

from common import (
    DOMAIN_NAME,
    EDGE_DROPLET_NAME,
    ENV,
    FRONTEND_ROOT_DIR,
    IMAGE,
    REGION,
    RESERVED_IP,
    SIZE,
    VPC_UUID,
    get_frontend_source_dir,
    load_ssh_private_key,
    render_swap_bootstrap,
)


def render_nginx_bootstrap() -> str:
    return """#!/bin/bash
set -euxo pipefail

export DEBIAN_FRONTEND=noninteractive

apt-get update
apt-get install -y ca-certificates curl nginx
""" + render_swap_bootstrap() + """

install -d -m 755 /var/www/html
cat <<'EOF' > /var/www/html/index.html
<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8">
    <title>leave-the-pod</title>
  </head>
  <body>
    <h1>leave-the-pod</h1>
    <p>Replace release-*/frontend/dist with your built frontend.</p>
  </body>
</html>
EOF

rm -f /etc/nginx/sites-enabled/default
systemctl enable nginx
systemctl restart nginx
"""


def _frontend_tar_filter(tarinfo: tarfile.TarInfo) -> tarfile.TarInfo | None:
    path = Path(tarinfo.name)
    if not path.parts or path.parts[0] != "frontend":
        return tarinfo

    relative_parts = path.parts[1:]
    if not relative_parts:
        return tarinfo

    if relative_parts[0] in {".git", "node_modules"}:
        return None
    return tarinfo


def build_frontend_archive_file() -> tuple[Path, str]:
    source_dir = get_frontend_source_dir()
    archive_buffer = io.BytesIO()
    with tarfile.open(fileobj=archive_buffer, mode="w:gz", dereference=True) as tar:
        tar.add(source_dir, arcname="frontend", filter=_frontend_tar_filter)

    archive_bytes = archive_buffer.getvalue()
    archive_hash = hashlib.sha256(archive_bytes).hexdigest()
    artifact_dir = Path("/tmp/leave-the-pod-pulumi")
    artifact_dir.mkdir(parents=True, exist_ok=True)
    archive_path = artifact_dir / f"frontend-{archive_hash}.tar.gz"
    if not archive_path.exists():
        archive_path.write_bytes(archive_bytes)
    return archive_path, archive_hash


def render_nginx_site(
    domain_name: str,
    backend_ips: list[str],
    backend_port: int,
) -> str:
    upstream_servers = "\n".join(f"    server {backend_ip}:{backend_port};" for backend_ip in backend_ips)
    return f"""upstream backend_app {{
{upstream_servers}
    keepalive 32;
}}

server {{
    listen 80 default_server;
    listen [::]:80 default_server;
    server_name {domain_name};

    location /api/ {{
        proxy_pass http://backend_app;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Connection "";
    }}

    location / {{
        root /var/www/html;
        try_files $uri /index.html;
    }}
}}
"""


def render_site_install_script(remote_path: str) -> str:
    return f"""bash -lc '
set -euxo pipefail
until [ -x /usr/sbin/nginx ]; do
  sleep 5
done
install -d -m 755 /etc/nginx/sites-available /etc/nginx/sites-enabled
cat > {remote_path}
rm -f /etc/nginx/sites-enabled/default
ln -sf {remote_path} /etc/nginx/sites-enabled/{Path(remote_path).name}
nginx -t
systemctl reload nginx
'"""


def render_frontend_install_script() -> str:
    return f"""bash -lc '
set -euxo pipefail
rm -rf {FRONTEND_ROOT_DIR}
tar -xzf /root/frontend.tar.gz -C /root
test -d {FRONTEND_ROOT_DIR}/dist
rm -rf /var/www/html/*
cp -R {FRONTEND_ROOT_DIR}/dist/. /var/www/html/
'"""


class NginxEdge(pulumi.ComponentResource):
    def __init__(
        self,
        name: str,
        *,
        ssh_key_id: str,
        backend_ips: list[pulumi.Input[str]],
        backend_port: int,
        provider_opts: pulumi.ResourceOptions,
        opts: pulumi.ResourceOptions | None = None,
    ) -> None:
        super().__init__("leaveThePod:infra:NginxEdge", name, None, opts)

        child_opts = pulumi.ResourceOptions(parent=self).merge(provider_opts).merge(opts)
        resource_prefix = f"leave-the-pod-{ENV}-edge"

        self.droplet = digitalocean.Droplet(
            resource_prefix,
            name=EDGE_DROPLET_NAME,
            region=REGION,
            size=SIZE,
            image=IMAGE,
            user_data=render_nginx_bootstrap(),
            graceful_shutdown=True,
            monitoring=True,
            ipv6=True,
            ssh_keys=[str(ssh_key_id)],
            tags=[EDGE_DROPLET_NAME, f"leave-the-pod-{ENV}", resource_prefix],
            vpc_uuid=VPC_UUID,
            opts=child_opts,
        )

        self.reserved_ip_address = RESERVED_IP
        self.reserved_ip_assignment = None
        if self.reserved_ip_address:
            self.reserved_ip_assignment = digitalocean.ReservedIpAssignment(
                f"{resource_prefix}-ip-assign",
                ip_address=self.reserved_ip_address,
                droplet_id=self.droplet.id,
                opts=pulumi.ResourceOptions(
                    parent=self,
                    provider=provider_opts.provider,
                    depends_on=[self.droplet],
                ),
            )

        private_key = load_ssh_private_key()
        connection_kwargs: dict[str, pulumi.Input[str]] = {
            "host": self.droplet.ipv4_address,
            "user": "root",
        }
        if private_key:
            connection_kwargs["private_key"] = pulumi.Output.secret(private_key)

        connection = ConnectionArgs(**connection_kwargs)
        frontend_archive_path, frontend_archive_hash = build_frontend_archive_file()

        self.copy_frontend_archive = CopyToRemote(
            f"{resource_prefix}-copy-frontend-archive",
            args=CopyToRemoteArgs(
                connection=connection,
                remote_path="/root/frontend.tar.gz",
                source=pulumi.FileAsset(str(frontend_archive_path)),
                triggers=[frontend_archive_hash, self.droplet.ipv4_address],
            ),
            opts=pulumi.ResourceOptions(
                parent=self,
                depends_on=[self.droplet],
            ),
        )

        self.install_frontend = Command(
            f"{resource_prefix}-install-frontend",
            args=CommandArgs(
                connection=connection,
                create=render_frontend_install_script(),
                update=render_frontend_install_script(),
                triggers=[frontend_archive_hash, self.droplet.ipv4_address],
            ),
            opts=pulumi.ResourceOptions(
                parent=self,
                depends_on=[self.copy_frontend_archive],
            ),
        )

        remote_path = f"/etc/nginx/sites-available/leave-the-pod-{ENV}.conf"
        site_contents = pulumi.Output.all(*backend_ips).apply(
            lambda ips: render_nginx_site(
                domain_name=DOMAIN_NAME,
                backend_ips=[ip for ip in ips if ip],
                backend_port=backend_port,
            )
        )

        self.configure_proxy = Command(
            f"{resource_prefix}-configure-proxy",
            args=CommandArgs(
                connection=connection,
                create=render_site_install_script(remote_path),
                update=render_site_install_script(remote_path),
                stdin=site_contents,
                triggers=[*backend_ips, self.droplet.ipv4_address],
            ),
            opts=pulumi.ResourceOptions(
                parent=self,
                depends_on=[
                    resource
                    for resource in [
                        self.reserved_ip_assignment,
                        self.install_frontend,
                    ]
                    if resource is not None
                ],
            ),
        )

        self.public_ip = self.droplet.ipv4_address

        self.register_outputs(
            {
                "publicIp": self.public_ip,
                "reservedIpAddress": self.reserved_ip_address,
            }
        )
