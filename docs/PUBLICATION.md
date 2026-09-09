# Publication policy

This public branch begins with a curated root commit. Earlier local development history, raw execution records, account/session snapshots and internal planning or learning notes are not part of its ancestry.

Included: application code, schema migrations, fixed evaluation catalogs, tests, explicitly artificial parser fixtures, dependency locks, local-only configuration examples, concise documentation and reviewed screenshots/video of synthetic UI data.

Excluded: real `.env` files, provider keys, authentication storage/cookies, traces, raw evaluation reports, backups, local database files, absolute workstation paths, private notes and generated build/cache folders. Public local fixture credentials are intentionally present in `.env.example`, Docker Compose and the test identity realm; they are not deployment credentials.

Run `python ops/check_public_release.py` before committing and `python ops/check_public_release.py --history` against the public branch after committing. The check rejects excluded paths and common credential/private-path patterns without printing matched values. A separate Gitleaks scan was used during initial publication. These checks reduce accidental disclosure; they are not proof that every possible secret can be detected.

Publish only the public branch. Do not push private development branches, old tags, `--all` or `--mirror` from a repository that also contains private local history. CI does not upload raw trace or authentication artifacts.

The recorded UI clip is silent and captioned, uses stored synthetic data, and avoids the credential-entry screen. No new model call or shipment is implied by the clip. Full personal work logs remain local.
