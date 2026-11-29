#!/usr/bin/env bash
# Image signing test (ADR 0010, ADR 0033): sign the built images with a throwaway key, without
# the public transparency log, and verify them the way an offline installation does. The release
# key never enters CI; this proves the flags and the flow with the cosign version we pin.
#
#   deploy/images/sign-test.sh ocricr-app:ci ocricr-decoder:ci
#
# Needs docker. Runs a throwaway registry on localhost:5005 and removes it afterwards.
set -euo pipefail

COSIGN="ghcr.io/sigstore/cosign/cosign:v3.1.4@sha256:0f06154836d2de34f887a5c273506d52ca43edaa1d9e53e6510fa78a48f69c2d"
REGISTRY_IMAGE="mirror.gcr.io/library/registry:2@sha256:a3d8aaa63ed8681a604f1dea0aa03f100d5895b6a58ace528858a7b332415373"
PORT=5005
# cosign 3 signs through a signing config by default; key-based signing without the public
# transparency log needs it switched off (the flags ADR 0010 asked to pin and test).
NO_TLOG=(--use-signing-config=false --tlog-upload=false)

work="$(mktemp -d)"
chmod 755 "${work}"
registry="ocricr-sign-test-$$"
cleanup() {
  docker rm -f "${registry}" >/dev/null 2>&1 || true
  rm -rf "${work}"
}
trap cleanup EXIT

docker run -d --name "${registry}" -p "127.0.0.1:${PORT}:5000" "${REGISTRY_IMAGE}" >/dev/null
for _ in $(seq 1 50); do
  curl -fsS "http://127.0.0.1:${PORT}/v2/" >/dev/null 2>&1 && break
  sleep 0.2
done

# cosign runs as root in its image; it reads and writes only the work directory.
cosign() {
  docker run --rm --network host -u "$(id -u):$(id -g)" -e COSIGN_PASSWORD=throwaway \
    -e HOME=/work -v "${work}:/work" -w /work "${COSIGN}" "$@"
}

cosign generate-key-pair --output-key-prefix release >/dev/null
cosign generate-key-pair --output-key-prefix other >/dev/null

for image in "$@"; do
  ref="127.0.0.1:${PORT}/${image%%:*}:test"
  docker tag "${image}" "${ref}"
  docker push -q "${ref}" >/dev/null
  digest="$(docker inspect --format '{{index .RepoDigests 0}}' "${ref}" | sed 's/.*@//')"
  signed="127.0.0.1:${PORT}/${image%%:*}@${digest}"

  # Unsigned: verification must fail.
  if cosign verify --key release.pub --insecure-ignore-tlog=true --offline=true \
      --allow-insecure-registry "${signed}" >/dev/null 2>&1; then
    echo "::error::an unsigned image verified: ${image}"; exit 1
  fi
  cosign sign --yes --key release.key "${NO_TLOG[@]}" --allow-insecure-registry \
    "${signed}" >/dev/null 2>&1
  cosign verify --key release.pub --insecure-ignore-tlog=true --offline=true \
    --allow-insecure-registry "${signed}" >/dev/null
  # Another key must not verify it.
  if cosign verify --key other.pub --insecure-ignore-tlog=true --offline=true \
      --allow-insecure-registry "${signed}" >/dev/null 2>&1; then
    echo "::error::an image verified with the wrong key: ${image}"; exit 1
  fi
  echo "signed and verified offline: ${image} (${digest})"
done

# SBOMs and other release files are signed as blobs (ADR 0010).
echo '{"synthetic": "sbom"}' > "${work}/sbom.cdx.json"
cosign sign-blob --yes --key release.key "${NO_TLOG[@]}" --bundle sbom.bundle \
  sbom.cdx.json >/dev/null 2>&1
cosign verify-blob --key release.pub --insecure-ignore-tlog=true --offline=true \
  --bundle sbom.bundle sbom.cdx.json >/dev/null
echo '{"synthetic": "tampered"}' > "${work}/sbom.cdx.json"
if cosign verify-blob --key release.pub --insecure-ignore-tlog=true --offline=true \
    --bundle sbom.bundle sbom.cdx.json >/dev/null 2>&1; then
  echo "::error::a tampered blob verified"; exit 1
fi
echo "blob signature verified offline; tampering detected"
