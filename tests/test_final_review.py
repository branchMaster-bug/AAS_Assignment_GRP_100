import hashlib
import json

from common import oltp
from common.util import pseudonymise
from orchestrate.run_pipeline import run_review


def test_reviewer_note_privacy(fresh):
    cfg = fresh["cfg"]

    result = run_review(
        cfg,
        "EMP-002",
        "manager",
        decision="SIGNED_OFF",
        note="Contact EMP-002 at qa@example.com",
        run_id=fresh["run_id"]
    )

    expected = pseudonymise(
        "Contact EMP-002 at [EMAIL]", cfg
    )

    # Verify exported JSON
    path = fresh["run_dir"] / "09_reviews_CASE-2.json"
    data = json.loads(path.read_text(encoding="utf-8"))

    assert data["reviews"][-1]["note"] == expected

    # Verify database storage
    con = oltp.connect(cfg)

    try:
        row = con.execute(
            "SELECT note FROM reviews WHERE plan_id=?",
            (result["plan_id"],)
        ).fetchone()

        assert row["note"] == expected
    finally:
        con.close()


def test_manifest_matches_final_artefacts(batch):
    run_dir = batch["run_dir"]

    manifest = json.loads(
        (run_dir / "07_manifest.json").read_text(
            encoding="utf-8"
        )
    )

    for artefact in manifest["artefacts"]:
        path = run_dir / artefact["file"]

        actual_hash = hashlib.sha256(
            path.read_bytes()
        ).hexdigest()

        assert actual_hash == artefact["sha256"], (
            f"Checksum mismatch: {artefact['file']}"
        )