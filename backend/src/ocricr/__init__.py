"""ocricr: on-premise OCR/ICR document capture platform.

The package is a modular monolith (BUILD_PLAN §2.1). Each feature module exposes its public
interface in ``<module>/api.py``; other modules import only from there (ADR 0002).
"""
