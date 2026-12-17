# Releasing

A release is a git tag. Pushing `v<version>` runs `.github/workflows/release.yml`, which:

1. checks that the tag, the package, `server.json` and `CHANGELOG.md` all name the same version, and that the
   plugin's manifest, pin and lock agree with each other (`scripts/release.py check`), and runs lint and the
   tests;
2. builds the package and publishes it to [PyPI](https://pypi.org/project/slicerbridge/) with trusted
   publishing, so no token is stored anywhere;
3. publishes `server.json` to the [MCP Registry](https://registry.modelcontextprotocol.io), logged in with the
   workflow's GitHub OIDC identity, which proves the `io.github.UnicornGraveyard` namespace;
4. creates the GitHub release with the built files and the version's CHANGELOG notes.

## Integrity checks before tagging

Use the reviewed, combined commit. Run `python -m pytest -q`, `ruff check .` and
`SLICERBRIDGE_SLICER_TESTS=1 python -m pytest -m slicer -rs`. Check the skip list.
The fast suite includes `test_release_verification_cli_and_mcp` with synthetic slicer responses.
The installed suite uses a painted plate and a plain plate in Snapmaker Orca.

For a distribution batch, convert into a clean destination. Then run
`slicerbridge verify out/Model --source Model.3mf --require-exact --json` per source.
Run `slicerbridge brand-check out/Model --require-exact --json` for targets that have a separate brand app.
Require exit 0, the full expected file and plate set, and original slices. Match the recorded SHA-256
values to the actual files being packaged. Check warnings, including any CLI overrides, in the native app.
A CLI slice cannot certify physical nozzle assignment, loaded filament or print quality.
Leave tagging to the maintainer after review and CI.

## Each release

1. Set the new version in `slicerbridge/__init__.py` and `server.json` (twice), and add its `CHANGELOG.md`
   section. `python scripts/release.py check <version>` says what's left; the tests check it too.
2. Run the slicer tests on a Mac with the slicers installed: `SLICERBRIDGE_SLICER_TESTS=1 pytest -m slicer`.
3. Commit, push, wait for CI, then tag and push the tag:
   ```bash
   git tag v0.2.0 && git push origin v0.2.0
   ```
4. Once the release workflow has finished and the version is on PyPI, move the Claude plugin to it. This sets
   the version in the plugin's manifest and `plugin/pyproject.toml`, and relocks `plugin/uv.lock` with every
   dependency at its newest release. The launch command in `plugin/.mcp.json` names no version: it runs what
   the lock says.
   ```bash
   python scripts/release.py plugin 0.2.0
   git commit -am "Plugin: run 0.2.0" && git push
   ```
   The directory picks the plugin up from `main`. Until this step the plugin keeps running the previous version:
   its lock can only name a version that's on PyPI.

A version number can be used on PyPI once only, even if that release is deleted.

## One-time setup (done once, by the account owner)

- **PyPI:** a PyPI account with two-factor authentication, and a *pending trusted publisher* for the project
  (Account settings, Publishing, Add a new pending publisher, GitHub): project `slicerbridge`, owner
  `UnicornGraveyard`, repository `SlicerBridge`, workflow `release.yml`, environment `pypi`. The first
  release then creates the project.
- **GitHub (optional):** the `pypi` environment is created by the first release. To have every PyPI publish
  wait for approval, add yourself as a required reviewer under Settings, Environments, `pypi`.
- **MCP Registry:** nothing. The workflow's OIDC login is enough.
- **Anthropic's directory:** submit the plugin once from a paid claude.ai account at
  [claude.ai/directory/manage](https://claude.ai/directory/manage): Submit new, Plugin bundle, repository
  `UnicornGraveyard/SlicerBridge`, folder `plugin`, branch `main`. Validate, then submit for review. Later
  versions are picked up from `main` on their own.
