import pulumi

from backend import BackendServer
from common import (
    ADDITIONAL_BACKEND_PRIVATE_IPS,
    BACKEND_PORT,
    DOMAIN_NAME,
    lookup_ssh_key_id,
    require_do_provider,
)
from nginx import NginxEdge


_do_provider, provider_opts, invoke_opts = require_do_provider()
ssh_key_id = lookup_ssh_key_id(invoke_opts)

backend = BackendServer(
    "backend",
    ssh_key_id=ssh_key_id,
    opts=provider_opts,
)

nginx = NginxEdge(
    "edge",
    ssh_key_id=ssh_key_id,
    backend_ips=[backend.private_ip, *ADDITIONAL_BACKEND_PRIVATE_IPS],
    backend_port=BACKEND_PORT,
    provider_opts=provider_opts,
)

pulumi.export("backendPrivateIp", backend.private_ip)
pulumi.export("backendPublicIp", backend.public_ip)
pulumi.export("edgePublicIp", nginx.public_ip)
pulumi.export("reservedIpAddress", nginx.reserved_ip_address)
pulumi.export("httpUrl", f"http://{DOMAIN_NAME}/")
