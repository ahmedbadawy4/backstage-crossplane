"""Cross-checks that keep the Crossplane APIs, the Backstage templates and the docs in step.

Two commands:

    python scripts/platformcheck.py check [--root .] [--backstage-schemas DIR]
    python scripts/platformcheck.py assert-render RENDERED.yaml EXPECT.yaml

`check` needs no cluster and no network. It reads the files of the repository and
reports every problem it finds, so one run shows the whole list.

`assert-render` compares the output of `crossplane composition render` with a list
of expectations (see crossplane/tests/).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft7Validator, Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT7

Json = Any

_EXPRESSION = re.compile(r"\$\{\{\s*(.*?)\s*\}\}")
_SIMPLE = re.compile(r"^(parameters|values)\.([A-Za-z0-9_]+)(?:\s*\|\s*(dump))?$")


def load_docs(path: Path) -> list[dict[str, Any]]:
    """Read every YAML document of a file, skipping empty ones."""
    with path.open(encoding="utf-8") as handle:
        return [doc for doc in yaml.safe_load_all(handle) if isinstance(doc, dict)]


# --- the Crossplane APIs -----------------------------------------------------


@dataclass(frozen=True)
class Xrd:
    """What the checks need to know about a CompositeResourceDefinition."""

    kind: str
    group: str
    versions: tuple[str, ...]
    default_composition: str | None
    schema: dict[str, Any]
    directory: Path

    @property
    def spec_schema(self) -> dict[str, Any]:
        spec: dict[str, Any] = self.schema.get("properties", {}).get("spec", {})
        return spec


def load_xrds(root: Path) -> tuple[dict[str, Xrd], list[str]]:
    """Return the XRDs by kind, and the problems found while reading them."""
    xrds: dict[str, Xrd] = {}
    problems: list[str] = []
    for path in sorted((root / "crossplane" / "apis").glob("*/definition.yaml")):
        docs = [d for d in load_docs(path) if d.get("kind") == "CompositeResourceDefinition"]
        if len(docs) != 1:
            problems.append(f"{path}: expected exactly one CompositeResourceDefinition")
            continue
        spec = docs[0]["spec"]
        served = [v for v in spec["versions"] if v.get("served")]
        if not served:
            problems.append(f"{path}: no served version")
            continue
        kind = spec["names"]["kind"]
        xrds[kind] = Xrd(
            kind=kind,
            group=spec["group"],
            versions=tuple(v["name"] for v in served),
            default_composition=(spec.get("defaultCompositionRef") or {}).get("name"),
            schema=served[-1]["schema"]["openAPIV3Schema"],
            directory=path.parent,
        )
    return xrds, problems


def check_apis(root: Path, xrds: dict[str, Xrd]) -> list[str]:
    """Each XRD needs one pipeline composition that points back at it and uses known functions."""
    problems: list[str] = []
    functions = {d["metadata"]["name"] for d in load_docs(root / "crossplane" / "install" / "functions.yaml")}
    for xrd in xrds.values():
        path = xrd.directory / "composition.yaml"
        if not path.exists():
            problems.append(f"{xrd.directory}: no composition.yaml for {xrd.kind}")
            continue
        for comp in load_docs(path):
            name = comp["metadata"]["name"]
            ref = comp["spec"]["compositeTypeRef"]
            api_versions = {f"{xrd.group}/{v}" for v in xrd.versions}
            if ref["kind"] != xrd.kind or ref["apiVersion"] not in api_versions:
                problems.append(f"{path}: compositeTypeRef {ref['apiVersion']} {ref['kind']} does not match the XRD")
            if comp["spec"].get("mode") != "Pipeline":
                problems.append(f"{path}: mode must be Pipeline")
            if xrd.default_composition != name:
                problems.append(f"{path}: the XRD's defaultCompositionRef is {xrd.default_composition}, not {name}")
            for step in comp["spec"]["pipeline"]:
                function = step["functionRef"]["name"]
                if function not in functions:
                    problems.append(f"{path}: step {step['step']} uses {function}, which install/functions.yaml lacks")
    return problems


# --- examples ----------------------------------------------------------------


def unknown_fields(schema: dict[str, Any], value: Json, path: str = "") -> list[str]:
    """Fields in `value` that the schema does not declare. Kubernetes would drop them silently."""
    problems: list[str] = []
    if isinstance(value, dict) and schema.get("properties") is not None:
        for key, item in value.items():
            if key not in schema["properties"]:
                problems.append(f"{path}.{key}: not in the schema")
            else:
                problems += unknown_fields(schema["properties"][key], item, f"{path}.{key}")
    elif isinstance(value, list) and isinstance(schema.get("items"), dict):
        for index, item in enumerate(value):
            problems += unknown_fields(schema["items"], item, f"{path}[{index}]")
    return problems


def validate_spec(xrd: Xrd, spec: Json) -> list[str]:
    """Check an XR spec against the XRD schema: types, enums, bounds, required and unknown fields."""
    problems: list[str] = []
    for error in Draft202012Validator(xrd.spec_schema).iter_errors(spec):
        where = ".".join(str(part) for part in error.path)
        problems.append(f"spec.{where}: {error.message}" if where else f"spec: {error.message}")
    return problems + [f"spec{p}" for p in unknown_fields(xrd.spec_schema, spec)]


def check_examples(root: Path, xrds: dict[str, Xrd]) -> list[str]:
    problems: list[str] = []
    seen: set[str] = set()
    examples = root / "crossplane" / "examples"
    for path in sorted(examples.glob("*.yaml")):
        for doc in load_docs(path):
            xrd = xrds.get(doc.get("kind", ""))
            if xrd is None:
                problems.append(f"{path}: kind {doc.get('kind')} has no XRD")
                continue
            seen.add(xrd.kind)
            problems += [f"{path}: {p}" for p in validate_spec(xrd, doc.get("spec", {}))]
        if not (root / "crossplane" / "tests" / f"{path.stem}.expect.yaml").exists():
            problems.append(f"{path}: no crossplane/tests/{path.stem}.expect.yaml")
    for kind in sorted(set(xrds) - seen):
        problems.append(f"no example for {kind}")
    for path in sorted((examples / "invalid").glob("*.yaml")):
        if "# expect-error:" not in path.read_text(encoding="utf-8"):
            problems.append(f"{path}: add a line '# expect-error: <text>' saying why it must fail")
    return problems


# --- Backstage templates -----------------------------------------------------


def parameter_schema(template: dict[str, Any]) -> dict[str, Any]:
    """Merge the pages of a template's form into one JSON Schema."""
    properties: dict[str, Any] = {}
    required: list[str] = []
    for page in template["spec"]["parameters"]:
        properties.update(page.get("properties", {}))
        required += page.get("required", [])
    return {"type": "object", "properties": properties, "required": required}


