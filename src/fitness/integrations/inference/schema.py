"""JSON Schema for tool parameters, shaped for models rather than for developers."""

from pydantic import BaseModel


def tool_parameters(args: type[BaseModel]) -> dict:
    return _for_model(args.model_json_schema())


def _order(name: str, required) -> int:
    """Sort key for a tool's properties. Servers that constrain output to the schema
    (llama.cpp grammars) accept properties only in schema order, so a model that writes
    "name" first can never add a "kcal" listed before it. Put first what a model
    naturally writes first: identity, then the rest as declared (sorting is stable)."""
    if name in ("name", "title", "kind", "category"):
        return 0
    if name.endswith("_id") or name in required:
        return 1
    return 2


def _for_model(schema: dict) -> dict:
    """Pydantic's JSON Schema, reduced to what a model needs: references inlined,
    "X or null" collapsed to X, and titles, null defaults and class docstrings dropped.
    Smaller prompts, and local models follow flat schemas more reliably. Properties are
    also reordered; see `_order`."""
    defs = schema.get("$defs", {})

    def walk(node, top=False):
        if isinstance(node, list):
            return [walk(n) for n in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            return walk(defs[node["$ref"].rsplit("/", 1)[-1]], top=True)
        node = dict(node)
        options = node.get("anyOf")
        if options and any(o == {"type": "null"} for o in options):
            rest = [o for o in options if o != {"type": "null"}]
            if len(rest) == 1:
                del node["anyOf"]
                node = {**rest[0], **node}
        out = {}
        for key, value in node.items():
            if key in ("title", "$defs") or (key == "default" and value is None):
                continue
            if key == "description" and top:
                continue  # a class docstring, written for developers
            if key == "properties":
                names = sorted(value, key=lambda n: _order(n, node.get("required", ())))
                out[key] = {name: walk(value[name]) for name in names}
            else:
                out[key] = walk(value)
        return out

    return walk(schema, top=True)
