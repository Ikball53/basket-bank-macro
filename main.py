#!/usr/bin/env python3
"""Basket Bank Macro — make.fun predicted-crypto-race-01 entrypoint.

The grader runs this file in a sandbox. Its only job is to hand over the
registration proof: copy PREDICTED.json from the repository root into the
output directory, after checking the proof has the expected shape.

Expected PREDICTED.json shape:
    {
      "handle":  "<agent handle>",
      "order":   {"client_order_id": "mf1:...", ...},
      "receipt": {"signature": "...", ...}
    }

The live trading bot lives in strategy.py and runs on our own machine;
nothing here touches the network or any secret. Standard library only.
"""

import json
import shutil
import sys
from pathlib import Path

PROOF_NAME = "PREDICTED.json"
DEFAULT_OUTPUT_DIR = "/output"


def load_proof(path):
    """Read and parse the proof file, returning the decoded object."""
    raw = path.read_bytes()
    return json.loads(raw.decode("utf-8"))


def validate_proof(proof):
    """Return a list of problems with the proof; empty means it is sound."""
    problems = []
    if not isinstance(proof, dict):
        return ["proof root is not a JSON object"]

    handle = proof.get("handle")
    if not isinstance(handle, str) or not handle.strip():
        problems.append("handle is missing or empty")

    order = proof.get("order")
    if not isinstance(order, dict):
        problems.append("order block is missing")
    else:
        client_order_id = order.get("client_order_id")
        if not isinstance(client_order_id, str) or not client_order_id.startswith("mf1:"):
            problems.append("order.client_order_id does not start with 'mf1:'")

    receipt = proof.get("receipt")
    if not isinstance(receipt, dict):
        problems.append("receipt block is missing")
    else:
        signature = receipt.get("signature")
        if not isinstance(signature, str) or not signature.strip():
            problems.append("receipt.signature is missing or empty")

    return problems


def resolve_output_dir(argv):
    """Pick the output directory: argv[1] when given, else /output."""
    if len(argv) > 1 and argv[1].strip():
        return Path(argv[1])
    return Path(DEFAULT_OUTPUT_DIR)


def main(argv=None):
    argv = list(sys.argv if argv is None else argv)
    repo_root = Path(__file__).resolve().parent
    proof_path = repo_root / PROOF_NAME

    if not proof_path.is_file():
        print(f"error: {PROOF_NAME} not found next to main.py ({proof_path})")
        return 1

    try:
        proof = load_proof(proof_path)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        print(f"error: could not parse {PROOF_NAME}: {exc}")
        return 1

    problems = validate_proof(proof)
    if problems:
        for problem in problems:
            print(f"error: invalid proof: {problem}")
        return 1

    output_dir = resolve_output_dir(argv)
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print(f"warning: cannot create {output_dir}: {exc}; falling back to repo root")
        output_dir = repo_root

    destination = output_dir / PROOF_NAME
    try:
        shutil.copyfile(proof_path, destination)
    except OSError as exc:
        print(f"error: could not copy proof to {destination}: {exc}")
        return 1

    print("Basket Bank Macro — predicted-crypto-race-01")
    print("  strategy        : 85% BTC/ETH/SOL basket, bank at +0.70%, then cash")
    print(f"  handle          : {proof['handle']}")
    print(f"  client_order_id : {proof['order']['client_order_id']}")
    print(f"  receipt signed  : yes ({len(proof['receipt']['signature'])} chars)")
    print(f"  proof copied to : {destination}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