def sample_value(schema: dict[str, Any]) -> Json:
    """A plausible form value: default, then first example, then first enum value, then the type's zero."""
    if "default" in schema:
        return schema["default"]
    if schema.get("examples"):
        return schema["examples"][0]
    if "enum" in schema:
        return schema["enum"][0]
    kind = schema.get("type")
    if kind == "integer" or kind == "number":
        return schema.get("minimum", 0)
    if kind == "boolean":
        return False
    if kind == "array":
        return []
    return "sample"


def evaluate(expression: str, context: dict[str, Any]) -> Json:
    """Evaluate `parameters.x`, `values.x` or `values.x | dump`. Nothing else is supported."""
    match = _SIMPLE.match(expression)
    if match is None:
        raise ValueError(f"unsupported expression '${{{{ {expression} }}}}'")
    scope, name, dump = match.groups()
    if name not in context.get(scope, {}):
        raise ValueError(f"'{scope}.{name}' is not defined")
    value = context[scope][name]
    return json.dumps(value) if dump else value


def render_value(text: str, context: dict[str, Any]) -> Json:
    """Render a template string. A string that is one expression keeps the type of the value."""
    whole = _EXPRESSION.fullmatch(text.strip())
    if whole:
        return evaluate(whole.group(1), context)
    return _EXPRESSION.sub(lambda m: _as_text(evaluate(m.group(1), context)), text)


