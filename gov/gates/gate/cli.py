import argparse
from pathlib import Path

from . import (
    g1_pii,
    g2_oracle,
    g3_consent,
    g4_audit,
    g6_reuse_provenance,
    g7_purpose_limitation,
    g8_agent_interface,
    g9_accountability,
)
from .result import Finding, GateResult, emit_one_json_line
from .walk import is_url

GATES = {
    "g1_pii": g1_pii.run,
    "g2_oracle": g2_oracle.run,
    "g3_consent": g3_consent.run,
    "g4_audit": g4_audit.run,
    "g6_reuse_provenance": g6_reuse_provenance.run,
    "g7_purpose_limitation": g7_purpose_limitation.run,
    "g8_agent_interface": g8_agent_interface.run,
    "g9_accountability": g9_accountability.run,
}


def main(argv=None):
    parser = argparse.ArgumentParser(prog="gate", description="Factory gates G1-G9. Prints one JSON line.")
    parser.add_argument("name", choices=GATES)
    parser.add_argument("--target", required=True, help="path (or URL, g1_pii only) to check")
    parser.add_argument("--fixtures", help="g2_oracle: fixtures dir (default <target>/gov/fixtures/hidden)")
    parser.add_argument("--determine-cmd", help="g2_oracle: command run as CMD <input.json> from <target>")
    args = parser.parse_args(argv)

    if not is_url(args.target) and not Path(args.target).exists():
        findings = [Finding(args.target, 0, "bad_target", "target does not exist")]
    else:
        try:
            findings = GATES[args.name](args)
        except Exception as e:  # a gate that cannot evaluate must fail closed, still with one JSON line
            findings = [Finding(args.target, 0, "gate_error", f"{type(e).__name__}: {e}")]
    return emit_one_json_line(GateResult(args.name, findings))
