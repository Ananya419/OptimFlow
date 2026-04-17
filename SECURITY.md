# Security Policy

## Reporting a vulnerability

If you discover a security issue in OptimFlow, please **do not open a public
issue**. Instead, email the maintainer directly:

- **Contact:** 159000468+shri-ram07@users.noreply.github.com
- **Subject:** "OptimFlow security: <one-line summary>"

Include (to the extent you can):

- A description of the vulnerability and its impact.
- Steps to reproduce — ideally a minimal proof-of-concept.
- Affected versions / commits / Cloud Run revisions.
- Your name/handle if you'd like to be credited in the CHANGELOG.

**Response times** (best-effort; solo maintainer):

| Severity      | Ack within | Patch target |
|---------------|:----------:|:------------:|
| Critical / RCE | 24 h      | 72 h         |
| High           | 48 h      | 1 week       |
| Medium / Low   | 1 week    | 2 weeks      |

## Supported versions

Only the latest release line is actively supported:

| Version | Supported |
|---------|:---------:|
| 1.1.x   | ✅ yes    |
| 1.0.x   | ❌ upgrade to 1.1.x |

## What we already do

OptimFlow's threat model, header policy, dependency scanning, and audit-log
design are documented in [`docs/SECURITY.md`](docs/SECURITY.md). In summary:

- **bcrypt-12** password hashing, **JWT (HS256)** short-lived tokens,
  sliding-window rate limiter on auth routes.
- **CSP + HSTS + 8 more headers** (see [`backend/security/headers.py`](backend/security/headers.py)).
- **Secret Manager** mount for JWT signing key; no secret in any image layer.
- **gitleaks** on every commit + in CI. **Trivy** filesystem scan in CI;
  SARIF uploaded to GitHub's Security tab.
- **Dependabot** weekly scans across pip / npm / docker / actions.
- **SBOM** (SPDX JSON) generated every CI run and published as an artifact.
- **Audit log** entries on every privileged write — see
  [`backend/core/logging.py`](backend/core/logging.py).

## Out of scope

- Reports based solely on the output of an automated scanner with no
  proof-of-impact.
- Issues in third-party services we depend on (Google Cloud, Gemini, FCM) —
  please report those directly to the vendor.
- Social engineering of the maintainer.

Thanks for helping keep OptimFlow safe.
