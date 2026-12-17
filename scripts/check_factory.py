"""Validate the sample against four local Open Factory Spec schemas, offline.

Run with python scripts/check_factory.py PATH/TO/open-factory-spec/schemas
in an environment with jsonschema and referencing. No runtime dependencies.
"""

import hashlib
import json
import sys
from pathlib import Path

# warpdotdev/open-factory-spec at b1eb020dfc8de1c475c6bfdc8d2a9b6274370785.
DIGESTS = {
    "factory": "22289c9635e508a0ba903f874441e344ada3ea1d974c027f8b63d61da2a2ec4d",
    "worker": "22eedc037b23962d0a9cba5c6f4808b8d9f225da9e639e05b8abc77bfe822739",
    "scorer": "9d9987075f232d837f9b9d23913bdfee9f4263f96bfc575a67a5f8665aa8c940",
    "common": "46faa1865fd5e493d53fa291c92b37a7a9a7a896f385669113e72e930696e12b",
}
FACTORY = Path(__file__).resolve().parents[1] / "docs" / "work-exchange" / "factory"


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate key in example")
    return result


def check(folder):
    from jsonschema import Draft202012Validator
    from referencing import Registry, Resource

    registry = Registry()
    specs = {}
    for name, sha in DIGESTS.items():
        file = name + ".schema.json"
        raw = (folder / file).read_bytes()
        if hashlib.sha256(raw).hexdigest() != sha:
            raise ValueError(f"Wrong upstream revision for {file}")
        specs[name] = json.loads(raw)
        Draft202012Validator.check_schema(specs[name])
        registry = registry.with_resource(file, Resource.from_contents(specs[name]))
    for path in sorted(FACTORY.rglob("*")):
        if path.is_symlink():
            raise ValueError("Unexpected symbolic link")
        if path.is_file():
            text = path.read_text(encoding="utf-8")
            if path.suffix == ".md":
                start, text, body = text.split("---\n", 2)
                if start or not body.strip():
                    raise ValueError("Expected frontmatter and a body")
            document = json.loads(text, object_pairs_hook=unique)
            Draft202012Validator(specs[path.stem], registry=registry).validate(document)
            print("Valid", path.relative_to(FACTORY))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    check(Path(sys.argv[1]))