def _as_text(value: Json) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def render_skeleton(template: Path, step: dict[str, Any], sample: dict[str, Any]) -> list[tuple[Path, dict[str, Any]]]:
    """Render the files of a template's skeleton with sample form values. Raises ValueError on a bad expression."""
    values = {
        key: render_value(value, {"parameters": sample}) if isinstance(value, str) else value
        for key, value in step["input"]["values"].items()
    }
    documents: list[tuple[Path, dict[str, Any]]] = []
    for file in sorted((template.parent / step["input"]["url"]).rglob("*.yaml")):
        text = file.read_text(encoding="utf-8")
        rendered = _EXPRESSION.sub(lambda m: _as_text(evaluate(m.group(1), {"values": values})), text)
        documents += [(file, doc) for doc in yaml.safe_load_all(rendered) if isinstance(doc, dict)]
    return documents


def check_templates(root: Path, xrds: dict[str, Xrd]) -> tuple[list[str], list[dict[str, Any]]]:
    """Render every template with sample values and check the result against the API.

    Returns the problems and the rendered documents that are not Crossplane resources (the catalog entities).
    """
    problems: list[str] = []
    entities: list[dict[str, Any]] = []
    produced: set[str] = set()
    for path in sorted((root / "backstage" / "templates").glob("*/template.yaml")):
        template = load_docs(path)[0]
        schema = parameter_schema(template)
        sample = {name: sample_value(prop) for name, prop in schema["properties"].items()}
        problems += [
            f"{path}: sample form values: {e.message}" for e in Draft202012Validator(schema).iter_errors(sample)
        ]
        steps = [step for step in template["spec"]["steps"] if step["action"] == "fetch:template"]
        if len(steps) != 1:
            problems.append(f"{path}: expected exactly one fetch:template step")
            continue
        try:
            documents = render_skeleton(path, steps[0], sample)
        except (ValueError, KeyError, yaml.YAMLError) as error:
            problems.append(f"{path}: {error}")
            continue
        for file, doc in documents:
            xrd = xrds.get(doc.get("kind", ""))
            if xrd is None:
                entities.append(doc)
                continue
            produced.add(xrd.kind)
            problems += [f"{file}: {p}" for p in validate_spec(xrd, doc.get("spec", {}))]
            problems += drift(path, schema["properties"], xrd)
    problems += [f"no Backstage template produces {kind}" for kind in sorted(set(xrds) - produced)]
    return problems, entities


def drift(template: Path, form: dict[str, Any], xrd: Xrd) -> list[str]:
    """The form must not offer more than the API accepts. Compare the fields that have the same name."""
    problems: list[str] = []
    for name, api in xrd.spec_schema.get("properties", {}).items():
        field = form.get(name)
        if field is None:
            continue
        where = f"{template}: parameter '{name}'"
        if "enum" in api and not set(field.get("enum", api["enum"] + ["<any>"])) <= set(api["enum"]):
            problems.append(f"{where} offers values that {xrd.kind}.{name} does not accept")
        if "minimum" in api and field.get("minimum", float("-inf")) < api["minimum"]:
            problems.append(f"{where} allows values below the API minimum {api['minimum']}")
        if "maximum" in api and field.get("maximum", float("inf")) > api["maximum"]:
            problems.append(f"{where} allows values above the API maximum {api['maximum']}")
        if "minItems" in api and field.get("minItems", 0) < api["minItems"]:
            problems.append(f"{where} allows fewer than the API minimum of {api['minItems']} items")
        if "pattern" in api and field.get("pattern") != api["pattern"]:
            problems.append(f"{where} does not use the API's pattern")
        item_pattern = api.get("items", {}).get("pattern")
        if item_pattern and field.get("items", {}).get("pattern") != item_pattern:
            problems.append(f"{where} does not use the API's item pattern")
    return problems


# --- docs and Backstage schemas ----------------------------------------------


def check_docs(root: Path, xrds: dict[str, Xrd]) -> list[str]:
    """docs/platform-api.md must mention every API field."""
    path = root / "docs" / "platform-api.md"
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    problems = [] if path.exists() else [f"{path} is missing"]
    for xrd in xrds.values():
        for name in xrd.spec_schema.get("properties", {}):
            if f"`{name}`" not in text:
                problems.append(f"{path}: no mention of `{name}` ({xrd.kind})")
    return problems


