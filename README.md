# leave-the-pod

Use tiny DigitalOcean VMs the way people often use pods: one service per machine, a small edge VM running `nginx`, and simple deploys driven by Pulumi.

## Layout

```text
leave-the-pod/
  config-stage/
    backend/
      service.env
  config-prod/
    backend/
      service.env
  release-stage/
    backend/
      app
    frontend/
      dist/
        index.html
  release-prod/
    backend/
      app
    frontend/
      dist/
        index.html
  pulumi/
    Pulumi.yaml
    Pulumi.stage.yaml
    Pulumi.prod.yaml
    __main__.py
    backend.py
    common.py
    nginx.py
```

`pulumi/common.py` reads from `../config-stage`, `../config-prod`, `../release-stage`, and `../release-prod`, so keep the repo structure intact.

## What this example does

- Creates one backend droplet.
- Creates one edge droplet with `nginx`.
- Adds a 4 GB swapfile on the tiny 1 GB machines.
- Uploads a backend executable from `release-<env>/backend/app`.
- Uploads backend config files from `config-<env>/backend/`.
- Uploads a static frontend from `release-<env>/frontend/dist/`.
- Configures `nginx` to serve the frontend and proxy `/api/` to the backend.
- Optionally adds a reserved IP and extra backend private IPs for upstream load balancing.

## Install

```bash
brew install pulumi/tap/pulumi
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install -r pulumi/requirements.txt
export DO_API_KEY=your_digitalocean_token
```

You can also use `DIGITALOCEAN_TOKEN` instead of `DO_API_KEY`.

## Configure

Edit the placeholder values in:

- `pulumi/Pulumi.stage.yaml`
- `pulumi/Pulumi.prod.yaml`

The important keys are:

- `ltp:region`
- `ltp:size`
- `ltp:image`
- `ltp:sshKeyName`
- `ltp:vpcUuid`
- `ltp:edgeDropletName`
- `ltp:domainName`
- `ltp:reservedIp` (optional)
- `ltp:backendDropletName`
- `ltp:backendServiceName`
- `ltp:backendPort`
- `ltp:backendStartCommand`
- `ltp:sshPrivateKeyPath` (optional)
- `ltp:backendBinaryUrl` (optional, use this instead of the local `release-<env>/backend/app`)
- `ltp:additionalBackendPrivateIps` (optional, comma-separated)

You can edit the YAML files directly or override values with `pulumi config set -s <stack> ...`.

## Replace the placeholders

Before a real deploy, replace these dummy assets:

- `config-stage/backend/service.env`
- `config-prod/backend/service.env`
- `release-stage/backend/app`
- `release-prod/backend/app`
- `release-stage/frontend/dist/*`
- `release-prod/frontend/dist/*`

The bundled backend `app` files are simple placeholder scripts so the example has something to upload. They are not your real service.

## Run

```bash
cd pulumi
pulumi stack select stage || pulumi stack init stage
pulumi up -s stage
```

For production:

```bash
cd pulumi
pulumi stack select prod || pulumi stack init prod
pulumi up -s prod
```

## Notes

- The default stack files use `s-1vcpu-1gb` and Ubuntu 24.04 x64.
- The edge droplet serves the frontend from `/var/www/html`.
- The edge droplet proxies `/api/` to the backend upstream pool.
- If you want more than one backend behind `nginx`, set `ltp:additionalBackendPrivateIps` with comma-separated private IPs.
- If you want Pulumi to download the backend artifact during deploy, set `ltp:backendBinaryUrl`.
