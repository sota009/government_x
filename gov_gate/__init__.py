"""The government pack (gov/) in the normal issue -> runner -> repair -> review -> merge path.

  selection   which capabilities a spec issue selected (the intake's marker, known catalog ids only)
  prompts     the pack's stage instructions for those capabilities (spec / build / repair / review)
  observe     what the factory's own runtime (gov_api/) records when run with an app's declaration
  check       the pack's rules and gates on a candidate, as the check `ci-gov` (python3 -m ci.checks gov)
  hooks       the one-line calls the runner, the repair loop, the reviewer and the intake make

Everything here is code of the factory checkout. Of a candidate it only reads JSON files: it runs
no candidate code and opens no URL (the runtime it observes is the checkout's own, on loopback).
What an app writes about its own behaviour is never evidence of that behaviour.
"""