def check_backstage_schemas(root: Path, schemas_dir: Path, rendered: list[dict[str, Any]]) -> list[str]:
    """Validate catalog entities and templates against Backstage's own JSON schemas."""
    schemas: dict[str, Any] = {}
    resources = []
    for file in sorted(schemas_dir.glob("*.json")):
        schema = json.loads(file.read_text(encoding="utf-8"))
        schemas[schema["$id"]] = schema
        resources.append((schema["$id"], Resource.from_contents(schema, default_specification=DRAFT7)))
    registry: Registry[Any] = Registry().with_resources(resources)
    prefixes = ("backstage.io", "scaffolder.backstage.io")
    entities: list[tuple[str, dict[str, Any]]] = []
    for path in sorted((root / "backstage").glob("**/*.yaml")):
        if "skeleton" in path.parts:
            continue
        entities += [(str(path), d) for d in load_docs(path) if str(d.get("apiVersion", "")).startswith(prefixes)]
    entities += [("a rendered skeleton", d) for d in rendered]
    problems: list[str] = []
    for source, entity in entities:
        version = entity["apiVersion"].split("/")[1].capitalize()
        schema_id = f"{entity['kind']}{version}"
        if schema_id not in schemas:
            problems.append(f"{source}: no Backstage schema {schema_id} was given")
            continue
        for error in Draft7Validator(schemas[schema_id], registry=registry).iter_errors(entity):
            problems.append(f"{source}: {entity['kind']} {entity.get('metadata', {}).get('name')}: {error.message}")
    return problems


# --- render assertions -------------------------------------------------------


def get_path(doc: Json, path: str) -> Json:
    """Follow a dotted path. Numbers index lists. Raise KeyError when the path is missing."""
    current = doc
    for part in path.split("."):
        if isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        elif isinstance(current, dict) and part in current:
            current = current[part]
        else:
            raise KeyError(path)
    return current


def assert_render(rendered: Path, expect: Path) -> list[str]:
    """Compare rendered resources with expectations of the form {kind, count} or {kind, path, equals}."""
    docs = load_docs(rendered)
    problems: list[str] = []
    for item in yaml.safe_load(expect.read_text(encoding="utf-8")):
        matches = [d for d in docs if d.get("kind") == item["kind"]]
        if "count" in item:
            if len(matches) != item["count"]:
                problems.append(f"expected {item['count']} {item['kind']}, found {len(matches)}")
            continue
        if len(matches) != 1:
            problems.append(f"{item['kind']} {item['path']}: expected one {item['kind']}, found {len(matches)}")
            continue
        try:
            actual = get_path(matches[0], item["path"])
        except KeyError:
            problems.append(f"{item['kind']} {item['path']}: missing, expected {item['equals']!r}")
            continue
        if actual != item["equals"] or type(actual) is not type(item["equals"]):
            problems.append(f"{item['kind']} {item['path']}: expected {item['equals']!r}, got {actual!r}")
    return problems


# --- entry point -------------------------------------------------------------


def run_checks(root: Path, schemas_dir: Path | None) -> list[str]:
    xrds, problems = load_xrds(root)
    problems += check_apis(root, xrds)
    problems += check_examples(root, xrds)
    template_problems, rendered = check_templates(root, xrds)
    problems += template_problems + check_docs(root, xrds)
    if schemas_dir is not None:
        problems += check_backstage_schemas(root, schemas_dir, rendered)
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check", help="cross-check the repository")
    check.add_argument("--root", type=Path, default=Path("."))
    check.add_argument("--backstage-schemas", type=Path, help="folder with Backstage's JSON schema files")
    render = sub.add_parser("assert-render", help="compare rendered resources with expectations")
    render.add_argument("rendered", type=Path)
    render.add_argument("expect", type=Path)
    args = parser.parse_args(argv)
    if args.command == "check":
        problems = run_checks(args.root, args.backstage_schemas)
        what = "platform check"
    else:
        problems = assert_render(args.rendered, args.expect)
        what = f"render check of {args.rendered.name}"
    for problem in problems:
        print(f"error: {problem}", file=sys.stderr)
    print(f"{what}: {'FAILED, ' + str(len(problems)) + ' problems' if problems else 'ok'}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
