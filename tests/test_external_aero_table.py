import csv
import hashlib
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from openair.aero.external_table import (
    TABLE_FILES,
    load_external_aero_table,
    write_external_aero_comparison,
)
from openair.schemas import VehicleSpec


def _bundle(root: Path) -> VehicleSpec:
    table_dir = root / "aero_table"
    table_dir.mkdir(parents=True)
    fields = [
        "sheet",
        "source_row",
        "mach",
        "alpha_deg",
        "beta_deg",
        "delta_right_deg",
        "CL",
        "CD",
        "CY",
        "Cl",
        "Cm",
        "Cn",
        "status",
    ]
    rows = {
        "body": [
            {
                "sheet": "Body",
                "source_row": 7,
                "mach": 0.25,
                "alpha_deg": 2.0,
                "beta_deg": 0.0,
                "delta_right_deg": "",
                "CL": 0.35,
                "CD": 0.025,
                "CY": 0.0,
                "Cl": 0.0,
                "Cm": 0.04,
                "Cn": 0.0,
                "status": "usable",
            }
        ],
        "ruddervator": [],
        "aileron": [],
        "quarantine": [
            {
                "sheet": "Body",
                "source_row": 40,
                "mach": 0.25,
                "alpha_deg": 2.0,
                "beta_deg": 10.0,
                "delta_right_deg": "",
                "CL": 0.34,
                "CD": 0.03,
                "CY": 0.01,
                "Cl": -0.1,
                "Cm": 10.8,
                "Cn": 0.04,
                "status": "quarantined",
            }
        ],
    }
    hashes = {}
    for key, filename in TABLE_FILES.items():
        path = table_dir / filename
        with path.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows[key])
        hashes[key] = hashlib.sha256(path.read_bytes()).hexdigest()
    source_hash = "1" * 64
    manifest = {
        "id": "synthetic-aero-table",
        "role": "design_calibration",
        "scoring": "refused",
        "source_name": "synthetic.xlsx",
        "source_path": "scratch/synthetic.xlsx",
        "source_sha256": source_hash,
        "source_revision": "unknown",
        "method": "unknown",
        "files": TABLE_FILES,
        "sha256": hashes,
        "references": {
            "s_ref_m2": 0.395,
            "length_ref_m": 0.306,
            "x_ref_m": 0.048,
            "x_cg_m": 0.165,
            "temperature_c": 15.0,
            "speed_of_sound_m_s": 340.0,
            "mass_kg": 17.0,
            "ixx_kg_m2": 0.6,
            "iyy_kg_m2": 1.6,
            "izz_kg_m2": 2.1,
            "frame": "unknown",
            "sign_convention": "unknown",
            "moment_length_note": "Moment origin is unknown.",
        },
        "uncertainty": {
            "u_exp": None,
            "u_input": None,
            "u_num": None,
            "reason": "No uncertainty was supplied.",
        },
        "quarantined": ["Nonzero-sideslip Cm is inconsistent."],
    }
    (table_dir / "manifest.yaml").write_text(
        yaml.safe_dump(manifest, sort_keys=False),
        encoding="utf-8",
    )
    return VehicleSpec.model_validate(
        {
            "name": root.name,
            "aero_table": {
                "id": manifest["id"],
                "role": "design_calibration",
                "manifest": "aero_table/manifest.yaml",
                "source_sha256": source_hash,
            },
        }
    )


def test_external_aero_table_is_hash_locked_and_non_gating(tmp_path):
    concept = tmp_path / "synthetic"
    spec = _bundle(concept)
    loaded = load_external_aero_table(spec, concept)

    assert loaded["manifest"]["scoring"] == "refused"
    assert len(loaded["tables"]["body"]) == 1
    assert len(loaded["tables"]["quarantine"]) == 1

    comparison = write_external_aero_comparison(
        spec,
        tmp_path,
        lambda _mach, _alpha: {
            "CL": 0.36,
            "CD": 0.026,
            "CM": [0.0, 0.02, 0.0],
            "x_ref_m": 0.8,
        },
        concept,
    )
    assert comparison["gating"] is False
    assert comparison["scoring"] == "refused"
    assert comparison["rows"][0]["moment_comparable"] is False
    assert comparison["summary"]["quarantined_row_count"] == 1

    with (concept / "aero_table" / "body.csv").open("a", encoding="utf-8") as stream:
        stream.write("tampered\n")
    with pytest.raises(ValueError, match="hash mismatch"):
        load_external_aero_table(spec, concept)


def test_aero_table_pointer_rejects_validation_role_and_escape():
    with pytest.raises(ValidationError):
        VehicleSpec.model_validate(
            {
                "aero_table": {
                    "id": "bad",
                    "role": "validation",
                    "manifest": "aero_table/manifest.yaml",
                    "source_sha256": "1" * 64,
                }
            }
        )
    with pytest.raises(ValidationError, match="inside the source concept"):
        VehicleSpec.model_validate(
            {
                "aero_table": {
                    "id": "bad",
                    "role": "design_calibration",
                    "manifest": "../truth.yaml",
                    "source_sha256": "1" * 64,
                }
            }
        )
