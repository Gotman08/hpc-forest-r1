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


# ROMEO, job 852277: a complete Ergo code proposal closed once too often, `}]}}`.
SURPLUS = json.dumps({"hypothesis": "MR=4 x NR=2.", "files": [{"path": "src/kernel.c", "content": "int x;\n"}],
                      "memory_lessons": [{"claim": "B reuse.", "evidence_ids": ["baseline-e1"]}]}) + "}"


def test_observed_surplus_closer_has_the_reported_fault():
    with pytest.raises(json.JSONDecodeError, match="Extra data"):
        json.loads(SURPLUS, strict=False)
    assert SURPLUS.endswith("}]}}")


@pytest.mark.parametrize("raw,expected", [
    (SURPLUS, json.loads(SURPLUS[:-1])),
    ('{"a": [1]}]', {"a": [1]}),
    ('{"a": "x"}\n}\n', {"a": "x"}),
    ('{"a": "x"}}' + "</｜DSML｜ parameter>", {"a": "x"}),
    ('{"a": "x","\n  "b": "y"}}', {"a": "x", "b": "y"}),
])
def test_surplus_closers_are_dropped(tmp_path, raw, expected):
    assert _read(tmp_path, raw) == expected


@pytest.mark.parametrize("raw", [
    '{"a": "x"}{"b": 1}',
    '{"a": "x"}} trailing',
    '{"a": "x"}},',
    '["a"]]',
    '{"a": "x"}{',
])
def test_other_trailing_content_stays_refused(tmp_path, raw):
    with pytest.raises(json.JSONDecodeError):
        _read(tmp_path, raw)


# ROMEO, job 852277 (final assembly): `,"` lost between a closed array and the next
# name, and the object closed once too often.
MISSING = ('{"hypothesis": "Integration.", "files": [{"path": "src/kernel.c", "content": '
           '"    matmul_scalaire(n, a, b, c);\\n}\\n"}]notes": "This is a controlled integration.", '
           '"memory_lessons": [{"claim": "T1 tile.", "evidence_ids": ["e4d0cce922ab4c99"]}]}}')


def test_observed_missing_separator_has_the_reported_fault():
    with pytest.raises(json.JSONDecodeError, match="Expecting ',' delimiter"):
        json.loads(MISSING, strict=False)


@pytest.mark.parametrize("raw,expected", [
    (MISSING, {"hypothesis": "Integration.",
               "files": [{"path": "src/kernel.c", "content": "    matmul_scalaire(n, a, b, c);\n}\n"}],
               "notes": "This is a controlled integration.",
               "memory_lessons": [{"claim": "T1 tile.", "evidence_ids": ["e4d0cce922ab4c99"]}]}),
    ('{"a": {"b": 1}c": 2}', {"a": {"b": 1}, "c": 2}),
    ('{"a": [1]\n  c": 2}', {"a": [1], "c": 2}),
    ('{"code": "v[i]n\\":", "a": [1]c": 2}', {"code": 'v[i]n":', "a": [1], "c": 2}),
])
def test_missing_member_separator_is_restored(tmp_path, raw, expected):
    assert _read(tmp_path, raw) == expected


@pytest.mark.parametrize("raw,expected", [
    ('{"a]b": 1}', {"a]b": 1}),
    ('{"a": "x]y\\": 1"}', {"a": 'x]y": 1'}),
    ('{"code": "v[i]n\\":"}', {"code": 'v[i]n":'}),
])
def test_valid_brackets_before_names_are_untouched(tmp_path, raw, expected):
    assert _read(tmp_path, raw) == expected


@pytest.mark.parametrize("raw", [
    '{"a": [1]c: 2}',
    '{"a": [1]"c" 2}',
    '{"a": "x"c": 2}',
    '{"a": [1]1c": 2}',
])
def test_other_missing_separators_stay_refused(tmp_path, raw):
    with pytest.raises(json.JSONDecodeError):
        _read(tmp_path, raw)


# ROMEO, job 852912_18 (Mother investigation): a whole answer, a Markdown rule,
# then a rewritten copy of the same object without its closing brace, then a
# second rule. The mission ended on "Extra data".
REWRITTEN = {"observations": "Baseline 1.754 s, k loop 99.5 %.", "hypotheses": "H1 latency bound.",
             "missing_information": "L3 size.", "next_measurements": "Runtime of each variant."}
REPEATED = (json.dumps(FIELDS, indent=2) + "\n\n---\n\n"
            + json.dumps(REWRITTEN, indent=2)[:-2].replace("{\n  ", "{", 1) + "\n---")


def test_observed_repeated_answer_has_the_reported_fault():
    with pytest.raises(json.JSONDecodeError, match="Extra data: line 8 column 1"):
        json.loads(REPEATED, strict=False)
    assert REPEATED.endswith('variant."\n---') and REPEATED.count("\n---") == 2


@pytest.mark.parametrize("raw,expected", [
    (REPEATED, FIELDS),
    (json.dumps(FIELDS) + "\n\n---\n\n" + json.dumps(REWRITTEN), FIELDS),
    ('{"a": "x"}\n---\n{"a": "y"', {"a": "x"}),
    ('{"a": "x"}\n---\n{"a": {"b": 1}', {"a": "x"}),
    ('{"a": "x"}\n***\n{"a": "y"}', {"a": "x"}),
    ('{"a": "x", "b": [1]}\r\n\r\n_____\r\n\r\n{"b": [2], "a": "y"}\n', {"a": "x", "b": [1]}),
    ('{"a": "x"}\n---\n{"a": "y"}</｜DSML｜ parameter>', {"a": "x"}),
    ('{"a": "x","\n  "b": "y"}\n---\n{"a": "z", "b": "w"}', {"a": "x", "b": "y"}),
])
def test_repeated_answer_after_a_rule_keeps_the_first(tmp_path, raw, expected):
    assert _read(tmp_path, raw) == expected


@pytest.mark.parametrize("raw", [
    '{"a": "x"}\n---\n{"b": 1}',
    '{"a": "x"}\n---\n{"a": "y", "b": 1}',
    '{"a": "x"}\n---\n{"a": "y"}\nmore',
    '{"a": "x"}\n---\n{"a": "y',
    '{"a": "x"}\n---\n{"a": "y"\n---\nmore',
    '{"a": "x", "b": 1}\n---\n{"a": "y"\n---',
    '{"a": "x"}\n---\nThe answer above is final.',
    '{"a": "x"}\n-- \n{"a": "y"}',
    '{"a": "x"} --- {"a": "y"}',
    '{"a": "x"}\nNote ---\n{"a": "y"}',
    '{"a": "x"}\n---\n["a"]',
])
def test_other_repeated_content_stays_refused(tmp_path, raw):
    with pytest.raises(json.JSONDecodeError):
        _read(tmp_path, raw)
