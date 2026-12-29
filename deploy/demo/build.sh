#!/usr/bin/env bash
# Build the demo kit's offline bundle (docs/plans/demo.md item 6): one .tar with every image, the
# installer (demo.sh), synthetic sample forms and, if given, signed models. Runs where there is
# internet; the server it is carried to needs none.
#
#   make demo-bundle                        # builds the images first; bundle in out/demo/
#   make demo-bundle DEMO_FLAGS=--reading   # the same, with automatic reading
#   deploy/demo/build.sh [--tag dev] [--out DIR] [--with-docker]
#                        [--reading | --models DIR --model ID@VERSION --model-key PUBLIC.pem]
#
# --tag          the tag of the built ocricr-{app,decoder,web} images (default: dev)
# --with-docker  add Docker's packages for Ubuntu 24.04, for a server without Docker
# --reading      download the pinned demo model and sign it with a key made for this bundle only; the
#                private half is deleted before the bundle is packed
# --models       a tree of signed models (<id>/<version>/...), copied unchanged; the installation's
#                worker verifies the signature with --model-key before it opens a model
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(cd "${here}/../.." && pwd)"
tag=dev out="${root}/out/demo" with_docker="" reading="" models="" model="" model_key=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --tag) tag="$2"; shift 2 ;;
    --out) out="$2"; shift 2 ;;
    --with-docker) with_docker=1; shift ;;
    --reading) reading=1; shift ;;
    --models) models="$2"; shift 2 ;;
    --model) model="$2"; shift 2 ;;
    --model-key) model_key="$2"; shift 2 ;;
    *) sed -n '2,18p' "$0" >&2; exit 2 ;;
  esac
done
if [[ -n "${reading}" && -n "${models}${model}${model_key}" ]]; then
  echo "--reading brings its own model: leave out --models, --model and --model-key" >&2; exit 2
fi
if [[ -n "${models}${model}${model_key}" ]]; then
  [[ -d "${models}" && -f "${model_key}" && "${model}" =~ ^[A-Za-z0-9._-]+@[A-Za-z0-9._-]+$ ]] \
    || { echo "--models DIR, --model ID@VERSION and --model-key FILE go together" >&2; exit 2; }
  [[ -d "${models}/${model%@*}/${model#*@}" ]] || { echo "no ${model} in ${models}" >&2; exit 2; }
  [[ -z "$(find "${models}" -type l -print -quit)" ]] || { echo "symbolic links in ${models}" >&2; exit 2; }
  ! grep -q PRIVATE "${model_key}" || { echo "--model-key is a private key" >&2; exit 2; }
fi

version="$(git -C "${root}" log -1 --format=%cd --date=format:%Y%m%d)-$(git -C "${root}" describe --always --dirty --exclude '*')"
name="ocricr-demo-${version}"
mkdir -p "${out}"
out="$(cd "${out}" && pwd)"
work="$(mktemp -d "${out}/.build.XXXXXX")"
trap 'rm -rf "${work}"' EXIT
kit="${work}/${name}"
mkdir -p "${kit}"/{compose/dev,samples/first-batch,samples/live,models,model-keys}

# The stack's files, as they are in the repository.
cp "${root}/deploy/compose/"{compose.yaml,dev.yaml,init_secrets.py,dev_seed.py} "${here}/demo.yaml" "${kit}/compose/"
cp "${root}/deploy/compose/dev/realm.json" "${kit}/compose/dev/"
cp -R "${root}/deploy/compose/postgres" "${root}/deploy/compose/clamav" "${kit}/compose/"
cp "${here}/demo.sh" "${here}/README.md" "${kit}/"
cp "${root}/docs/licenses.md" "${kit}/LICENSES.md"
echo "${version}" > "${kit}/VERSION"

