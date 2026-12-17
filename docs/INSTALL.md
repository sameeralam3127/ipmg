# Installing IPMG

**Contents**

[Requirements](#requirements-and-platform-support) ·
[Python 3.10 or newer](#python-310-or-newer) ·
[One-line installers](#one-line-installers) ·
[Verify before you run](#verify-before-you-run) ·
[Docker](#running-in-docker) ·
[pip](#installing-with-pip) ·
[What gets installed](#what-gets-installed) ·
[Tab completion](#tab-completion) ·
[ping](#the-one-thing-ipmg-needs-from-your-system) ·
[Verified environments](#verified-environments) ·
[Other ways](#other-ways-to-install) ·
[Upgrading from 3.x](#upgrading-from-3x)

---

## Requirements and platform support

IPMG does not craft packets. It runs your operating system's `ping` command
once per host, as a direct process call with no shell, and reads its output.
That means:

- **Python 3.10 or newer**, unless you use the one-line installers, which
  bring their own.
- **The system `ping` command.** macOS and Windows include it; minimal Linux
  and container images may not ([how to install it](#the-one-thing-ipmg-needs-from-your-system)).
- **No root or administrator rights.** IPMG has exactly the privileges your
  `ping` has: if `ping 8.8.8.8` works for your user, a scan works too. Port
  checks (`--scan-ports`) are ordinary TCP connections.

| Platform | What IPMG runs | Status |
| --- | --- | --- |
| Linux (iputils or busybox `ping`) | `ping -c COUNT -W SECONDS` | Supported. CI runs the tests and a scan on Ubuntu; see [verified environments](#verified-environments) |
| macOS | `ping -c COUNT -W MILLISECONDS`; `ping6` for IPv6 | Supported. CI runs the tests and a scan on macOS |
| Windows | `ping -n COUNT -w MILLISECONDS` | Supported. CI runs the tests and a scan of `127.0.0.1` on `windows-latest`; not yet verified against a real LAN |
| FreeBSD | `ping -c COUNT -W MILLISECONDS`; `ping6` for IPv6 | Probed in a FreeBSD VM in CI when the ping code changes |
| OpenBSD | `ping -c COUNT -w SECONDS`; `ping6` for IPv6 | Probed in an OpenBSD VM in CI when the ping code changes |
| NetBSD | `ping -c COUNT -w DEADLINE`; `ping6 -x MILLISECONDS` for IPv6 | Probed in a NetBSD VM in CI when the ping code changes |

`--discover ipv6` reads the neighbour table with `ip -6 neigh` on Linux (the
`iproute2` package), `ndp -an` on macOS, and `netsh` on Windows.

---

## Python 3.10 or newer

IPMG 4 needs Python 3.10 or newer. The one-line installers, Homebrew, and the
Docker image bring their own, so this only matters if you install with `pip`
or `uv`/`pipx` yourself. Some long-term-support systems still default to an
older Python:

| System | Default `python3` | What to do |
| --- | --- | --- |
| RHEL, Rocky, Alma, CentOS Stream 9 | 3.9 | `sudo dnf install -y python3.12`, then use `python3.12 -m venv` |
| RHEL, Rocky 8 | 3.6 | `sudo dnf install -y python3.11`, then use `python3.11 -m venv` |
| openSUSE Leap 15, SLES 15 | 3.6 | `sudo zypper install -y python311`, then use `python3.11 -m venv` |
| Ubuntu 20.04 | 3.8 | use the one-line installer or uv |
| Debian 11 | 3.9 | use the one-line installer or uv |

With an older Python, `pip install ipmg` does not fail: it quietly installs
3.2.0, the last release that supports it. Check with `ipmg --version`. uv picks
or downloads a suitable Python by itself when asked:

```bash
uv tool install --python ">=3.10" "ipmg[web]"
```

---

## One-line installers

**Linux and macOS — one command, works on every distribution:**

```bash
curl -sSL https://raw.githubusercontent.com/sameeralam3127/ipmg/main/install.sh | bash
```

It installs [uv](https://docs.astral.sh/uv/) (which brings its own Python, so
your system Python does not matter), then installs IPMG as an isolated tool.
Nothing is installed system-wide unless you run it as root.

On a minimal server or container image, add `--with-deps` and it will install
the handful of system packages it needs (`curl`, `tar`, `gzip`, `ping`) for you:

```bash
curl -sSL https://raw.githubusercontent.com/sameeralam3127/ipmg/main/install.sh | bash -s -- --with-deps
```

**macOS and Linux with Homebrew:**

```bash
brew install sameeralam3127/tap/ipmg
```

The formula lives in
[sameeralam3127/homebrew-tap](https://github.com/sameeralam3127/homebrew-tap)
and is updated with every release. Upgrade with `brew upgrade ipmg`, remove
with `brew uninstall ipmg`.

**Windows — one command in PowerShell:**

```powershell
irm https://raw.githubusercontent.com/sameeralam3127/ipmg/main/install.ps1 | iex
```

It works in Windows PowerShell 5.1 and PowerShell 7 and needs no
administrator rights: it installs uv if it is missing, installs IPMG, adds it
to your user `PATH`, and checks that `ipmg --version` runs. To pin a release,
replace `X.Y.Z` with a release number, 4.2.1 or newer (see
[releases](https://github.com/sameeralam3127/ipmg/releases)):

```powershell
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/sameeralam3127/ipmg/main/install.ps1))) -Version X.Y.Z
```

**Docker (amd64 and arm64):**

```bash
# IPMG Web: open the link the log prints
docker run -d --name ipmg -p 127.0.0.1:8080:8080 -v ipmg-data:/data sameeralam3127/ipmg
docker logs ipmg

# The CLI: give it arguments
docker run --rm sameeralam3127/ipmg --input 10.0.0.0/24
```

The same image is at `ghcr.io/sameeralam3127/ipmg`.

Then check it works, on any platform:

```bash
ipmg --version
```

## Verify before you run

Piping a script into a shell trusts whatever is at that URL right now. If you
would rather read the installer and check it first, use the copy attached to a
release. Every release (4.2.1 and newer) carries these files:

| File | What it is |
| --- | --- |
| `install.sh`, `install.ps1` | The installers, as they were at that release's tag |
| `ipmg-X.Y.Z-py3-none-any.whl`, `ipmg-X.Y.Z.tar.gz` | The wheel and the source distribution |
| `requirements-web.txt` | Every dependency of `ipmg[web]`, pinned to one version and its SHA256 hashes |
| `SHA256SUMS` | The SHA256 of every file above |

**Linux and macOS:**

```bash
VERSION=X.Y.Z   # a release from https://github.com/sameeralam3127/ipmg/releases
BASE=https://github.com/sameeralam3127/ipmg/releases/download/v$VERSION
curl -fsSLO $BASE/install.sh -O $BASE/SHA256SUMS

sha256sum -c SHA256SUMS --ignore-missing      # macOS: shasum -a 256 -c SHA256SUMS --ignore-missing
less install.sh                               # read it
bash install.sh --version $VERSION
```

**Windows (PowerShell):**

```powershell
$Version = 'X.Y.Z'
$Base = "https://github.com/sameeralam3127/ipmg/releases/download/v$Version"
Invoke-WebRequest "$Base/install.ps1" -OutFile install.ps1
Invoke-WebRequest "$Base/SHA256SUMS" -OutFile SHA256SUMS

# The line for install.ps1 must show the same hash as Get-FileHash.
Select-String 'install.ps1' SHA256SUMS
(Get-FileHash install.ps1 -Algorithm SHA256).Hash.ToLower()

Get-Content install.ps1   # read it
.\install.ps1 -Version $Version
```

If you have the [GitHub CLI](https://cli.github.com/), you can also check that
GitHub's own build produced a file, which a checksum fetched from the same
place cannot show:

```bash
gh attestation verify install.sh --repo sameeralam3127/ipmg
```

Each release's files are attested with GitHub artifact attestations, signed by
the release workflow (`.github/workflows/publish.yml`). The wheel and sdist
uploaded to PyPI carry [PEP 740](https://peps.python.org/pep-0740/) attestations
as well, made by PyPI trusted publishing; PyPI shows them on each file's page.

### What the installers check

Once running, `install.sh` and `install.ps1` fetch the release's `SHA256SUMS`
and then check every file against it before installing anything:

- **IPMG itself.** The wheel is downloaded from the release, not from PyPI,
  and installed only if its SHA256 is the one listed.
- **Its dependencies.** They are installed from `requirements-web.txt` with
  `--require-hashes`, at the exact versions and hashes of the release. uv's
  `tool install` does not check hashes, so the installer places the verified
  wheel with the pinned versions and then reinstalls every dependency with
  hashes enforced; if one does not match, IPMG is removed again.
- **uv**, when it is not installed already. The installers fetch one pinned
  uv version, and check it against a SHA256 written in the installer
  itself. They never fetch "the latest uv".

A file that does not match, a file `SHA256SUMS` does not list, or a release with
no `SHA256SUMS` stops the install with an error naming the file (and, for a
mismatch, both hashes). It never falls back to an unverified install. For that
reason the installers refuse releases before 4.2.1, which have no checksums:
install those with `uv tool install "ipmg[web]==X.Y.Z"`.

### What it cannot check

- **The one-liner trusts the repository.** `curl ... /main/install.sh | bash`
  runs whatever is on the `main` branch at that moment, over TLS. The checks
  above start only once that script is running. That is the reason for the
  steps above: a script from a tagged release, whose hash you compared, is
  the same file every time.
- **`SHA256SUMS` is not signed.** It arrives from the same release as the files
  it lists, so it catches a corrupt or mismatched download, not an attacker
  who can rewrite the whole release. For that, use `gh attestation verify`.
- **Python.** When no suitable Python is installed, uv downloads one and
  verifies it itself; IPMG does not check it further.

The installers install a wheel they downloaded to a temporary folder, so
`uv tool upgrade ipmg` has nothing to fetch afterwards. Upgrade by running the
installer again, as in [Upgrading from 3.x](#upgrading-from-3x).

---

## Running in Docker

The image is published to both Docker Hub (`sameeralam3127/ipmg`) and GitHub
Container Registry (`ghcr.io/sameeralam3127/ipmg`). They serve the same image,
with the same tags and digest; use whichever you prefer.

The image carries `ping`, runs as an unprivileged user (uid 10001), and keeps
everything a scan writes (reports and the history database) in `/data`. Mount
a volume there to keep it between runs:

```bash
docker run --rm -v ipmg-data:/data ghcr.io/sameeralam3127/ipmg --input 10.0.0.0/24 --compare
```

Ping needs no added capability: it uses the unprivileged ICMP sockets that
Docker and containerd enable by default, so it also works with
`--cap-drop ALL` and under Kubernetes' restricted pod security profile. To
scan your LAN rather than the container's network, add `--network host`
(Linux).

**IPMG Web is what the image runs when you give it no arguments.** Publish
port 8080 and read the link, with its access token, from the log:

```bash
docker run -d --name ipmg -p 127.0.0.1:8080:8080 -v ipmg-data:/data sameeralam3127/ipmg
docker logs ipmg    # Open  http://127.0.0.1:8080/#token=...  (on the port you published)
```

A new token is made each time the container starts. To keep the link the same,
pin one with `-e IPMG_WEB_TOKEN=<16 or more letters, digits, ., _, ~ or ->`.
If you publish a different host port (`-p 127.0.0.1:9000:8080`), use that port
in the link. Any argument replaces the default, so `--input ...` runs a scan and
`--help` prints the help, as before.

For a setup that survives restarts, use the [`compose.yaml`](https://github.com/sameeralam3127/ipmg/blob/main/compose.yaml)
in this repository. It publishes the port on the host's `127.0.0.1` only. Set a
fixed `IPMG_WEB_TOKEN` in `.env`, then:

```bash
docker compose up -d                                      # http://127.0.0.1:8080/#token=<your token>
docker compose run --rm scan --input 10.0.0.0/24          # CLI scans land in the same history
```

Publishing the port more widely (`8080:8080`) exposes IPMG Web on your
network over plain HTTP; put a reverse proxy with TLS in front first. Images
are tagged with the release version (`X.Y.Z`), the minor line (`X.Y`), and
`latest`.

## Installing with pip

`pip install ipmg` works inside a virtual environment, and inside one only.
On Ubuntu 23.04+, Debian 12+, Fedora 38+, and recent openSUSE, installing into
the system Python is blocked by the distribution itself:

```
error: externally-managed-environment
× This environment is externally managed
```

That is [PEP 668](https://peps.python.org/pep-0668/), and it is not an IPMG
bug — the distro is protecting its own Python. Any of these get you around it:

```bash
# 1. uv — no system Python needed at all (what the installer above uses)
uv tool install ipmg

# 2. pipx — the standard way to install Python applications
pipx install ipmg

# 3. a virtual environment you manage yourself
python3 -m venv ~/.venvs/ipmg
~/.venvs/ipmg/bin/pip install ipmg
~/.venvs/ipmg/bin/ipmg --version
```

Please do not reach for `--break-system-packages`. It does what it says.

## What gets installed

`pip install ipmg` is the lean core: scanning, every report format
(Excel included), history, change detection, notifications, and exit codes.
It is about 9 MB and 7 packages. IPMG Web, the browser UI with its REST API
and Prometheus `/metrics`, is the optional `web` extra, because its server
stack is most of the weight:

```bash
pip install "ipmg[web]"             # or: uv tool install "ipmg[web]", pipx install "ipmg[web]"
```

The one-line installers, Homebrew, and the Docker image install it with the
`web` extra already. Run `ipmg web` without it and IPMG tells you the command
that adds it.

SNMP polling (`--snmp`) needs nothing extra, except SNMPv3 encryption, which
needs the `cryptography` package from the `snmp` extra:

```bash
pip install "ipmg[web,snmp]"        # or: uv tool install --force --python ">=3.10" "ipmg[web,snmp]"
```

`ipmg[all]` installs every extra.

## Tab completion

`ipmg completion SHELL` prints a completion script for commands, flags, their
choices, and file names. It is generated from IPMG's own flag definitions, so
it never falls behind; run it again after an upgrade.

| Shell | Add this |
| --- | --- |
| bash | `eval "$(ipmg completion bash)"` in `~/.bashrc` (bash 3.2 and later; no bash-completion package needed) |
| zsh | `eval "$(ipmg completion zsh)"` in `~/.zshrc`, after `compinit`; or save it as `_ipmg` in a directory on your `$fpath` |
| fish | `ipmg completion fish > ~/.config/fish/completions/ipmg.fish` |
| PowerShell | `ipmg completion powershell \| Out-String \| Invoke-Expression` in your `$PROFILE` |

## The one thing IPMG needs from your system

IPMG probes hosts with your operating system's `ping` command, and minimal
Ubuntu, RHEL, SUSE, and container images ship without it. If a scan reports
`The system 'ping' command is not available`, install it:

| System | Command |
| --- | --- |
| Ubuntu, Debian | `sudo apt-get install -y iputils-ping` |
| RHEL, Rocky, Alma, Fedora | `sudo dnf install -y iputils` |
| openSUSE, SLES | `sudo zypper install -y iputils` |
| Arch | `sudo pacman -S iputils` |
| Alpine | `sudo apk add iputils` |
| macOS, Windows | already included |

You do **not** need root, administrator rights, or a raw-socket capability —
IPMG runs the same `ping` you would run by hand.

## Verified environments

The installer is tested in each of these whenever `install.sh` changes, and
weekly: a fresh install as root with `--with-deps`, then a scan
([workflow](https://github.com/sameeralam3127/ipmg/actions/workflows/install-sh.yml)).
macOS and Ubuntu are also tested as a normal user, as are a pinned
`--version` and an upgrade over an existing install.

| Environment | Notes |
| --- | --- |
| Ubuntu 22.04 / 24.04 | 24.04 blocks `pip install`; the installer is unaffected |
| Debian 12 | same PEP 668 situation as Ubuntu |
| RHEL 8 / RHEL 9 (UBI), Rocky 9 | RHEL 8's system Python is 3.6; uv supplies its own |
| Fedora 41 | |
| openSUSE Leap 15.6 | image has no Python at all; installer supplies everything |
| Alpine 3.20 | run the installer with `bash`, not `sh` |
| macOS | verified on Apple silicon |

Windows is not in that list because it cannot be tested in a container: it is
covered instead by the CI matrix, which runs the full test suite and a live
scan on `windows-latest` for every change.

Python 3.10 through 3.14 are supported, and CI runs the test suite against every
one of them.

---

## Other ways to install

**uv (isolated global install):**

```bash
uv tool install ipmg
```

**Pin a specific version** (4.2.1 or newer, the releases that publish
checksums; install older ones with `uv tool install "ipmg[web]==X.Y.Z"`):

```bash
curl -sSL https://raw.githubusercontent.com/sameeralam3127/ipmg/main/install.sh | bash -s -- --version X.Y.Z
```

**From source (development):**

```bash
git clone https://github.com/sameeralam3127/ipmg.git
cd ipmg
pip install -e ".[dev]"
```

**Upgrade or remove:**

```bash
uv tool upgrade ipmg        # if you installed with uv tool install
uv tool uninstall ipmg
```

If you installed with the one-line installer, upgrade by running it again: it
installs a downloaded wheel, so `uv tool upgrade` has nothing to fetch.

---

## Upgrading from 3.x

IPMG 4 opens what 3.x wrote. Your scan history (`~/.ipmg/dashboard.db`) is
upgraded in place the first time IPMG 4 opens it, `ipmg.toml` files keep
working, and every 3.x command, flag, report format, exit code, and `/api/v1`
endpoint behaves as before. The one hard requirement is
[Python 3.10 or newer](#python-310-or-newer); the one-line installers and
uv take care of it.

To keep a copy of the history from before the upgrade, see
[backups](TROUBLESHOOTING.md#back-up-before-upgrading).

```bash
# Re-running the installer upgrades in place (it asks uv for Python 3.10+):
curl -sSL https://raw.githubusercontent.com/sameeralam3127/ipmg/main/install.sh | bash

# Or by hand. --python matters: an upgrade otherwise keeps the Python the tool
# was installed with, and on 3.9 that means staying on IPMG 3.2.0.
uv tool install --force --python ">=3.10" "ipmg[web]"
pipx reinstall --python python3.12 ipmg
brew upgrade ipmg

ipmg --version                       # 4.x
ipmg history                         # your 3.x scans are still there
```
