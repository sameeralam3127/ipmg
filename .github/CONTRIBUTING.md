# Contributing to IPMG

Thanks for helping! This guide takes you from a fresh clone to a passing test
run, and explains the commit rules that drive releases.

By taking part you agree to follow the [Code of Conduct](CODE_OF_CONDUCT.md).
Found a security problem? Please report it privately as described in
[SECURITY.md](SECURITY.md) — not in a public issue.

**Contents**

[Ways to help](#ways-to-help) ·
[Set up](#set-up) ·
[Run the tests](#run-the-tests) ·
[Lint and format](#lint-and-format) ·
[Project layout](#project-layout) ·
[Commit messages](#commit-messages) ·
[Pull requests](#pull-requests) ·
[How releases happen](#how-releases-happen) ·
[Website and IPMG Web demo](#website-and-ipmg-web-demo)

---

## Ways to help

- **Report a bug or request a feature** in
  [issues](https://github.com/sameeralam3127/ipmg/issues/new/choose). The
  forms ask for what a fix needs: your OS, `ipmg --version`, how IPMG was
  installed, and the command you ran. Questions go to
  [Discussions](https://github.com/sameeralam3127/ipmg/discussions), and
  security problems to a private
  [advisory](https://github.com/sameeralam3127/ipmg/security/advisories/new).
- **Pick up an issue.** Issues labelled
  [`good first issue`](https://github.com/sameeralam3127/ipmg/issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22)
  are scoped for newcomers. Comment on one before starting so work isn't
  duplicated.
- **Improve the docs.** The [README](../README.md), [FAQ](../docs/FAQ.md), and
  [troubleshooting guide](../docs/TROUBLESHOOTING.md) all welcome fixes.

---

## Set up

You need **Git** and **Python 3.10 or newer**. IPMG probes hosts with the
system `ping` command; macOS and Windows include it, and on minimal Linux
images you may need to install it (see
[docs/INSTALL.md](../docs/INSTALL.md#the-one-thing-ipmg-needs-from-your-system)).

```bash
# 1. Fork the repository on GitHub, then clone your fork
git clone https://github.com/<your-username>/ipmg.git
cd ipmg

# 2. Create and activate a virtual environment
python3 -m venv .venv
source .venv/bin/activate        # Windows (PowerShell): .venv\Scripts\Activate.ps1

# 3. Install IPMG in editable mode with the development tools
python -m pip install --upgrade pip
pip install -e ".[dev]"
```

Check the install worked:

```bash
ipmg --version
```

Editable mode means your changes to `src/ipmg` take effect immediately — no
reinstall needed.

---

## Run the tests

```bash
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 pytest -q
```

On Windows PowerShell:

```powershell
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD = "1"; pytest -q
```

`PYTEST_DISABLE_PLUGIN_AUTOLOAD=1` stops pytest plugins installed elsewhere on
your machine from loading, so your run matches CI. The suite needs no network
access and takes a few seconds.

Run one file or one test while you work:

```bash
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 pytest tests/test_diff.py -q
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 pytest -q -k latency
```

### Changing the web API

`tests/test_api_contract.py` compares the `/api/v1` schema with the committed
snapshot in `tests/snapshots/`, so an API change fails the tests until you
update it:

```bash
UPDATE_API_SNAPSHOT=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 pytest tests/test_api_contract.py -q
```

Review the snapshot diff before committing: `/api/v1` may only gain endpoints
and fields, never lose or change them (see [docs/API.md](../docs/API.md#versioning-and-stability)).

### Types

`mypy` is a release gate: a type error fails the pull request and stops the
release, like a failing test. It is in the `dev` extra:

```bash
mypy            # checks src/, configured in pyproject.toml
```

CI also runs a quick end-to-end scan against your own machine. It is worth
running before you open a pull request:

```bash
ipmg --input 127.0.0.1 --no-history --formats csv --output smoke
```

CI runs the tests on Python 3.10–3.14 on Ubuntu, plus macOS and Windows, so you
don't need every version locally. If you want to run what CI runs before you
push, use [tox](https://tox.wiki/). It downloads any Python version you are
missing:

```bash
uv tool install tox --with tox-uv   # once
tox -e lint,types,lowest,coverage   # lint, types, lowest deps (Quality), coverage (Publish)
tox -e py310                        # the tests on one Python version
tox -p                              # everything, in parallel
```

`lowest` installs the oldest version of every dependency that
`pyproject.toml` allows, on Python 3.10. If you raise or lower a version
floor, run it.

---

## Lint and format

The project uses [Ruff](https://docs.astral.sh/ruff/) for both linting and
formatting:

```bash
ruff check src tests          # lint (add --fix to apply safe fixes)
ruff format src tests         # format
```

To run Ruff and the secret scanner automatically on every commit, install the
pre-commit hooks once:

```bash
pre-commit install
```

The secret scan uses [detect-secrets](https://github.com/Yelp/detect-secrets)
with the committed `.secrets.baseline`. If it flags something that is not a
secret, it is fine to update the baseline in your pull request.

---

## Project layout

```text
src/ipmg/
  cli/             argument parsing, the `ipmg` commands, ipmg.toml, completion
  core/            the scan engine, ping, TCP and HTTP checks, MAC lookup,
                   discovery, change detection, cron, Wake-on-LAN
  infrastructure/  SQLite history, report files, notifications, retention
  reporting/       terminal output, live streaming, report tables, metrics
  services/        scan and history orchestration
  web/             IPMG Web (FastAPI); schemas.py is the API contract,
                   static/ holds its HTML, CSS, and JS
  data/            the bundled MAC vendor database
tests/             pytest suite (one file per module, roughly); snapshots/
                   holds the committed API contract
contrib/           systemd and launchd service templates
docs/              command reference, API, architecture, troubleshooting
site/              project website published to GitHub Pages
action.yml         the GitHub Action
install.sh         one-line installer for Linux and macOS
.github/workflows  CI: tests, security scan, release, Pages deploy
```

How the pieces fit together (the layers, the life of a scan, the history
database, IPMG Web, and where new features plug in) is in
[docs/ARCHITECTURE.md](../docs/ARCHITECTURE.md).

---

## Commit messages

Commits follow [Conventional Commits](https://www.conventionalcommits.org/).
This is not just style: the commit type decides whether merging to `main`
publishes a new version.

```text
<type>(<optional scope>): <short summary in the imperative>
```

| Type | Use it for | Release |
| --- | --- | --- |
| `feat` | a new user-facing capability | minor (`1.13.0` → `1.14.0`) |
| `fix` | a bug fix | patch (`1.13.0` → `1.13.1`) |
| `perf` | a performance improvement | patch |
| `docs` | documentation only | none |
| `test` | adding or fixing tests | none |
| `refactor` | code change with no behaviour change | none |
| `ci`, `build`, `chore`, `style` | tooling, dependencies, housekeeping | none |

A breaking change — adding `!` after the type (`feat!: ...`) or a
`BREAKING CHANGE:` footer — publishes a new **major** version. Please discuss
it in an issue first.

Examples:

```text
feat(cli): add --exclude to skip addresses in a range
fix(web): keep the history filter after a page reload
docs: explain --latency-pct in the change detection section
```

---

## Pull requests

1. Create a branch from `main` (for example `fix/web-history-filter`).
2. Keep the change focused; unrelated clean-ups belong in a separate pull
   request.
3. Add or update tests for behaviour you change, and update the README or docs
   if users will notice the change.
4. **A new check must feed change detection.** If it observes something on
   the network, give it a snapshot that `core/diff.py` compares, `ChangeType`
   values with a severity and a label, and a test for each change. Actions
   and target selection are exempt. See
   [ADR 0001](../docs/adr/0001-check-types-feed-change-detection.md).
5. Make sure tests and `ruff check` pass locally.
5. Open the pull request against `main`, and link the issue it resolves
   (`Closes #123`). The pull request template has a checklist of the rest.

**Use a Conventional Commit as the pull request title.** Pull requests are
squash-merged, so the title becomes the commit message on `main` and decides
the release (see above).

If this is your first contribution, CI will not start until a maintainer
approves the workflow run. That is a safety measure for every outside
contributor — it does not mean anything is wrong with your pull request.

---

## How releases happen

The commits decide the version; you never bump a version by hand. A maintainer
decides when it is published: nothing reaches PyPI, the tags or the image
registries until they approve the release run.

1. A pull request is squash-merged into `main`.
2. The **Publish** workflow runs the full test matrix, the core-install check,
   and the release-assets check on the merged commit, the *candidate*.
3. The **release candidate** job asks
   [python-semantic-release](https://python-semantic-release.readthedocs.io/)
   for the next version, without changing anything. A release is offered only
   if a commit since the last tag calls for one and the candidate is still the
   tip of `main`. Its job summary shows the candidate commit and the tag.
4. When a release is offered, the **docker candidate** jobs build and
   smoke-test the image on both platforms from the candidate commit.
5. Once every check has passed, the **release** job waits for approval of the
   `pypi` deployment. The run shows *Waiting*, with a **Review deployments**
   button.
6. After approval, the release job checks that `main` still points at the
   candidate, then semantic-release updates the version in `pyproject.toml`
   and `src/ipmg/__init__.py`, adds an entry to [CHANGELOG.md](CHANGELOG.md),
   and pushes a `chore(release): X.Y.Z` commit and a `vX.Y.Z` tag.
7. The package is built, attached to a GitHub release, and published to
   [PyPI](https://pypi.org/project/ipmg/) with trusted publishing; no API
   tokens are stored in the repository. The image is rebuilt from the tag,
   smoke-tested again, and pushed to GHCR and Docker Hub.

If none of the new commits are `feat`, `fix`, `perf`, or breaking, the
candidate job reports "No release" and no approval is requested. Commit bodies
count too: a squash-merge body with a `* fix: ...` line calls for a release.

Pull requests never publish: the candidate and release jobs run only for
pushes and manual runs on `main` (and `v4`), and the `pypi` environment only
deploys from those branches.

### Approving a release (maintainers)

Open the waiting Publish run (Actions → Publish), read the **release
candidate** summary, then **Review deployments** → tick `pypi` → **Approve and
deploy**. Approve only the newest waiting run:

- **An approval publishes its own run's commit, nothing else.** It cannot be
  carried to another commit. If `main` moved after the run started (another
  merge while the approval waited), the release job stops with "Candidate
  superseded" before pushing anything.
- **Reject older waiting runs.** The newest run on `main` releases every
  unreleased commit, so the older ones have nothing left to do. Only one
  release job runs at a time; a newer run's release waits behind an older one
  that is still waiting, so reject the older one to let it through. If an
  older one is approved by mistake, it fails safely as above.
- **A rejected release, or one that failed before pushing its tag,** is
  retried from the newest run on `main`: re-run its failed jobs (a new
  approval is requested), or start a fresh run with Actions → Publish →
  **Run workflow** on `main`. That validates the current tip again and offers
  it for release. Approval requests expire after 30 days.
- **A release that failed after pushing its tag** cannot be re-run: `main`
  now ends in the release commit, so the candidate check stops it. Finish
  that release by hand.
- A merge while an approved release is running still aborts it with "Upstream
  branch has changed"; the run for that merge then offers the release.

### One-time setup of the approval gate (maintainers)

The workflow only names the environment. The approval rule lives in the
repository settings, and until it is set the release job starts without
waiting, as it did before:

1. **Settings** → **Environments** → **pypi**.
2. **Deployment protection rules** → tick **Required reviewers**, add yourself
   (the maintainer), and leave **Prevent self-review** off: you are the only
   reviewer and you merge your own pull requests.
3. Untick **Allow administrators to bypass configured protection rules**
   (it is ticked today), so the approval cannot be skipped either.
4. **Deployment branches and tags** stays at **Selected branches and tags**
   with `main` and `v4`.
5. **Save protection rules**.

Keep the gate on the environment, not on the branch. semantic-release pushes
its `chore(release)` commit and tag straight to `main`, and GitHub Actions
cannot bypass a ruleset on this repository. A ruleset that requires pull
requests, reviews or status checks on `main` rejects that push and stops every
release.

---

## Website and IPMG Web demo

The project website at
[sameeralam3127.github.io/ipmg](https://sameeralam3127.github.io/ipmg/) lives
in `site/`: a dependency-free static page with live release data, an install
guide, and an interactive command builder.

The IPMG Web demo is served beneath it at
[`/demo/`](https://sameeralam3127.github.io/ipmg/demo/). GitHub Pages cannot run
the Python scanner or access a local SQLite database, so the demo transparently
uses realistic seeded network inventory and scan history. Search, filters,
comparison, exports, theme switching, and a manual demo scan all work in the
browser. The local `ipmg web` command always uses the real FastAPI API
and scan engine instead.

The **Deploy site to GitHub Pages** workflow publishes both after changes to
`site/` or `src/ipmg/web/static/` on `main`. No secrets are required; the
repository's Pages source is set to **GitHub Actions**.

To preview locally, assemble the same layout the workflow builds:

```bash
rm -rf _site && mkdir -p _site/demo
cp -R site/. _site/
cp -R src/ipmg/web/static/. _site/demo/
python3 -m http.server 4173 -d _site
# site: http://127.0.0.1:4173/   demo: http://127.0.0.1:4173/demo/?demo=1
```

The screenshots and terminal GIFs in the README are generated;
[docs/record-demo.md](../docs/record-demo.md) has the commands to recreate
them after a UI change.
