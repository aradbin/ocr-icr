# 0009. Secrets management for development, CI and installations

- **Status:** **Proposed**: the runtime part needs human approval (security control, BUILD_PLAN §9)
- **Date:** 2026-11-24
- **Deciders:** human; agent
- **Related:** BUILD_PLAN §2.2, §5.2 (data protection, supply chain), §5.3; threat model T50, T51;
  ADRs 0011, 0013

## Context

The Phase 0 security gate requires "secrets management in place". The product will need database
credentials, object-storage keys, IdP client secrets, export credentials (e.g. mTLS keys, HMAC keys),
signing keys and data-encryption keys. BUILD_PLAN §5.2 wants envelope encryption with keys in the bank's
HSM/KMS when available, "otherwise a bundled secrets manager", with documented rotation. Installs
are offline at banks, from Tier S (one server with Docker Compose) to Tier L (Kubernetes).

## Options (runtime)

Licences checked 2026-11-24 from each project's LICENSE file.

| Option | Licence | Notes |
|---|---|---|
| A. **Bank's own vault, HSM or KMS** through a provider plugin | n/a (the bank's) | Preferred whenever available; meets "keys in the bank's HSM/KMS" |
| B. **Files mounted by the orchestrator**: Docker Compose secrets, Kubernetes Secrets with encryption at rest | n/a (platform features) | No extra service; works offline; rotation by redeploy; Kubernetes encryption at rest needs a KMS provider to be strong |
| C. **OpenBao** (Linux Foundation fork of Vault) | MPL-2.0 | Full secrets manager, transit (envelope) encryption, audit, rotation. Shipping it puts weak copyleft in the product: needs approval under ADR 0013. Another service to run and back up. |
| D. Infisical (self-hosted) | MIT core + proprietary `ee/` directory | Enterprise features under a separate licence; risk of depending on them |
| E. CyberArk Conjur OSS | LGPL | Weak copyleft; heavier |
| F. HashiCorp Vault | BUSL-1.1 | Source-available: excluded |
| G. SOPS (MPL-2.0) or age (BSD-3-Clause) for encrypting config files | MPL-2.0 / BSD-3-Clause | Useful for encrypting config at rest in deployment repos, not a runtime secret store |

## Proposed decision

**Development and CI (in place now):**
- No secrets in the repository. gitleaks runs in CI over the full history, with a self-test (ADR 0011).
- CI secrets live in GitHub encrypted secrets with least privilege. None exist yet; the release
  signing key will be the first, in Phase 1.
- Local development uses `OCRICR_*` environment variables with non-secret defaults; real secrets are
  never needed on development machines because they work on synthetic data.

**Runtime (to approve):**
1. The application reads every secret through one **`SecretProvider` interface** in `ocricr.core`,
   added in Phase 1. Secrets are never read from plain environment variables in production and never
   logged (they are typed `SecretStr`).
2. **Providers:**
   - **file** (option B): reads files mounted by Docker Compose or Kubernetes under `/run/secrets`.
     The default for Tier S and Tier M.
   - **bank vault/KMS** plugins (option A): added per bank as needed.
3. **Envelope encryption** of stored objects and backups: a data-encryption key per tenant (and per
   purpose), wrapped by a key-encryption key held in the bank's HSM/KMS (option A). Where no HSM/KMS
   exists, the key-encryption key is a file secret (option B) kept on separate, restricted storage, and
   the bank accepts that risk in writing.
4. **No bundled secrets manager in the MVP.** OpenBao (option C) is the fallback if a bank has no
   vault and needs central rotation and audit. Shipping it requires your approval because of MPL-2.0.
5. **Rotation:** documented runbook per secret type, in Phase 3. Database and storage credentials are
   rotated by redeploy; data-encryption keys are rotated by re-wrapping, without re-encrypting data.

## Consequences

- Tier S stays simple: no extra service, works offline.
- The strength of key protection depends on the bank: with an HSM/KMS it meets BUILD_PLAN §5.2;
  without one it is weaker, and that must be recorded and accepted by the bank.
- Adding OpenBao later is a provider plugin, not a redesign.

## Approval needed

1. Accept file-mounted secrets plus bank vault/KMS plugins, with no bundled secrets manager in the MVP.
2. Accept that, without a bank HSM/KMS, the key-encryption key is a file secret, with the bank
   formally accepting that risk.
