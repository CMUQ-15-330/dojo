# Deployment

While we recommend using the [pwn.college](https://pwn.college) deployment, you can also run your own DOJO, for example to host the challenges for a course.

## How the Pieces Fit Together

The DOJO runs as **one privileged "outer" container** built from the [`Dockerfile`](../Dockerfile) at the root of this repository (published as `pwncollege/dojo`).
That container runs systemd, its own Docker daemon, and a `pwn.college` service that runs `docker compose up` on the repository's [`docker-compose.yml`](../docker-compose.yml).
The inner compose project starts the web app, PostgreSQL, Redis, nginx, sshd, the workspace builder, monitoring, and so on. Student challenge containers are started by that inner Docker daemon too.

```
host
└── dojo (privileged outer container: systemd + dockerd)
    ├── docker compose project from /opt/pwn.college/docker-compose.yml
    │   ├── nginx (80/443), sshd (22), site, db, cache, ...
    │   └── workspace-builder, homefs, dojofs, watchdog, ...
    └── user_<id> challenge containers
```

> **Important**
> Do **not** run `docker compose up` with the repository's `docker-compose.yml` directly on your host.
> It assumes the environment set up inside the outer container: `/data`, `/opt/pwn.college`, shared mounts, iptables rules and generated secrets.
> On the host, you only run the outer container. You can manage it with `docker run` or with your own small compose file (shown below).

The outer container needs two bind mounts:

| Container path     | What to mount                                                                                                              |
|--------------------|----------------------------------------------------------------------------------------------------------------------------|
| `/opt/pwn.college` | A checkout of this repository. The inner compose project builds and runs from it, so the checkout determines the version you run. |
| `/data`            | An empty directory for all persistent state (database, home directories, dojos, inner Docker images, config). Mount it as a **shared** mount. |

## Host Requirements

- Linux on x86_64 with Docker Engine and the Compose plugin (`curl -fsSL https://get.docker.com | sh` installs both).
- The `br_netfilter` kernel module loaded, and loaded again on every boot:
  ```sh
  sudo modprobe br_netfilter
  echo br_netfilter | sudo tee /etc/modules-load.d/dojo.conf
  ```
- Plenty of disk under the data directory. The inner Docker images, the Nix workspace (`/data/workspace`) and student home directories all live there. Home directories go in a sparse 256 GB btrfs image file (`/data/homes/btrfs.img`) unless `/data/homes` is already btrfs.
- Optional: `/dev/kvm`. You only need it for challenges marked `privileged: true`, which run in Kata VMs.
- For a public deployment: a DNS name for the dojo and a second one for workspaces, both pointing at the server, with ports 80 and 443 reachable from the internet so that Let's Encrypt certificates can be issued. If that is not possible, provide certificates of your own (see [DNS and HTTPS](#dns-and-https)).

## Setup with Docker Compose

Put the repository checkout and the data directory side by side, and keep your compose file **outside** the checkout.
Inside the container, `dojo compose` runs `docker compose` in `/opt/pwn.college`. A `compose.yaml` there would take precedence over the inner `docker-compose.yml` and break the dojo.

```
/srv/dojo/
├── compose.yaml   # the file below
├── dojo/          # git clone of this repository
└── data/          # created on first start
```

```sh
sudo mkdir -p /srv/dojo && cd /srv/dojo
sudo git clone https://github.com/pwncollege/dojo dojo
```

`/srv/dojo/compose.yaml`:

```yaml
services:
  dojo:
    image: pwncollege/dojo:latest
    # Or build the outer image from your checkout instead (slow: this compiles a kernel for Kata):
    # build: ./dojo
    container_name: dojo
    hostname: dojo
    privileged: true
    restart: unless-stopped
    stop_grace_period: 2m
    ports:
      - "22:22"
      - "80:80"
      - "443:443"
    environment:
      DOJO_HOST: dojo.example.edu
      WORKSPACE_HOST: workspace.dojo.example.edu
      DOJO_ENV: production
    volumes:
      - type: bind
        source: ./dojo
        target: /opt/pwn.college
      - type: bind
        source: ./data
        target: /data
        bind:
          create_host_path: true
          propagation: shared
```

Then start it and follow the first boot:

```sh
cd /srv/dojo
sudo docker compose up -d
sudo docker exec dojo dojo wait     # follows the logs until the dojo is up (or fails)
```

The first start takes a long time: it builds every inner image and the Nix-based workspace (`workspace-builder`).
Later starts reuse what is cached in `data/`.

Notes on this file:

- Keep `container_name: dojo`. The commands in this document, and the habits of everyone who has run a dojo, use `docker exec dojo ...`.
- Only publish 22, 80 and 443. The inner services also listen on other ports inside the outer container (Grafana on 3000 with anonymous admin access, cAdvisor on 8080, homefs on 4201). Do not use `network_mode: host` or publish those ports.
- Port 22 conflicts with the host's own sshd. Either move the host's sshd to another port, or publish `"2222:22"` and tell students to use `ssh -p 2222`.
- To try the dojo on your own machine first, drop the `environment` block. The dojo then serves `localhost.pwn.college` and `workspace.localhost.pwn.college` (both resolve to 127.0.0.1) in development mode. **Never expose development mode to a network**: it runs the Flask debugger with the PIN disabled, which lets anyone run code.

### The equivalent `docker run`

```sh
DOJO_PATH=/srv/dojo/dojo
DATA_PATH=/srv/dojo/data

docker run \
    --name dojo \
    --privileged \
    --restart unless-stopped \
    -e DOJO_HOST=dojo.example.edu \
    -e WORKSPACE_HOST=workspace.dojo.example.edu \
    -e DOJO_ENV=production \
    -v "${DOJO_PATH}:/opt/pwn.college" \
    -v "${DATA_PATH}:/data:shared" \
    -p 22:22 -p 80:80 -p 443:443 \
    -d \
    pwncollege/dojo
```

> **Warning**
> **(MacOS)**
>
> It's important to note that while the dojo is capable of operating on MacOS (either x86 or ARM), MacOS has inherent limitations when it comes to nested Linux mounts within a MacOS bind mount.
> This limitation specifically affects `data/docker`, which necessitates the use of OverlayFS mounts, preventing nested docker orchestration from functioning properly.
> In order to circumvent this issue, you must ensure that `data/docker` is not backed by a MacOS bind mount.
> This can be accomplished by replacing the bind mount with a docker volume for `data/docker`, which will use a native Linux mount:
> ```sh
> -v "dojo-data-docker:/data/docker"
> ```

## First Login

Browse to `https://$DOJO_HOST` (or `http://localhost.pwn.college` in development) and log in with username `admin` and password `admin`.

**Change this password right away**, from the settings page. If you are locked out, use `dojo flask`:

```sh
docker exec -it dojo dojo flask
>>> u = Users.query.filter_by(name="admin").first()
>>> u.password = "a long random password"
>>> db.session.commit()
```

## Production Settings

Configuration is read once, when the outer container starts, by [`dojo/dojo-init`](../dojo/dojo-init).
For each setting, the first value found wins:

1. an environment variable on the outer container (the `environment:` block, or `-e KEY=VALUE`),
2. the value already stored in `data/config.env`,
3. the default in `dojo-init`.

The result is written back to `data/config.env`, so it persists. Generated secrets (`SECRET_KEY`, `WORKSPACE_SECRET`, `DOJO_SSH_SERVICE_KEY`) are created on first start and kept there. Back up that file along with the rest of `data/`.
To change a setting, edit `compose.yaml` (or `data/config.env`) and recreate the container with `docker compose up -d --force-recreate`.

The settings that matter for a course:

| Setting | Default | Notes |
|---|---|---|
| `DOJO_ENV` | `development` | Set to `production` for anything reachable by others. This switches the web app from the Flask debug server to gunicorn and turns on HTTPS. |
| `DOJO_HOST` | `localhost.pwn.college` | The hostname students browse to and SSH to. |
| `WORKSPACE_HOST` | `workspace.$DOJO_HOST` | Serves workspaces (terminal, VS Code, desktop). It **must** be a different hostname from `DOJO_HOST`, because nginx routes on the hostname. |
| `MAIL_SERVER`, `MAIL_PORT`, `MAIL_USERNAME`, `MAIL_PASSWORD`, `MAIL_ADDRESS` | unset | SMTP settings for password-reset email. |
| `INTERNET_FOR_ALL` | `False` | Challenge containers can only reach the hosts in [`user_firewall.allowed`](../user_firewall.allowed), unless this is enabled. |
| `DB_PASS` | `ctfd` | The database is not reachable from outside the outer container, but you can still change it **before the first start**. Changing it afterwards does not change the existing PostgreSQL user's password. |
| `S3_BACKUP_BUCKET`, `BACKUP_AES_KEY_FILE`, `AWS_*` | unset | Encrypted off-site copies of the database backups. |

The full list of settings, with their defaults, is in [`dojo/dojo-init`](../dojo/dojo-init).

### DNS and HTTPS

In production, the inner nginx gets and renews Let's Encrypt certificates on its own, using the ACME HTTP-01 challenge. You don't need certbot or certificates of your own. For it to work:

- Create DNS records for `DOJO_HOST`, `WORKSPACE_HOST` and `future.$DOJO_HOST` (served by the newer frontend), all pointing at the server.
- Port 80 must be reachable from the internet. A server that is only reachable on a campus network or VPN will not get certificates.
- Certificate state is kept in `data/acme`.

#### Providing your own certificates

If the server can't use Let's Encrypt (for example, it is only reachable on a campus network), or you already have certificates from your institution, put them in `data/tls`.
nginx looks there each time it starts, separately for each of the three hostnames:

1. `data/tls/<hostname>/fullchain.pem` and `data/tls/<hostname>/privkey.pem`, a certificate for that hostname only;
2. otherwise `data/tls/fullchain.pem` and `data/tls/privkey.pem`, one certificate shared by every hostname (a wildcard, or one that lists all three names);
3. otherwise Let's Encrypt, as above.

For example, with one wildcard certificate for `*.dojo.example.edu` plus a separate one for the bare `dojo.example.edu`:

```
data/tls/fullchain.pem                    # *.dojo.example.edu (workspace and future)
data/tls/privkey.pem
data/tls/dojo.example.edu/fullchain.pem   # dojo.example.edu
data/tls/dojo.example.edu/privkey.pem
```

`fullchain.pem` is the server certificate followed by any intermediate certificates, in PEM format. `privkey.pem` is the unencrypted private key. Use regular files, not symlinks: certbot's `live/` directory holds symlinks into `archive/`, which do not resolve inside the container, so copy them with `cp -L`.
The nginx logs say which certificate each hostname got (`docker exec dojo dojo compose logs nginx | grep 'dojo:'`).

nginx reads the files only at startup. After you add, remove or renew a certificate, restart nginx:

```sh
docker exec dojo dojo compose restart nginx
```

On a workspace node, restart `nginx-workspace` instead.

## Operating the Dojo

Everything is managed through the `dojo` command inside the outer container:

```sh
docker exec dojo dojo logs                  # startup logs of the inner compose project
docker exec dojo dojo compose ps            # status of the inner services
docker exec dojo dojo compose logs -f site  # logs of the web app
docker exec dojo dojo compose restart site  # restart one inner service
docker exec -it dojo dojo db                # psql shell
docker exec -it dojo dojo flask             # Python shell in the web app's context
docker exec -it dojo dojo enter USERNAME    # shell in a student's running challenge container
docker exec dojo dojo backup                # database dump into data/backups/
docker exec dojo dojo help                  # everything else
```

The database is also dumped to `data/backups/` every hour by a timer inside the container.

### Reviewing terminal recordings

Every Terminal session is recorded by the termlog service, outside the student's container (see [architecture](architecture.md#http)).
Each session is an [asciinema v2](https://docs.asciinema.org/manual/asciicast/v2/) file at `/data/termlogs/user_<id>/<start time>_<container>_<port>.cast`.
While a session is open its file is plain `.cast`; when it ends, termlog gzips it to `.cast.gz`.
Any `.cast` left behind by a crash or restart is compressed when termlog next starts.
It holds the output, every input message with its timing, window resizes, and a header with the user ID, client IP and browser user agent.
The ttyd auth token is not recorded.
The files are readable only by root: on the host they are under `data/termlogs/`.

A per-user summary (session count, active time, input volume, the largest input bursts such as pastes, and user agents).
Pasted or injected text often arrives one character per input message, so input messages less than `--burst-gap` seconds apart (default 0.01, faster than anyone types) are joined into one burst, and bursts of at least `--big-input` characters (default 200) are counted as pastes.
The `fast%` column (`fast_input_share` in `--json`) is the share of input characters that arrived less than `--burst-gap` after the previous input message.
A person typing, even with ordinary one-message pastes, stays near 0%; a value near 100% means nearly all input, including short commands, was sent by a program typing into the terminal:

```sh
docker exec dojo docker exec termlog python3 /opt/termlog/summarize.py
docker exec dojo docker exec termlog python3 /opt/termlog/summarize.py --user 42 --big-input 100
docker exec dojo docker exec termlog python3 /opt/termlog/summarize.py --json
```

To replay a session, list a user's recordings, copy one out and play it with [asciinema](https://asciinema.org):

```sh
docker exec dojo docker exec termlog ls /data/termlogs/user_42
docker exec dojo docker exec termlog cat /data/termlogs/user_42/SESSION.cast.gz | gunzip > session.cast
asciinema play session.cast
```

asciinema cannot read `.cast.gz` directly; on the host (as root) pipe it in instead, e.g. `zcat data/termlogs/user_42/SESSION.cast.gz | asciinema play -i 1 -s 4 -` to cap idle time at one second and play at 4× speed.

Each session is JSON lines once decompressed, so `zgrep '"i"'` on a `.cast.gz` shows exactly what was typed or pasted.
If the terminal stops connecting for everyone, check `docker exec dojo dojo compose ps termlog`: termlog being down blocks the terminal on purpose.

## Hosting Your Course's Challenges

Once logged in, add a dojo by visiting `/dojos/create`.
A dojo is a git repository on GitHub with a `dojo.yml` that lists modules and challenges. Start from [the example dojo](https://github.com/pwncollege/example-dojo).
For a private repository, the create page gives you a public key. Add it to the repository as a read-only deploy key.

Things to know when writing a dojo for homework:

- **Set `image:` explicitly** in `dojo.yml` (for the whole dojo, a module, or a challenge), for example `image: pwncollege/challenge-simple`, or your own image on a public registry.
  Images named in `dojo.yml` are pulled automatically. If no image is set, the challenge uses `pwncollege/challenge-legacy`, which is *not* pulled for you, and challenges fail to start unless you provide that image yourself:
  ```sh
  docker exec dojo docker pull pwncollege/challenge-simple
  docker exec dojo docker tag pwncollege/challenge-simple pwncollege/challenge-legacy
  ```
- `visibility: {start: ..., stop: ...}` on a dojo, module or challenge controls when it appears, which is useful for releasing assignments.
- `access_code` gates starting a challenge (see [Challenge](./challenge.md#access-codes)).
- A `course.yml` next to `dojo.yml` (plus optional `students.yml`, `SYLLABUS.md` and `grade.py`) turns the dojo into a course with a student roster and a grades page under `/dojo/<id>/admin/grades`.
- After you push changes to the repository, update the dojo from its admin page. You can also add the update URL shown there to the repository as a GitHub webhook, so that every push updates the dojo.

What a challenge is, and how flags work, is described in [Challenge](./challenge.md).

## Updating

Pull the new code and recreate the outer container. This causes downtime while the inner images are rebuilt:

```sh
cd /srv/dojo
git -C dojo pull
docker compose pull        # or `docker compose build` if you build the outer image yourself
docker compose up -d --force-recreate
docker exec dojo dojo wait
```

Everything in `data/` (users, solves, dojos, home directories) is preserved.
Keep the outer image and the checkout at about the same version, because the image runs scripts from the mounted checkout.

Some changes _can_ be applied without a complete restart, however _this is not guaranteed_.
If you really know what you're doing (the changes that you're pulling in are just to `site/`), inside the `dojo` container you can do the following:

```sh
dojo update
```

Note that `dojo update` is not guaranteed to be successful and should only be used if you fully understand each commit/change that you are updating.

## Multi-node Deployment

Setting up a multi-node deployment allows you to scale your dojo infrastructure across multiple nodes, with a central "main" node and additional "workspace" nodes.

### Build The Image

Refer to the standard deployment instructions above for how to build the dojo image and configure the host environment.

### Set Up The Main Node

Run the main node container, which will act as the central management point:

```sh
DOJO_PATH="./dojo"
DATA_PATH="/tmp/dojo-data-main"

docker run \
    --name dojo-main \
    --privileged \
    -v "${DOJO_PATH}:/opt/pwn.college" \
    -v "${DATA_PATH}:/data" \
    -p 22:22 -p 80:80 -p 443:443 -p 51820:51820/udp \
    -d \
    pwncollege/dojo
```

Pay particular attention to the `DATA_PATH`, which must be unique for each node if you are running multiple nodes on the same host.
Additionally, unlike the standard deployment, the main node must have port `51820/udp` exposed (for WireGuard) if you are going to be deploying workspace nodes across multiple hosts.

Retrieve configuration data from the main node:

```sh
docker exec -it dojo-main bash
dojo node show | grep -oP 'WORKSPACE_KEY: \K[A-Za-z0-9+/]+={0,2}'  # This is the WORKSPACE_KEY
dojo node show | grep -oP 'WORKSPACE_SECRET:\s*\K[0-9a-fA-F]+'     # This is the WORKSPACE_SECRET
ip -4 addr show eth0 | grep -oP 'inet \K[0-9\.]+'                  # This may be the DOJO_HOST
```

The `WORKSPACE_KEY` will be necessary to authenticate workspace nodes with the main node.
The `WORKSPACE_SECRET` will be used to sign workspace urls for accessing a container.
If you already have a `DOJO_HOST` (for example, a publicly accessible IP address), you can use that; otherwise, if you're running multiple nodes on the same host, this IP address (assigned by Docker) will be the `DOJO_HOST`. However, in all cases the `WORKSPACE_HOST` **must be on a separate IP or domain/subdomain** due to NGINX routing.
The important detail is that the `DOJO_HOST` must be reachable by the workspace node.

### Set Up a Workspace Node

You may run a workspace node on the same host as the main node, or on a different host.
If you choose to run multiple nodes on the same host you will need a reverse proxy to route the domains (ex `example.com` `1.workspace.example.com`) to the correct containers.
If you do decide to run the workspace node on a different host, make sure to refer to the standard deployment instructions above for how to build the dojo image and configure the host environment.

In order to run a workspace node container, use the `WORKSPACE_KEY`, `WORKSPACE_SECRET`, and `DOJO_HOST` obtained from the main node; set a new unique `WORKSPACE_HOST`; and `WORKSPACE_NODE` id if you have multiple workspace nodes:

```sh
WORKSPACE_NODE=1     # The node id for this workspace node
WORKSPACE_KEY=...    # Replace with the WORKSPACE_KEY
WORKSPACE_SECRET=... # Replace with the WORKSPACE_SECRET
DOJO_HOST=...        # Replace with the DOJO_HOST
WORKSPACE_HOST=...   # Replace with a unique WORKSPACE_HOST

DOJO_PATH="./dojo"
DATA_PATH="/tmp/dojo-data-workspace"

docker run \
    --name dojo-workspace \
    --privileged \
    -e DOJO_HOST=$DOJO_HOST \
    -e WORKSPACE_HOST=$WORKSPACE_HOST \
    -e WORKSPACE_KEY=$WORKSPACE_KEY \
    -e WORKSPACE_SECRET=$WORKSPACE_SECRET \
    -e WORKSPACE_NODE=$WORKSPACE_NODE \
    -v "${DOJO_PATH}:/opt/pwn.college" \
    -v "${DATA_PATH}:/data" \
    -d \
    pwncollege/dojo
```

Again, pay particular attention to the `DATA_PATH`, which must be unique for each node if you are running multiple nodes on the same host.
In this case `WORKSPACE_NODE=1` indicates that this is a workspace node (the main node is always, and by default, `WORKSPACE_NODE=0`).
If you want to add multiple workspace nodes, you must increment this id for each additional workspace node.
Each workspace node must have a unique `WORKSPACE_NODE` value, and the values must be contiguous, starting from 1.

Retrieve the `NODE_KEY` for the workspace node:

```sh
docker exec -it dojo-workspace bash
dojo node show | grep -oP 'public key: \K[A-Za-z0-9+/]+={0,2}'  # This is the NODE_KEY
```

This `NODE_KEY` is needed in order to add the workspace node to the main node.

At this point, you can also double-check that the workspace node can reach the main node:

```sh
docker exec -it dojo-workspace bash
ping $DOJO_HOST
```

If this fails, you may need to review and adjust your network configuration.

### Add The Workspace Node To The Main Node

On the main node, add the workspace node using its `NODE_KEY` (and `WORKSPACE_NODE` id if you have multiple workspace nodes):

```sh
docker exec -it dojo-main bash
NODE_ID=1     # Replace with the node id
NODE_KEY=...  # The NODE_KEY for the workspace node
dojo node add $NODE_ID $NODE_KEY
dojo compose restart --no-deps site
```

After a short delay, you should be able to reach the workspace node from the main node:

```sh
docker exec -it dojo-main bash
NODE_ID=1     # Replace with the node id
ping 192.168.42.$(($NODE_ID + 1))
```

## Common DOJO Errors

### Non-readable build context

```
ERROR: failed to solve: error from sender: open docker: permission denied
```

Some directory in your git repo is not readable.
This can happen if you've used `$PWD/data` as your data volume (this is okay --- `data` is in the `.dockerignore`, so it is not accessed when building) and then moved your `data` dir to, e.g., `data.bak` (which would no longer match the `.dockerignore`, causing the docker daemon to try, and fail, to access it).


### Shared mount woes

In the docker-compose logs:

```
Error response from daemon: path /run/homefs is mounted on /run/homefs but it is not a shared mount
```

- Make sure your `/data` directory is a shared mount.
  If you are mounting it into the outer docker via `-v`, do:

  `-v /host/path:/data:shared`

- If the problem persists: rebuild the outer docker container

### Unreachable from some networks (10.0.0.0/8 overlap)

The dojo uses `10.0.0.0/8` for the network of student containers (`workspace_net`) inside the outer container.
If clients, your gateway, or your DNS server have addresses in `10.0.0.0/8` (common on campus networks), traffic to them from the outer container is routed into `workspace_net` instead of back out.
The symptoms are that the site times out from some networks only, or that the dojo cannot resolve names or reach the internet.

Add more specific routes for those addresses through the outer container's gateway (these do not survive a container restart):

```sh
GATEWAY=$(docker exec dojo ip route show default | awk '{print $3}')
docker exec dojo ip route add 10.1.0.0/16 via "$GATEWAY"   # replace with your campus or DNS subnet
```

### No HTTPS certificate

In production, nginx requests certificates from Let's Encrypt for `DOJO_HOST`, `WORKSPACE_HOST` and `future.$DOJO_HOST` on first use, unless you [provide your own](#providing-your-own-certificates).
If browsers get TLS errors, check that each name resolves to the server and that port 80 is reachable from the internet. If you provided certificates, check that each one covers its hostname, has not expired, and that nginx was restarted after you changed it. Then look at the nginx logs:

```sh
docker exec dojo dojo compose logs nginx
```

### `bind: address already in use` on port 22

The host's own sshd is already listening on port 22.
Publish the dojo's SSH on a different port (`"2222:22"`), or move the host's sshd.
