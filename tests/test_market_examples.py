"""Installed package entry points and the independent, JSON-only consumption path."""

import json
import shutil
import subprocess
import sys
from decimal import Decimal
from hashlib import sha256
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ([], "收盘 21  MA5 18.20000000  MA20 10.55000000  5日收益 0.40000000"),
        (["--day", "40", "--delta", "5"], "MA20 35.75000000  5日收益 0.00000000"),
    ],
)
def test_demo(tmp_path, args, expected):
    output = subprocess.check_output(
        [sys.executable, "-IB", "-m", "datax.demo", *args], text=True, cwd=tmp_path
    )
    assert expected in output
    assert "被拒绝" in output and "MA20 None，有效 19/20" in output
    assert not list(tmp_path.iterdir())


def test_four_frozen_records_match_the_actual_pipeline(tmp_path):
    output = subprocess.check_output(
        [sys.executable, "-IB", str(ROOT / "examples/contracts.py"), "--check"],
        text=True,
        cwd=tmp_path,
    )
    assert output.count(" OK") == 4


def test_example_check_rejects_booleans_in_numeric_fields(tmp_path):
    examples = shutil.copytree(ROOT / "examples", tmp_path / "examples")
    snapshot = examples / "v1/snapshot.json"
    payload = json.loads(snapshot.read_text(encoding="utf-8"))
    payload["dataset_version"] = True
    snapshot.write_text(json.dumps(payload), encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-IB", str(examples / "contracts.py"), "--check"],
        text=True,
        capture_output=True,
        cwd=tmp_path,
    )
    assert result.returncode != 0 and "fixture mismatch: snapshot" in result.stderr


def test_can_verify_references_and_hand_math_from_json_alone():
    folder = ROOT / "examples/v1"

    def load(name):
        payload = json.loads((folder / f"{name}.json").read_text(encoding="utf-8"))
        assert payload["sample_version"] == "synthetic.v1"
        assert payload["contract_version"] == "research.draft.1"
        assert (payload["dataset_id"], payload["dataset_version"]) == ("demo.daily", 1)
        return payload

    snap = load("snapshot")
    metric = load("metric_result")
    evidence = load("evidence_reference")
    changes = load("change_manifest")
    assert changes["cursor_from"] == evidence["snapshot"] == snap["previous"]
    assert changes["cursor_to"] == metric["snapshot"] == snap["reference"]
    assert metric["source_reference"] == snap["reference"]
    assert metric["definition"]["parameters"]["window"] == len(metric["inputs"]) == 5
    assert metric["value"] == "18.20000000"
    closes = [Decimal(i["close"]) for i in metric["inputs"]]
    assert sum(closes) / 5 == Decimal(metric["value"])
    assert all(i["available_at"] <= metric["computed_at"] for i in metric["inputs"])
    assert metric["computed_at"] <= metric["published_at"] <= snap["as_of"]
    raw = evidence["raw_utf8"].encode()
    assert sha256(raw).hexdigest() == evidence["raw_digest"]
    assert json.loads(raw)[evidence["locator"]["field"]] == 20
    change = changes["changes"][0]
    for key in ("revision", "raw_digest", "close"):
        assert change["before"][key] == evidence[key]
        assert change["after"][key] == metric["inputs"][-1][key]
