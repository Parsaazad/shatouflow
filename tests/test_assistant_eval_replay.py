"""Replays the 321 recorded real-model outputs (fixtures) through the deterministic resolver. No network."""
import json
import os
import sys

import pytest

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

import assistant_eval_cases as C  # noqa: E402
from eval_assistant_nlu import check  # noqa: E402

OUT = json.load(open(os.path.join(HERE, "fixtures", "assistant_v6_model.json"), encoding="utf-8"))


@pytest.mark.parametrize("case", C.CASES, ids=[str(i) for i in range(len(C.CASES))])
def test_recorded_model_case(case):
    assert check(case, OUT.get(case["text"])) == []
