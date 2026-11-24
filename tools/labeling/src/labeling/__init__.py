"""Field-crop transcription for the golden set (Phase 0 plan §4.7; ADR 0007).

Runs only inside the controlled environment on real data, and anywhere on synthetic data:
export tasks (aligned field crops) → annotators transcribe in an offline, keyboard-first web page
bound to localhost → agreement report → adjudication → ground truth and dataset manifest.
Annotators see one field crop at a time, never a whole page; every action is logged.
"""
