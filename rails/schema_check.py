"""rails/schema_check.py — validate a request body against PayPal's own OpenAPI spec.

The spec is vendored, unmodified, in vendor/paypal/ (Apache-2.0, github.com/paypal/paypal-rest-api-specifications,
commit 7bbed782c3; sha256 in vendor/paypal/SOURCE.md). Only the JSON-Schema subset that spec uses for request
bodies is implemented: $ref, allOf, type, required, properties, items, maxItems, maxLength, minLength, pattern,
enum and readOnly. Unknown keys are reported, so a typo never reaches the API. Stdlib only.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

SPEC_DIR = Path(__file__).resolve().parent.parent / "vendor" / "paypal"
_cache: dict[str, dict] = {}


def _root(spec: str) -> dict:
    if spec not in _cache:
        _cache[spec] = json.loads((SPEC_DIR / spec).read_text(encoding="utf-8"))
    return _cache[spec]


def _resolve(spec: str, ref: str) -> dict:
    if not ref.startswith("#/"):
        raise ValueError(f"external $ref not supported: {ref}")
    node = _root(spec)
    for part in ref[2:].split("/"):
        node = node[part]
    return node


def _known(spec: str, schema: dict, acc: set | None = None) -> set:
    acc = set() if acc is None else acc
    if "$ref" in schema:
        return _known(spec, _resolve(spec, schema["$ref"]), acc)
    acc.update(schema.get("properties", {}))
    for sub in schema.get("allOf", []):
        _known(spec, sub, acc)
    return acc


def _v(spec, inst, schema, path, errs, request, top=True, open_paths=()):
    if request and schema.get("readOnly"):
        errs.append(f"{path}: readOnly field in a request")
        return
    if "oneOf" in schema or "anyOf" in schema:
        errs.append(f"{path}: oneOf/anyOf not supported by schema_check")
        return
    if "$ref" in schema:
        return _v(spec, inst, _resolve(spec, schema["$ref"]), path, errs, request, top, open_paths)
    for sub in schema.get("allOf", []):
        _v(spec, inst, sub, path, errs, request, False, open_paths)
    t = schema.get("type")
    props = schema.get("properties", {})
    if t == "object" or props or "required" in schema or ("allOf" in schema and isinstance(inst, dict)):
        if not isinstance(inst, dict):
            errs.append(f"{path}: expected object")
            return
        for r in schema.get("required", []):
            if r not in inst:
                errs.append(f"{path}.{r}: required")
        for k, val in inst.items():
            if k in props:
                _v(spec, val, props[k], f"{path}.{k}", errs, request, True, open_paths)
        if top and not any(path.startswith(o) for o in open_paths):
            known = _known(spec, schema)
            for k in inst:
                if k not in known:
                    errs.append(f"{path}.{k}: unknown property")
    elif t == "array":
        if not isinstance(inst, list):
            errs.append(f"{path}: expected array")
            return
        if "maxItems" in schema and len(inst) > schema["maxItems"]:
            errs.append(f"{path}: more than {schema['maxItems']} items")
        for i, item in enumerate(inst):
            _v(spec, item, schema.get("items", {}), f"{path}[{i}]", errs, request, True, open_paths)
    elif t == "string":
        if not isinstance(inst, str):
            errs.append(f"{path}: expected string")
            return
        if "maxLength" in schema and len(inst) > schema["maxLength"]:
            errs.append(f"{path}: longer than {schema['maxLength']}")
        if "minLength" in schema and len(inst) < schema["minLength"]:
            errs.append(f"{path}: shorter than {schema['minLength']}")
        if "pattern" in schema and not re.search(schema["pattern"], inst):
            errs.append(f"{path}: does not match {schema['pattern']}")
        if "enum" in schema and inst not in schema["enum"]:
            errs.append(f"{path}: not in enum")
    elif t == "boolean":
        if not isinstance(inst, bool):
            errs.append(f"{path}: expected boolean")


def validate(instance, schema_name: str, spec: str = "invoicing_v2.json", request: bool = True,
             open_paths: tuple = ()) -> list[str]:
    """Return the list of violations ([] = valid) of `instance` against components.schemas[schema_name].
    Paths in `open_paths` (e.g. "$.webhook_event") accept properties the spec does not list."""
    errs: list[str] = []
    _v(spec, instance, {"$ref": f"#/components/schemas/{schema_name}"}, "$", errs, request, True, tuple(open_paths))
    return errs
