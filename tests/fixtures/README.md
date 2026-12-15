# Golden Fixtures

Files in this directory are **byte-identical behavioural contracts** pinned by
SHA-256 in `../fixture_checksums.sha256` and verified by
`../test_fixture_integrity.py`.

## Policy
1. Never edit a fixture file to make a failing test pass.
2. Treat a red golden test as a finding to report to the owner.
3. Only update a fixture and `../fixture_checksums.sha256` after explicit owner
   approval for an intentional behaviour change, and attach the diff to the PR.
