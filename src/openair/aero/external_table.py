"""Auditable, non-gating comparisons with source aerodynamic tables."""

from __future__ import annotations

import csv
import hashlib
import json
import math
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from openair.paths import DESIGNS_DIR
from openair.schemas import VehicleSpec

TABLE_FILES = {
    "body": "body.csv",
    "ruddervator": "ruddervator.csv",
    "aileron": "aileron.csv",
    "quarantine": "quarantine.csv",
}


class AeroTableReferences(BaseModel):
    model_config = ConfigDict(extra="forbid")

    s_ref_m2: float = Field(gt=0.0)
    length_ref_m: float = Field(gt=0.0)
    x_ref_m: float
    x_cg_m: float
    temperature_c: float
    speed_of_sound_m_s: float = Field(gt=0.0)
    mass_kg: float = Field(gt=0.0)
    ixx_kg_m2: float = Field(gt=0.0)
    iyy_kg_m2: float = Field(gt=0.0)
    izz_kg_m2: float = Field(gt=0.0)
    frame: Literal["unknown"] = "unknown"
    sign_convention: Literal["unknown"] = "unknown"
    moment_length_note: str = Field(min_length=1)


class AeroTableUncertainty(BaseModel):
    model_config = ConfigDict(extra="forbid")

    u_exp: None = None
    u_input: None = None
    u_num: None = None
    reason: str = Field(min_length=1)


class AeroTableManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[a-z][a-z0-9_.-]*$")
    role: Literal["design_calibration"] = "design_calibration"
    scoring: Literal["refused"] = "refused"
    source_name: str = Field(min_length=1)
    source_path: str = Field(min_length=1)
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_revision: Literal["unknown"] = "unknown"
    method: Literal["unknown"] = "unknown"
    files: dict[str, str]
    sha256: dict[str, str]
    references: AeroTableReferences
    uncertainty: AeroTableUncertainty
    quarantined: list[str] = Field(min_length=1)

    @model_validator(mode="after")
    def complete_file_set(self) -> "AeroTableManifest":
        if self.files.keys() != TABLE_FILES.keys() or self.sha256.keys() != TABLE_FILES.keys():
            raise ValueError(
                f"aero-table files must be exactly {sorted(TABLE_FILES.keys())}"
            )
        for key, filename in TABLE_FILES.items():
            if self.files[key] != filename:
                raise ValueError(f"aero-table file {key!r} must be {filename!r}")
            if len(self.sha256[key]) != 64:
                raise ValueError(f"aero-table sha256 for {filename!r} is invalid")
        return self


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_rows(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as stream:
        return [dict(row) for row in csv.DictReader(stream)]


def load_external_aero_table(
    spec: VehicleSpec,
    concept_dir: Path | None = None,
) -> dict[str, Any] | None:
    """Load and hash-check one concept's design-calibration table bundle."""
    pointer = spec.aero_table
    if pointer is None:
        return None
    source_dir = (concept_dir or (DESIGNS_DIR / spec.name)).resolve()
    manifest_path = (source_dir / pointer.manifest).resolve()
    if manifest_path.parent != (source_dir / "aero_table").resolve():
        raise ValueError("aero-table manifest escapes the source concept")
    if not manifest_path.is_file():
        raise FileNotFoundError(f"aero-table manifest not found: {manifest_path}")
    raw = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest = AeroTableManifest.model_validate(raw)
    if (
        manifest.id != pointer.id
        or manifest.role != pointer.role
        or manifest.source_sha256 != pointer.source_sha256
    ):
        raise ValueError("aero-table pointer does not match its manifest")
    table_dir = manifest_path.parent
    tables: dict[str, list[dict[str, str]]] = {}
    for key, filename in TABLE_FILES.items():
        path = table_dir / filename
        expected = manifest.sha256[key]
        if len(expected) != 64 or sha256_file(path) != expected:
            raise ValueError(f"aero-table hash mismatch: {filename}")
        tables[key] = _read_rows(path)
    return {
        "manifest": manifest.model_dump(mode="json"),
        "manifest_path": str(manifest_path),
        "tables": tables,
    }


def write_external_aero_comparison(
    spec: VehicleSpec,
    outdir: Path,
    predictor: Callable[[float, float], dict[str, Any]],
    concept_dir: Path | None = None,
) -> dict[str, Any] | None:
    """Compare usable body rows without fitting, scoring, or gate authority."""
    loaded = load_external_aero_table(spec, concept_dir)
    if loaded is None:
        return None
    rows = []
    cl_sq = 0.0
    cd_sq = 0.0
    outside_validity = 0
    for source in loaded["tables"]["body"]:
        mach = float(source["mach"])
        alpha = float(source["alpha_deg"])
        predicted = predictor(mach, alpha)
        cl_source = float(source["CL"])
        cd_source = float(source["CD"])
        cl_delta = float(predicted["CL"]) - cl_source
        cd_delta = float(predicted["CD"]) - cd_source
        within_validity = -12.0 <= alpha <= 12.0
        outside_validity += int(not within_validity)
        cl_sq += cl_delta**2
        cd_sq += cd_delta**2
        rows.append(
            {
                "mach": mach,
                "alpha_deg": alpha,
                "table": {
                    "CL": cl_source,
                    "CD": cd_source,
                    "Cm": float(source["Cm"]),
                },
                "predicted": {
                    "CL": float(predicted["CL"]),
                    "CD": float(predicted["CD"]),
                    "CM": float(predicted["CM"][1]),
                    "x_ref_m": float(predicted["x_ref_m"]),
                },
                "delta": {"CL": cl_delta, "CD": cd_delta},
                "within_attached_flow_validity": within_validity,
                "moment_comparable": False,
                "moment_reason": (
                    "source frame, sign convention, and reference-point transform "
                    "are unknown"
                ),
            }
        )
    count = len(rows)
    result = {
        "ok": True,
        "role": "design_calibration",
        "gating": False,
        "scoring": "refused",
        "source_id": loaded["manifest"]["id"],
        "source_sha256": loaded["manifest"]["source_sha256"],
        "uncertainty": loaded["manifest"]["uncertainty"],
        "source_references": loaded["manifest"]["references"],
        "model_references": {
            "s_ref_m2": spec.wing.area_m2,
            "length_ref_m": spec.wing.mac_m,
            "x_ref_m": spec.wing.x_ac_m,
        },
        "rows": rows,
        "summary": {
            "count": count,
            "cl_rmse": math.sqrt(cl_sq / max(count, 1)),
            "cd_rmse": math.sqrt(cd_sq / max(count, 1)),
            "cm_compared": False,
            "control_sweeps_compared": False,
            "control_reason": "physical hinge geometry and travel were not supplied",
            "quarantined_row_count": len(loaded["tables"]["quarantine"]),
            "outside_attached_flow_validity_count": outside_validity,
        },
    }
    path = outdir / "aero_table_comparison.json"
    path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return {**result, "path": str(path)}
