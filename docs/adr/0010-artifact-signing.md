# 0010. Signing container images, release bundles and model artifacts

- **Status:** **Proposed.** Tools and formats accepted; key custody needs human approval (security
  control, BUILD_PLAN §9)
- **Date:** 2026-11-24
- **Deciders:** human; agent
- **Related:** BUILD_PLAN §1 rule 4, §2.2, §5.2 (supply chain), §5.3 (Phase 2 gate); threat model T10,
  T72; ADRs 0009, 0011

## Context

Banks install offline. They must be able to verify, without internet access, that:
- container images
- release and update bundles
- model files

come from us unmodified. Models load only from signed, hash-verified ONNX or safetensors artifacts,
never pickle (BUILD_PLAN §1 rule 4).

## Options (checked 2026-11-24)

| Option | Licence | Notes |
|---|---|---|
| **cosign** (Sigstore) | Apache-2.0; latest v3.1.4 | Signs OCI images and arbitrary files. Works key-based without the public transparency log (`--tlog-upload=false`); verification offline against a public key. Keys can live in a KMS or HSM. |
| **notation** (Notary Project) | Apache-2.0; latest v1.3.2 | OCI signatures with X.509 certificates. Fits banks that want their PKI in the trust chain. |
| **Ed25519 signatures via `cryptography`** | Apache-2.0 / BSD | A few lines in the model loader: verify a signed manifest (name, version, SHA-256, metadata) before opening an ONNX file. No external tool at runtime. |
| GPG | GPL tooling | Would put GPL tools into the bank's verification path; key handling is error-prone. Not chosen. |

Sources: project repositories; Red Hat's guide to
[verifying signed artifacts offline](https://docs.redhat.com/en/documentation/red_hat_trusted_artifact_signer/1/html/administration_guide/verifying-signed-artifacts-in-an-offline-environment_admin);
[offline key-based cosign flow](https://docs.mirantis.com/msr/2.10/ops/manage-images/sign-images/sign-images-cosign/image-signing-and-verification-scenarios/).

## Decision (tools and formats)

1. **Container images and release/update bundles:** cosign, key-based, **no transparency log**,
   verified offline by the installer and the updater against our public key. The exact verify flags
   are pinned and tested with the cosign version we ship (sources disagree on `--offline` across
   versions).
2. **Model artifacts:** a signed **model manifest** (model ID, version, ONNX or safetensors file
   SHA-256, training-data and code lineage IDs, metrics summary), Ed25519-signed. The `ocricr.ml`
   loader refuses any model whose manifest signature or file hash fails, and never opens pickle
   formats. Same public-key distribution as for images.
3. **SBOMs** are attached to each release and signed with cosign.
4. **notation** is the alternative if a bank requires X.509 certificates from its own PKI; adding it
   doesn't change the model-manifest format.

## Needs approval: key custody

Proposal:
- **Release signing key** in an HSM or cloud KMS that only the release manager role can use. Two
  people approve each release signature (maker-checker, as the product asks of banks).
- **CI never holds the long-term key.** CI produces unsigned artifacts, SBOM and test evidence; the
  release step signs them.
- **Model signing key** separate from the release key, with the same custody.
- **Public keys** shipped in the installer and published through a second channel (e.g. printed
  fingerprint in the release letter to the bank).
- **Rotation** yearly and on any suspicion of compromise; old public keys stay trusted only for
  artifacts signed before the rotation date.

## Consequences

- Phase 1: sign the first container image; installer verification test.
- Phase 2 security gate: model manifest signing and verification, with a test that a tampered model
  or manifest is refused.
- A lost or compromised key means re-signing and re-shipping; the rotation runbook comes in Phase 3.
