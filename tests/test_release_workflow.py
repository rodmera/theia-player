"""Regresión del workflow de release: evita referencias a scripts eliminados."""
from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def test_release_workflow_references_existing_files() -> None:
    wf = (REPO / ".github/workflows/release.yaml").read_text(encoding="utf-8")
    # Cualquier invocación a tools/*.py o theiaplayer/*.py debe existir en el repo
    refs = set(re.findall(r"\b((?:tools|theiaplayer)/[A-Za-z0-9_./-]+\.py)\b", wf))
    assert refs, "release.yaml debe referenciar al menos el entrypoint Python"
    missing = [r for r in sorted(refs) if not (REPO / r).is_file()]
    assert not missing, f"release.yaml referencia archivos inexistentes: {missing}"
