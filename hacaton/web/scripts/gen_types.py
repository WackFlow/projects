"""Генерация TypeScript-типов из OpenAPI-схемы движка."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path
from typing import Any

WEB = Path(__file__).resolve().parents[1]
ENGINE = WEB.parent / "engine"
sys.path.insert(0, str(ENGINE))


def ts_type(schema: dict[str, Any], indent: int = 0) -> str:
    if not schema or not isinstance(schema, dict):
        return "unknown"
    if "$ref" in schema:
        return str(schema["$ref"]).rsplit("/", 1)[-1]
    if "anyOf" in schema:
        return " | ".join(_dedupe([ts_type(item, indent) for item in schema["anyOf"]]))
    if "enum" in schema:
        return " | ".join(json.dumps(v, ensure_ascii=False) for v in schema["enum"])
    kind = schema.get("type")
    if isinstance(kind, list):
        return " | ".join(ts_type({**schema, "type": k}, indent) for k in kind)
    if kind == "string":
        return "string"
    if kind in {"integer", "number"}:
        return "number"
    if kind == "boolean":
        return "boolean"
    if kind == "null":
        return "null"
    if kind == "array":
        return f"{ts_type(schema.get('items', {}), indent)}[]"
    if kind == "object" or "properties" in schema:
        props = schema.get("properties") or {}
        if not props:
            additional = schema.get("additionalProperties")
            if isinstance(additional, dict):
                return f"Record<string, {ts_type(additional, indent)}>"
            return "Record<string, unknown>"
        lines = ["{"]
        pad = "  " * (indent + 1)
        for name, prop in props.items():
            optional = name not in set(schema.get("required") or [])
            key = (
                name
                if name.replace("_", "").isalnum()
                else json.dumps(name, ensure_ascii=False)
            )
            lines.append(
                f"{pad}{key}{'?' if optional else ''}: {ts_type(prop, indent + 1)};"
            )
        lines.append("  " * indent + "}")
        return "\n".join(lines)
    return "unknown"


def _dedupe(values: list[str]) -> list[str]:
    result: list[str] = []
    for value in values:
        if value not in result:
            result.append(value)
    return result


def generate() -> str:
    from app.main import app

    schema = app.openapi()
    components = schema.get("components", {}).get("schemas", {})
    lines = [
        "// Сгенерировано из OpenAPI движка (web/scripts/gen_types.py).",
        "/* eslint-disable */",
        "/* biome-ignore-all lint: автогенерация */",
        "",
    ]
    for name in sorted(components):
        if name in {"ValidationError", "HTTPValidationError"}:
            continue
        body = ts_type(components[name], 0)
        if body.startswith("{"):
            lines.append(f"export interface {name} {body}")
        else:
            lines.append(f"export type {name} = {body};")
        lines.append("")
    paths = schema.get("paths", {})
    lines.append("export interface ApiPaths {")
    for path, methods in sorted(paths.items()):
        for method in sorted(methods):
            if method in {"get", "post", "put", "patch", "delete"}:
                operation_id = methods[method].get("operationId", "")
                if operation_id:
                    lines.append(f"  {json.dumps(operation_id)}: {json.dumps(path)};")
    lines.append("}")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    target = WEB / "src" / "api-types.ts"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(generate(), encoding="utf-8")
    print(f"Сгенерировано: {target}")
