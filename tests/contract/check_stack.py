"""Contract between the production stack and the images it runs (C-pile).

The stack (``deploy/stack.yml``) passes variables and mounts secrets; each image reads them through
its pydantic settings class. This check runs each image and asks it for its settings, then compares
them with the stack as Docker reads it (``docker compose config``):

- every variable with the prefix of the service (``TEMPO_``, ``COACHBOX_``) is a field it reads;
- every mounted secret is declared by the stack and is a file the service reads
  (``/run/secrets/<prefix><field>``, or a field whose default is such a path);
- every required field has its variable or its secret.

The versions are those of the environment (``TEMPO_VERSION``, ``COACHBOX_VERSION``...), by default
the ones of ``deploy/.env.example``. Python standard library and Docker only.

    python tests/contract/check_stack.py [--env-file deploy/.env.example]
"""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STACK = ROOT / "deploy" / "stack.yml"
SETTINGS = {
    "api": "tempo.config:Settings",
    "worker": "tempo.worker.__main__:WorkerSettings",
    "migrate": "tempo.db.__main__:MigrationSettings",
    "coachbox": "coachbox.__main__:Settings",
}
"""Service of the stack -> its settings class in its image (``module:Class``)."""

SECRETS_DIR = "/run/secrets/"
DESCRIBE = """
import importlib, json, sys
out = {}
for spec in sys.argv[1:]:
    module, name = spec.split(":")
    settings = getattr(importlib.import_module(module), name)
    fields = settings.model_fields
    out[spec] = {
        "prefix": settings.model_config.get("env_prefix") or "",
        "required": sorted(n for n, f in fields.items() if f.is_required()),
        "fields": sorted(fields),
        "files": sorted(str(f.default) for f in fields.values()
                        if str(f.default).startswith("/run/secrets/")),
    }
print(json.dumps(out))
"""


def read_env(path: Path) -> dict[str, str]:
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.lstrip().startswith("#") and "=" in line:
            name, value = line.split("=", 1)
            values[name.strip()] = value.strip()
    return values


def run(command: list[str], env: dict[str, str] | None = None) -> dict:
    """The JSON printed by ``command``; its error output, and exit 1, if it fails."""
    done = subprocess.run(command, env=env, capture_output=True, text=True)
    if done.returncode:
        sys.exit(f"FAULT {' '.join(command[:2])}: {done.stderr.strip()}")
    return json.loads(done.stdout)


def stack(env: dict[str, str]) -> dict:
    return run(
        ["docker", "compose", "-p", "stack", "-f", str(STACK), "config", "--format", "json"], env
    )


def describe(image: str, specs: list[str]) -> dict:
    return run(
        ["docker", "run", "--rm", "--network", "none", "--entrypoint", "python", image,
         "-c", DESCRIBE, *specs]
    )


def check(config: dict, settings: dict[str, dict]) -> list[str]:
    """The faults of the stack against the settings of each service (empty: the contract holds)."""
    faults = []
    declared = set(config.get("secrets") or {})
    for service, spec in SETTINGS.items():
        if service not in config["services"]:
            faults.append(f"{service}: absent from the stack")
            continue
        definition = config["services"][service]
        described = settings[spec]
        prefix = described["prefix"].upper()
        fields = {f"{prefix}{field}".lower() for field in described["fields"]}
        readable = fields | {Path(file).name for file in described["files"]}
        environment = definition.get("environment") or {}
        mounted = []
        for secret in definition.get("secrets") or []:
            target = Path(secret.get("target") or secret["source"]).name
            mounted.append(target)
            if secret["source"] not in declared:
                faults.append(f"{service}: mounts {secret['source']}, absent from `secrets`")
            if target not in readable:
                faults.append(f"{service}: mounts {SECRETS_DIR}{target}, which {spec} does not read")
        for variable in environment:
            if prefix and variable.upper().startswith(prefix) and variable.lower() not in fields:
                faults.append(f"{service}: passes {variable}, which {spec} does not read")
        supplied = set(mounted) | {variable.lower() for variable in environment}
        for field in described["required"]:
            if f"{prefix}{field}".lower() not in supplied:
                faults.append(f"{service}: lacks {prefix}{field.upper()} (required by {spec})")
    return faults


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--env-file", type=Path, default=ROOT / "deploy" / ".env.example")
    args = parser.parse_args()
    env = {**read_env(args.env_file), **os.environ}
    config = stack(env)
    by_image: dict[str, list[str]] = {}
    for service, spec in SETTINGS.items():
        if service in config["services"]:
            by_image.setdefault(config["services"][service]["image"], []).append(spec)
    settings = {}
    for image, specs in by_image.items():
        print(f"reading the settings of {image}")
        settings |= describe(image, sorted(set(specs)))
    faults = check(config, settings)
    for fault in faults:
        print(f"FAULT {fault}")
    print(f"{len(SETTINGS)} services checked, {len(faults)} fault(s)")
    return 1 if faults else 0


if __name__ == "__main__":
    sys.exit(main())
