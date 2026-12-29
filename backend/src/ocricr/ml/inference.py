"""Running verified ONNX models on the CPU (BUILD_PLAN §2.2; ADR 0045).

A session is built only from a ``VerifiedModel``, from the bytes that were hashed. ONNX Runtime is
pinned to the last release without Microsoft's telemetry client; a test checks the installed
library (``backend/tests/ml/test_runtime.py``).
"""

from __future__ import annotations

from typing import Final

import numpy as np
import onnxruntime
from numpy.typing import NDArray

from ocricr.ml.loader import ModelError, VerifiedModel

type FloatArray = NDArray[np.float32]

_ERRORS_ONLY: Final = 3


class OnnxModel:
    """One input, one output, CPU only."""

    def __init__(self, model: VerifiedModel, threads: int = 1) -> None:
        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = threads
        options.inter_op_num_threads = 1
        options.execution_mode = onnxruntime.ExecutionMode.ORT_SEQUENTIAL
        options.use_deterministic_compute = True
        options.log_severity_level = _ERRORS_ONLY
        try:
            self._session = onnxruntime.InferenceSession(
                model.files["model"], options, providers=["CPUExecutionProvider"]
            )
        except Exception:  # noqa: BLE001 - its own exception types; the message may quote paths
            raise ModelError("model_unusable") from None
        inputs, outputs = self._session.get_inputs(), self._session.get_outputs()
        if len(inputs) != 1 or len(outputs) != 1:
            raise ModelError("model_unusable")
        self._input: str = inputs[0].name
        self.output_shape: tuple[int | str | None, ...] = tuple(outputs[0].shape)

    def run(self, batch: FloatArray) -> FloatArray:
        result: FloatArray = self._session.run(None, {self._input: batch})[0]
        return result
