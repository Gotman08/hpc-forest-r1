"""Amazon Ergo answers that abandon a member start in the middle of an object.

Observed on ROMEO (job 852275, dsh-ergo-1m): a complete Mother investigation
whose first member ended in `caller.","<LF>  "hypotheses": ...`. The comma and
the lone quote open a member that never got a name, then the next real member
follows. json.loads refused the whole answer ("Expecting ':' delimiter") and the
investigation was lost. Only a lone quote followed by whitespace and a quoted
name with its colon is dropped. Every other structural fault stays refused.
"""
import json

import pytest

from hpc_forest.codex_mailbox import bounded_json

FIELDS = {"observations": "Entry point and its caller.", "hypotheses": "H1, recurrence dominates.",
          "missing_information": "Compiler identity.", "next_measurements": "Profile the hot loop."}
OBSERVED = ('{\n  "observations": "Entry point and its caller.","\n'
            '  "hypotheses": "H1, recurrence dominates.",\n'
            '  "missing_information": "Compiler identity.",\n'
            '  "next_measurements": "Profile the hot loop."\n}')


def _read(tmp_path, raw):
    path = tmp_path / "agent-result.json"
    path.write_bytes(raw.encode("utf-8"))
    return bounded_json(path, allow_json_fence=True)


def test_observed_answer_has_the_reported_fault():
    with pytest.raises(json.JSONDecodeError, match="Expecting ':' delimiter"):
        json.loads(OBSERVED, strict=False)


@pytest.mark.parametrize("raw,expected", [
    (OBSERVED, FIELDS),
    ('{"a": "x","\n "b": 1}', {"a": "x", "b": 1}),
    ('{"a": "x", "\t"b": [1], "c": {"d": "y"}}', {"a": "x", "b": [1], "c": {"d": "y"}}),
    ('{"a": "x","\n  "b": "y","\n  "c": "z"}', {"a": "x", "b": "y", "c": "z"}),
    ('{"a": "x","\n  "b": "y","}', {"a": "x", "b": "y"}),
    ('{"a": "x","\n  "b": "y"}</｜DSML｜ parameter>', {"a": "x", "b": "y"}),
])
def test_abandoned_member_start_is_dropped(tmp_path, raw, expected):
    assert _read(tmp_path, raw) == expected


@pytest.mark.parametrize("raw,expected", [
    ('{"a": "x,\\"\\n  \\"b\\": 1"}', {"a": 'x,"\n  "b": 1'}),
    ('{"a": "x", "b": ",\\"  \\"c\\":"}', {"a": "x", "b": ',"  "c":'}),
    (json.dumps(FIELDS, indent=2), FIELDS),
])
def test_valid_documents_are_untouched(tmp_path, raw, expected):
    assert _read(tmp_path, raw) == expected


@pytest.mark.parametrize("raw", [
    '{"a": "x","b": 1}x',
    '{"a": "x",""\n "b": 1}',
    '{"a": "x","\n "b" 1}',
    '{"a": "x","\n b: 1}',
    '{"a": "x"\n "b": 1}',
])
def test_other_faults_stay_refused(tmp_path, raw):
    with pytest.raises(json.JSONDecodeError):
        _read(tmp_path, raw)
