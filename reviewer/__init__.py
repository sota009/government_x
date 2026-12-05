"""Automatic, independent review of factory pull requests.

Finds open pull requests on GitHub by itself, has the Codex CLI judge each new
head commit from the diff and the original issue, and records the verdict as a
pull request comment. It never checks out or runs pull request content, never
merges, and the model never receives GitHub credentials.
"""
