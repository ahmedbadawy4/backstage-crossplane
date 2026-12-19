import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml

import platformcheck as pc

ROOT = Path(__file__).parents[1]


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A copy of the repository files that the checks read, safe to break."""
    for folder in ("crossplane", "backstage", "docs"):
        shutil.copytree(ROOT / folder, tmp_path / folder)
    return tmp_path


def edit(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")


def test_the_repository_passes_its_own_checks() -> None:
    assert pc.run_checks(ROOT, None) == []


def test_unknown_fields_are_found_at_any_depth() -> None:
    schema = {"properties": {"a": {"properties": {"b": {}}}, "c": {"items": {"properties": {"d": {}}}}}}
    value = {"a": {"b": 1, "x": 2}, "c": [{"d": 1}, {"y": 1}], "z": 0}
    assert pc.unknown_fields(schema, value) == [
        ".a.x: not in the schema",
        ".c[1].y: not in the schema",
        ".z: not in the schema",
    ]


def test_sample_values_prefer_default_then_example_then_enum() -> None:
    assert pc.sample_value({"default": 3, "examples": [4], "enum": [5]}) == 3
    assert pc.sample_value({"examples": [4], "enum": [5]}) == 4
    assert pc.sample_value({"enum": [5, 6]}) == 5
    assert pc.sample_value({"type": "integer", "minimum": 20}) == 20
    assert pc.sample_value({"type": "boolean"}) is False
    assert pc.sample_value({"type": "array"}) == []
    assert pc.sample_value({"type": "string"}) == "sample"


def test_expressions_keep_types_and_render_text() -> None:
    context: dict[str, Any] = {
        "parameters": {"n": 5, "ok": True, "ids": ["a", "b"]},
        "values": {"ok": True, "ids": ["a", "b"]},
    }
    assert pc.render_value("${{ parameters.n }}", context) == 5
    assert pc.render_value("n is ${{ parameters.n }}", context) == "n is 5"
    assert pc.render_value("${{ parameters.ids }}", context) == ["a", "b"]
    assert pc.render_value("x: ${{ values.ids | dump }}", context) == 'x: ["a", "b"]'
    assert pc.render_value("ok: ${{ values.ok }}", context) == "ok: true"


@pytest.mark.parametrize("expression", ["${{ steps.x.output }}", "${{ values.a | upper }}", "${{ values.missing }}"])
def test_unsupported_or_unknown_expressions_fail_loudly(expression: str) -> None:
    with pytest.raises(ValueError, match=r"unsupported|not defined"):
        pc.render_value(expression, {"values": {"a": "x"}})


def test_an_example_that_breaks_the_api_is_reported(repo: Path) -> None:
    edit(repo / "crossplane/examples/postgres-dev.yaml", "size: small", "size: huge")
    problems = pc.run_checks(repo, None)
    assert any("postgres-dev.yaml" in p and "size" in p for p in problems)


def test_an_unknown_field_in_an_example_is_reported(repo: Path) -> None:
    edit(
        repo / "crossplane/examples/objectstore-dev.yaml",
        "  forceDestroy: true",
        "  forceDestroy: true\n  publicRead: true",
    )
    assert any("publicRead" in p for p in pc.run_checks(repo, None))


def test_a_form_that_offers_more_than_the_api_accepts_is_reported(repo: Path) -> None:
    edit(
        repo / "backstage/templates/request-postgres/template.yaml",
        "            - large\n",
        "            - large\n            - huge\n",
    )
    problems = pc.run_checks(repo, None)
    assert any("parameter 'size' offers values that PostgresInstance.size does not accept" in p for p in problems)


def test_a_form_that_loses_a_bound_is_reported(repo: Path) -> None:
    edit(repo / "backstage/templates/request-postgres/template.yaml", "          minimum: 20\n", "")
    assert any("below the API minimum" in p for p in pc.run_checks(repo, None))


def test_a_skeleton_with_an_unknown_value_is_reported(repo: Path) -> None:
    edit(repo / "backstage/templates/request-bucket/skeleton/xr.yaml", "values.region", "values.zone")
    assert any("'values.zone' is not defined" in p for p in pc.run_checks(repo, None))


def test_a_composition_with_an_unknown_function_is_reported(repo: Path) -> None:
    edit(repo / "crossplane/apis/objectstore/composition.yaml", "name: function-auto-ready", "name: function-auto-redy")
    assert any("function-auto-redy" in p for p in pc.run_checks(repo, None))


def test_a_composition_that_is_not_the_default_is_reported(repo: Path) -> None:
    edit(repo / "crossplane/apis/postgres/composition.yaml", "name: postgresinstance-aws", "name: other")
    assert any("defaultCompositionRef" in p for p in pc.run_checks(repo, None))


def test_an_undocumented_field_is_reported(repo: Path) -> None:
    docs = repo / "docs/platform-api.md"
    docs.write_text(docs.read_text(encoding="utf-8").replace("`storageGB`", "`storage`"), encoding="utf-8")
    assert any("`storageGB`" in p for p in pc.run_checks(repo, None))


def test_an_invalid_example_needs_a_reason(repo: Path) -> None:
    edit(repo / "crossplane/examples/invalid/postgres-bad-size.yaml", "# expect-error: size\n", "")
    assert any("expect-error" in p for p in pc.run_checks(repo, None))


def test_a_missing_expectation_file_is_reported(repo: Path) -> None:
    (repo / "crossplane/tests/postgres-prod.expect.yaml").unlink()
    assert any("postgres-prod.expect.yaml" in p for p in pc.run_checks(repo, None))


def write_docs(path: Path, docs: list[dict[str, Any]]) -> Path:
    path.write_text(yaml.safe_dump_all(docs), encoding="utf-8")
    return path


def write_list(path: Path, items: list[dict[str, Any]]) -> Path:
    path.write_text(yaml.safe_dump(items), encoding="utf-8")
    return path


def test_render_assertions_pass_and_fail(tmp_path: Path) -> None:
    rendered = write_docs(
        tmp_path / "r.yaml", [{"kind": "Instance", "spec": {"forProvider": {"multiAz": True, "ids": ["a", "b"]}}}]
    )
    good = write_list(
        tmp_path / "good.yaml",
        [
            {"kind": "Instance", "count": 1},
            {"kind": "Instance", "path": "spec.forProvider.multiAz", "equals": True},
            {"kind": "Instance", "path": "spec.forProvider.ids.1", "equals": "b"},
        ],
    )
    assert pc.assert_render(rendered, good) == []
    bad = write_list(
        tmp_path / "bad.yaml",
        [
            {"kind": "Instance", "count": 2},
            {"kind": "Instance", "path": "spec.forProvider.multiAz", "equals": False},
            {"kind": "Instance", "path": "spec.forProvider.missing", "equals": 1},
            {"kind": "Bucket", "path": "spec.x", "equals": 1},
        ],
    )
    problems = pc.assert_render(rendered, bad)
    assert len(problems) == 4
    assert "expected 2 Instance, found 1" in problems[0]
    assert "expected False, got True" in problems[1]
    assert "missing" in problems[2] and "found 0" in problems[3]


def test_render_assertions_compare_types(tmp_path: Path) -> None:
    rendered = write_docs(tmp_path / "r.yaml", [{"kind": "Instance", "spec": {"allocatedStorage": "20"}}])
    expect = write_list(tmp_path / "e.yaml", [{"kind": "Instance", "path": "spec.allocatedStorage", "equals": 20}])
    assert len(pc.assert_render(rendered, expect)) == 1


def test_command_line_exit_codes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert pc.main(["check", "--root", str(ROOT)]) == 0
    assert "platform check: ok" in capsys.readouterr().out
    rendered = write_docs(tmp_path / "r.yaml", [{"kind": "Instance"}])
    expect = write_list(tmp_path / "e.yaml", [{"kind": "Instance", "count": 3}])
    assert pc.main(["assert-render", str(rendered), str(expect)]) == 1
    captured = capsys.readouterr()
    assert "expected 3 Instance, found 1" in captured.err and "FAILED, 1 problems" in captured.out
