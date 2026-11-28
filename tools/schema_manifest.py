"""Create the reviewable hash manifest after importing and generating a release bundle."""
import argparse
import hashlib
import json
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("bundle", type=Path)
parser.add_argument("--source", required=True, help="Non-secret export reference or official versioned URL")
parser.add_argument("--compiler", required=True, help="Exact protoc version")
args = parser.parse_args()
files = {p.relative_to(args.bundle).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
         for p in sorted(args.bundle.rglob("*")) if p.suffix in {".proto", ".py"}}
print(json.dumps({"version": "3.0.4.4", "source": args.source, "compiler": args.compiler,
                  "sha256": files}, indent=2))
