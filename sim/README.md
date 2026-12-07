# Simulated Raspberry Pis

Five Docker containers named `rpi1` … `rpi5`, each acting like a Raspberry Pi:
- Debian trixie (the base of Raspberry Pi OS), **arm64** emulated by qemu;
- user `pi` with passwordless sudo;
- SSH by key only. Every `~/.ssh/*.pub` on the host is accepted.

**Prerequisite for arm64:** qemu's binfmt entry needs the `C` flag, or `sudo` (any setuid program)
fails inside the Pis. Arch's `qemu-user-static-binfmt` registers it without; override it once:

```bash
sed 's/:FP$/:FPC/' /usr/lib/binfmt.d/qemu-aarch64-static.conf | sudo tee /etc/binfmt.d/qemu-aarch64-static.conf
echo -1 | sudo tee /proc/sys/fs/binfmt_misc/qemu-aarch64 && sudo systemctl restart systemd-binfmt
```

```bash
./sim up            # build, start, deploy the content
./sim ssh rpi3      # shell on rpi3
./sim down          # stop and remove them
```

`./sim help` lists every command.

## The NUC (`nuc`, simulates `mainserv`)

An x86_64 server alongside the Pis:
- Debian trixie amd64, user `admin` (passwordless sudo, in the `docker` group);
- **Docker** installed from Docker's own repository, with the compose and buildx plugins.

| | |
| --- | --- |
| SSH | `./sim ssh nuc` (`127.0.0.1:2210`) |
| IP | `172.24.0.10` |
| Name from the Pis | `nuc` or `mainserv` |

- **Docker-in-Docker**: the container runs privileged. Its `/var/lib/docker` lives in the
  `wirefly-sim-nuc-docker` volume, so images and swarm state survive `./sim reset nuc`.
  `docker volume rm wirefly-sim-nuc-docker` gives a truly fresh Docker.
- It has its own SSH key, authorized on the Pis: from the nuc, `ssh rpi3` logs in as `pi`.
  The key is generated once in `.keys/nuc/` (not committed) and kept across resets.
- The inner Docker uses `10.200.0.0/24` and `10.201.0.0/16` (`/etc/docker/daemon.json`): never
  `172.17/16`, which would hide the host's DNS from it.

## Changing what is on the machines

`content/` mirrors each Pi's filesystem from `/`:

| Folder | Goes to |
| --- | --- |
| `content/common/` | every Pi (e.g. `content/common/home/pi/app/` → `/home/pi/app/`) |
| `content/rpiX/` | rpiX only, copied after `common` (so it overrides it) |
| `hooks/after-deploy.sh` | runs as root on each Pi after every deploy, with `$PI` set to its name (see `.example`) |

```bash
./sim deploy             # push the content to all 5 (seconds, no restart)
./sim deploy rpi2 rpi4   # or only some of them
./sim reset              # start from a clean Pi, then deploy
./sim reset rpi3         # (deploy adds and overwrites files, it never deletes any)
```

After editing a `Dockerfile` or `entrypoint.sh` (e.g. packages every machine needs), run `./sim rebuild`: `reset` reuses the existing image.

## SSH

| From | How |
| --- | --- |
| the host | `127.0.0.1:2201` … `2205`, user `pi`: `./sim ssh rpi1`, or `ssh -F sim/ssh_config rpi1` |
| one Pi to another | by name: `ping rpi2` |
| the host, by IP | fixed addresses: rpiX = `172.24.0.1X` (rpi1 = 172.24.0.11 … rpi5 = 172.24.0.15) |

To `ping rpi1` from the host, add the names to `/etc/hosts` once:

```bash
printf '172.24.0.1%d rpi%d\n' 1 1 2 2 3 3 4 4 5 5 | sudo tee -a /etc/hosts
echo '172.24.0.10 nuc mainserv' | sudo tee -a /etc/hosts
```

For a plain `ssh rpi1` (also scp, rsync, Ansible), add this line at the **top** of `~/.ssh/config`:

```
Include ~/Projects/wirefly/sim/ssh_config
```

Host keys change with each reset, so host-key checking is off for these 5 hosts.

## Running a command on several Pis

```bash
./sim run "uname -m; uptime"          # all of them
./sim run "sudo systemctl ..." rpi1   # (no systemd: these are containers, run services in the foreground or via the hook)
```

For native speed, without arm64 emulation:

```bash
SIM_PLATFORM=linux/amd64 ./sim rebuild
```