if [[ -n "${reading}" ]]; then
  # The benchmark's choice for the demo (ADR 0045).
  model_id=ppocr_v6_small_rec model="ppocr_v6_small_rec@6.0.0"
  models="${work}/models" model_key="${work}/model-signing.pub"
  modelkit() { (cd "${root}" && uv run --frozen modelkit "$@"); }
  modelkit fetch --model "${model_id}" --out "${models}"
  modelkit keygen --private "${work}/model-signing.key" --public "${model_key}"
  modelkit sign --package "${models}/${model/@//}" --key "${work}/model-signing.key"
  rm "${work}/model-signing.key"
  modelkit verify --package "${models}/${model/@//}" --trusted "${model_key}"
fi
if [[ -n "${models}" ]]; then
  cp -R "${models}/." "${kit}/models/"
  cp "${model_key}" "${kit}/model-keys/model-signing.pub"
  cat > "${kit}/compose/models.env" <<ENV
OCRICR_ML__MODELS_DIR=/var/lib/ocricr/models
OCRICR_ML__TEXT_MODEL=${model}
OCRICR_ML__TRUSTED_KEY_FILES=["/run/ocricr/model-keys/model-signing.pub"]
ENV
fi

# Synthetic samples: the packed demo form, a first batch, a few more to upload in front of people,
# and the blank form to print.
(
  cd "${root}"
  uv run --frozen python -m ocricr.admin.cli formdef bundle forms/demo-aof --out "${kit}/samples/form.json" >/dev/null
  uv run --frozen python - "${kit}/samples" <<'PY'
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, "deploy/compose")
from dev_seed import synthetic_tiffs

out = Path(sys.argv[1])
for folder, count, seed in (("first-batch", 6, 1), ("live", 4, 2)):
    with tempfile.TemporaryDirectory() as tmp:
        for n, (_, data) in enumerate(synthetic_tiffs(count, seed, Path(tmp)), 1):
            (out / folder / f"{folder}-{n}.tif").write_bytes(data)
PY
)
cp "${root}/forms/demo-aof/printable.pdf" "${kit}/samples/blank-form.pdf"

# The images under the bundle's own tags: a digest reference cannot be resolved offline.
pinned() { sed -nE "s/.*\\$\\{$1:-([^}]+)\\}.*/\\1/p" "${root}/deploy/compose/$2"; }
declare -A sources=(
  [app]="ocricr-app:${tag}" [decoder]="ocricr-decoder:${tag}" [web]="ocricr-web:${tag}"
  [postgres]="$(pinned OCRICR_POSTGRES_IMAGE compose.yaml)"
  [clamav]="$(pinned OCRICR_CLAMAV_IMAGE compose.yaml)"
  [keycloak]="$(pinned OCRICR_KEYCLOAK_IMAGE dev.yaml)"
)
refs=()
for image in "${!sources[@]}"; do
  source="${sources[${image}]}"
  docker image inspect "${source}" >/dev/null 2>&1 || docker pull -q "${source}" >/dev/null
  docker tag "${source}" "ocricr-${image}:demo-${version}"
  refs+=("ocricr-${image}:demo-${version}")
done
docker save "${refs[@]}" | gzip -1 > "${kit}/images.tar.gz"
docker image rm "${refs[@]}" >/dev/null

if [[ -n "${with_docker}" ]]; then
  mkdir "${kit}/docker"
  grep -v '^#' "${here}/docker-debs.txt" > "${work}/debs"
  while read -r _ deb; do
    curl -fsS --retry 3 -o "${kit}/docker/${deb}" \
      "https://download.docker.com/linux/ubuntu/dists/noble/pool/stable/amd64/${deb}"
  done < "${work}/debs"
  (cd "${kit}/docker" && sha256sum --check --strict --quiet "${work}/debs")
fi

(cd "${kit}" && find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > "${work}/sums" \
  && mv "${work}/sums" SHA256SUMS)
chmod -R u=rwX,go=rX "${kit}"
chmod 0755 "${kit}/demo.sh"
tar -C "${work}" --owner=0 --group=0 -cf "${out}/${name}.tar" "${name}"
(cd "${out}" && sha256sum "${name}.tar" | tee "${name}.tar.sha256")
echo "bundle: ${out}/${name}.tar ($(du -h "${out}/${name}.tar" | cut -f1))"
