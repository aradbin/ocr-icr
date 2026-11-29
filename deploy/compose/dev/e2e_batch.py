"""The end-to-end test's batch (step 19d-2): synthetic files and how to key them.

    uv run python deploy/compose/dev/e2e_batch.py OUT_DIR [--seed 11]

Writes into OUT_DIR:

- ``aof.tif``: one synthetic AOF from ``synthgen``, duplex (blank backs) and stamped: edge cases
  that leave every field readable, so the test knows each value;
- ``bitonal.tif``: a black-and-white scan of page 1, which QA refuses (the ``pages`` queue);
- ``corrupt.tif``: a TIFF header and nothing else, which intake refuses (the ``uploads`` queue);
- ``keying.json``: per field, what an operator does in field mode, from the ground truth and the
  field's keying rules: type the written text (``text``, ``date``), press an option's number
  (``choice``), Y or N (``flag``), or mark it empty (``empty``).

Synthetic data only (CLAUDE.md rule 1).
"""

from __future__ import annotations

import argparse
import io
import json
from pathlib import Path

from PIL import Image

from ocricr.core.schemas.formdef import load_form_definition
from ocricr.core.schemas.result import DocumentResult
from ocricr.validation.api import InputKind, keying_rules
from synthgen.config import EdgeCaseRates, load_config
from synthgen.generate import generate_dataset
from synthgen.template import load_bundle

ROOT = Path(__file__).resolve().parents[3]
DEMO = ROOT / "forms" / "demo-aof"


def tiff(pages: list[Image.Image]) -> bytes:
    out = io.BytesIO()
    pages[0].save(
        out, format="TIFF", save_all=True, append_images=pages[1:], compression="tiff_lzw",
        dpi=(300, 300),
    )  # fmt: skip
    return out.getvalue()


def keying(truth: DocumentResult) -> dict[str, dict[str, object]]:
    form = load_form_definition(DEMO / "form.yaml")
    steps: dict[str, dict[str, object]] = {}
    for result in truth.fields:
        if result.final is None:
            raise SystemExit(f"ground truth without a final value: {result.name}")
        value = result.final.value
        rules = keying_rules(form.field(result.name))
        if value is None or value == "":
            steps[result.name] = {"action": "empty"}
        elif rules.kind is InputKind.FLAG:
            steps[result.name] = {"action": "flag", "key": "y" if value else "n"}
        elif rules.kind is InputKind.CHOICE:
            steps[result.name] = {"action": "choice", "key": str(rules.options.index(value) + 1)}
        else:
            steps[result.name] = {"action": rules.kind.value, "text": str(value)}
        steps[result.name]["double"] = form.field(result.name).verification.value == "double_review"
    return steps


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("out", type=Path)
    parser.add_argument("--seed", type=int, default=11)
    args = parser.parse_args(argv)
    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)
    rates = EdgeCaseRates.none().model_copy(update={"blank_back": 1.0, "stamp": 1.0})
    config = load_config(DEMO / "synth.yaml").model_copy(update={"edge_cases": rates})
    data = out / "synth"
    generate_dataset(
        load_bundle(DEMO), config, count=1, seed=args.seed, writer_count=4, out=data, command="e2e"
    )
    (item,) = sorted((data / "items").iterdir())
    pages = [Image.open(p).convert("L") for p in sorted(item.glob("page-*"))]
    (out / "aof.tif").write_bytes(tiff(pages))
    with Image.open(DEMO / "template" / "page-1.png") as template:
        (out / "bitonal.tif").write_bytes(tiff([template.convert("1")]))
    (out / "corrupt.tif").write_bytes(b"II*\x00" + b"\x00" * 64)
    truth = DocumentResult.model_validate_json((item / "truth.json").read_text("utf-8"))
    (out / "keying.json").write_text(json.dumps(keying(truth), indent=2), "utf-8")
    print(f"e2e batch in {out}: aof.tif ({len(pages)} pages), bitonal.tif, corrupt.tif")  # noqa: T201
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
