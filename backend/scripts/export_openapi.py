"""Xuất đặc tả API ra docs/openapi.yaml: python -m scripts.export_openapi"""
from pathlib import Path

import yaml

from app.main import app

TARGET = Path(__file__).resolve().parents[2] / "docs" / "openapi.yaml"


def normalize_openapi(spec: dict) -> dict:
    """Chuẩn hóa OpenAPI để kết quả không phụ thuộc reason phrase của Python."""
    for path_item in spec.get("paths", {}).values():
        for operation in path_item.values():
            if not isinstance(operation, dict):
                continue

            responses = operation.get("responses", {})
            for response in responses.values():
                if (
                    isinstance(response, dict)
                    and response.get("description") == "Unprocessable Content"
                ):
                    response["description"] = "Unprocessable Entity"

    return spec


def render() -> str:
    spec = normalize_openapi(app.openapi())
    return yaml.safe_dump(spec, allow_unicode=True, sort_keys=False)


if __name__ == "__main__":
    TARGET.write_text(render(), encoding="utf-8")
