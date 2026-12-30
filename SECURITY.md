# Security policy

## Reporting a vulnerability

Please report vulnerabilities privately through
[GitHub private vulnerability reporting](https://github.com/skandvj/changesafety-py/security/advisories/new).
Do not open a public issue.

Include the affected commit, the steps to reproduce the problem, and its
impact. Use synthetic data in your report.

## Supported versions

ChangeSafety is pre-1.0. Only the latest commit on `main` receives fixes.

## Scope

[docs/threat-model.md](docs/threat-model.md) describes what ChangeSafety
protects against and the risks it accepts. In particular:

- Approved tests run with the privileges of the user running ChangeSafety.
  Execution is not a sandbox for untrusted code.
- Remote workers are trusted to report honest results.
- FailSpec containers are not a boundary for hostile code.

Reports that analysis executes code, that checks run without approval, or that
missing evidence produces PASS are in scope.
