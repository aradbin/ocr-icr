# modelkit: packaging and signing reading models

Build tool, never shipped. It turns a pinned upstream model into the signed layout the worker accepts
(ADR 0044). `fetch` needs internet; nothing else does.

```bash
uv run modelkit fetch --model ppocr_v6_small_rec --out out/models
uv run modelkit keygen --private model-signing.key --public model-signing.pub   # development and demos
uv run modelkit sign --package out/models/ppocr_v6_small_rec/6.0.0 --key model-signing.key
uv run modelkit verify --package out/models/ppocr_v6_small_rec/6.0.0 --trusted model-signing.pub
```

Never commit a private key. Release keys follow ADR 0010 (HSM or KMS, two people).

**Worker settings** (all three together, or none):

| Setting | Value |
|---|---|
| `OCRICR_ML__MODELS_DIR` | e.g. `/var/lib/ocricr/models`, mounted read-only |
| `OCRICR_ML__TRUSTED_KEY_FILES` | JSON list of public keys, outside the models directory |
| `OCRICR_ML__TEXT_MODEL` | `<model id>@<version>`, e.g. `ppocr_v6_small_rec@6.0.0` |

Without them, people key all text fields. With them, the worker refuses to start if any check fails.

**Measuring a model** on a dataset, with the product's own cropping and reading code:

```bash
uv run evalharness system --name product --models "$PWD/out/models" \
    --text-model ppocr_v6_small_rec@6.0.0 --trusted model-signing.pub \
    --dataset out/synth/manifest.json --forms forms --out out/preds
```
