"""Repair loop for factory pull requests (controller side).

One explicit pull request is inspected at its latest head SHA. A failed
`factory-ci` or a change request from a trusted reviewer becomes one fix
issue; the local worker takes that issue, lets the tool-less model produce an
app/-only change, and pushes it to the same pull request branch. Generation,
validation, writing and git are the runner's; nothing from the pull request
is ever executed on this machine.
"""

__version__ = "0.1.0"
