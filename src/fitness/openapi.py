"""Print the OpenAPI contract: `python -m fitness.openapi > docs/openapi.json`."""

import json

from fitness.app import create_app

if __name__ == "__main__":
    print(json.dumps(create_app().openapi(), indent=2))
