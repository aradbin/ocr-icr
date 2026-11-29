# 0011. CI security, license and synthetic-data gates

- **Status:** Accepted
- **Date:** 2026-11-24
- **Deciders:** human (Phase 0 plan approval; GitHub Actions approved 2026-11-24); agent
- **Related:** BUILD_PLAN §1 rules 5 and 8, §5.2 "Supply chain and ML", §5.3 Phase 0 gate;
  `docs/plans/phase-0.md` §4.1. ADR numbers 0004–0010 are reserved for the decisions listed in the
  Phase 0 plan §5.1.

## Context

The Phase 0 security gate requires blocking security scans in CI. BUILD_PLAN §5.2 asks for SAST,
dependency scanning, secret scanning, container scanning, SBOMs and signed artifacts, and §1 asks for a
license check on everything adopted and no real customer data in the repository. The repository is
private on GitHub, so GitHub Advanced Security features (CodeQL, secret-scanning push protection) are
not available without a paid plan.

## Options and evidence

| Concern | Options considered | Chosen | Evidence and reasons |
|---|---|---|---|
| SAST | Bandit; ruff `S` rules (Bandit's checks reimplemented); Semgrep CE; CodeQL | ruff `S` rules now | Same checks as Bandit with no extra dependencies, already blocking in the lint step. Semgrep CE's engine is LGPL-2.1 and its maintained rules have their own license (open question 3); CodeQL needs GitHub Advanced Security on a private repo. A data-flow SAST tool is revisited when question 3 is answered. |
| Secret scanning | gitleaks (MIT); trufflehog (AGPL-3.0); GitHub secret scanning (paid for private repos) | gitleaks | Permissive license, single static binary, scans full history and directories. CI self-test proves a planted random token is detected. Gitleaks' own example-key allowlist means obviously fake keys such as AWS's documented example are ignored, so the self-test uses a random token. |
| Dependency vulnerabilities | pip-audit (Apache-2.0, many Python dependencies); OSV-Scanner (Apache-2.0, single binary, reads `uv.lock` directly) | OSV-Scanner | Reads the lockfile without installing it; same OSV database. Verified locally that it parses `uv.lock` (32 packages) and **exits non-zero (127) when the database is unreachable**, so an outage fails the job instead of passing silently. |
| SBOM | Syft; cyclonedx-py; `uv export --format cyclonedx1.5` | `uv export` for the Python lockfile now; Syft for container images in Phase 1 | No new tool for the Python SBOM. The uv exporter is marked experimental: if its output changes, switch to cyclonedx-py. |
| License compliance | pip-licenses; liccheck; custom script | Custom `tools/ci/check_licenses.py` | Needs SPDX expression evaluation (`A OR B`), per-package decisions with *pending* and *rejected* states, and a cross-check that every package is in `docs/licenses.md`. About 250 lines, fully tested; no extra dependencies. |
| No real data in the repo | Review only; file-type ban; provenance manifests | `tools/ci/check_media_provenance.py` | Every tracked image or PDF must be listed with its SHA-256 in a `PROVENANCE.toml` with origin `synthetic` or `illustration` and a generator description. A later content swap fails the hash check. |
| Container scanning, image signing | Trivy, cosign | Deferred to the first container image (Phase 1) | Nothing to scan or sign yet. |
| Dependency updates | Dependabot; Renovate (AGPL-3.0 self-hosted) | Dependabot | Built into GitHub; weekly grouped updates for `uv` and Actions. |

**Binary supply chain:** scanner binaries are downloaded by `scripts/install-ci-tools.sh` at pinned
versions and verified against SHA-256 values recorded in the script (taken from each release's checksum
file). GitHub Actions are pinned by commit SHA.

## Decision

CI has two jobs, both required on pull requests:

1. **Python:** format, lint (including `S` security rules), mypy strict, import contracts, tests with
   coverage, license gate, synthetic-only media gate.
2. **Security:** gitleaks self-test, gitleaks over the full git history, OSV-Scanner on `uv.lock`, and a
   CycloneDX SBOM uploaded as a build artifact (90-day retention).

The license gate passes packages marked `pending` in `licenses/policy.toml` but lists them on every run
and in the job summary, so open decisions stay visible. Unknown, unregistered, disallowed or rejected
licenses fail the build.

## Consequences

- Adding any dependency now needs an entry in `docs/licenses.md`, and an override in
  `licenses/policy.toml` if its metadata is ambiguous or its license is not allowlisted.
- `install-ci-tools.sh` supports Linux x86-64 only; developers on other platforms install gitleaks and
  OSV-Scanner themselves or rely on CI.
- Branch protection on `master` (requiring both jobs) must be enabled by a repository admin; agents
  cannot change repository settings.
- Gaps until later phases: data-flow SAST, container scanning, signing, frontend dependency scanning.

## Addendum: vulnerability time frames and the HIGH gate (step 20c, 2026-11-29)

The internal ASVS review found that no time frames for fixing vulnerable components were written
down (V15.1.1), and that only CRITICAL image findings failed CI (V15.2.1, decision 12). On
2026-11-29 the human decided:

- CRITICAL must be fixed within 7 days;
- HIGH within 30 days;
- MEDIUM and LOW at the monthly update;
- CI fails on fixable HIGH as well, with reasoned, expiring exceptions.

The policy is `docs/security/vulnerability-policy.md`. It is enforced by:

- **`scripts/trivy-gate.sh`**, one gate for every image. It writes a full report (all severities)
  and fails on fixable CRITICAL or HIGH, including secrets found in an image, unless the image's
  ignore file has an exception:
  - `deploy/images/trivyignore.yaml` for our images (empty);
  - `deploy/compose/postgres/trivyignore.yaml` for `postgres:18`.
- **`tools/ci/check_vuln_exceptions.py`** (in `make gates`). Every exception needs an ID, a
  scope (paths or purls; a secret must name its file), a statement and an expiry at most 93 days
  away. An expired exception fails the check until it is fixed or decided again.
- **`.github/workflows/vulnerability-watch.yml`**, a daily scan of `master` (lockfiles with
  OSV-Scanner, our images rebuilt, `postgres:18`). New advisories against unchanged code are found
  within a day.

OSV-Scanner already failed CI on any known vulnerability in the lockfiles, of any severity; that
stays.

Evidence:

- On 2026-11-29, with Trivy 0.76.2, our three images pass the HIGH gate.
- `postgres:18` passes only with its recorded exceptions, and fails without them:
  - the approved gosu CRITICAL and 25 gosu HIGHs with the same reason (gosu never runs);
  - one zstd HIGH, fixed in Debian but not yet in an official digest, expiring at the end of its
    30-day time frame;
  - Debian's unused snakeoil key.
- Tests: `tools/ci/tests/test_check_vuln_exceptions.py`.

Dependabot does not update the base images, because the Dockerfile pins them through build
arguments. They are refreshed at the monthly update, which the policy describes.
