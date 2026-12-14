# Releasing texzel-tray

## Version numbers

Texzel uses semantic versioning: `MAJOR.MINOR.PATCH`.

* PATCH: a fix that changes no behaviour that people rely on.
* MINOR: a new feature that does not break an old one.
* MAJOR: a change that breaks a setting, a stored format or the protocol with the server.

The first release is `0.1.0`. A `0.x` version can still change between minors.

## One source

The version is `version` in `pyproject.toml`. Nothing else holds a copy. `texzel_tray.machine.APP_VERSION` reads it from the installed package, and these places show it:

* `texzel-tray --version`
* the label sent to the server when the tray pairs and reports (the Devices page shows it)
* the update check and the health check (`check --expect-version`)

`tests/test_version.py` fails when `APP_VERSION` differs from `pyproject.toml`.

## Tags

* Release tags are `v*` only, for example `v0.1.0`. The update check reads them.
* Do not make a tag until the owner releases. The owner tags at release.

## To release

1. Change `version` in `pyproject.toml` and run `uv lock`.
2. Run the test suite.
3. Commit the change.
4. The owner makes the tag (`git tag v0.1.0`) and pushes it.
5. Build the wheel with its locked dependency list inside (the tray refuses a wheel without one):

   ```
   uv export --frozen --no-dev --no-emit-project --no-emit-package texzel-proto --all-extras --format requirements-txt -o texzel_tray/requirements.lock
   uv build --wheel
   rm texzel_tray/requirements.lock
   ```

   The file `texzel_tray/requirements.lock` is never committed (it is in `.gitignore`, and `pyproject.toml` tells the build to take it anyway). `uv export` writes every dependency with its hashes. Open point: `texzel-proto` is a vendored path dependency, which has no hash, so the list leaves it out. A tray that updates itself in a fresh environment therefore finds no `texzel_proto` and rolls back at the health check. This is solved when texzel-proto is public and pinned on PyPI. Then drop `--no-emit-package texzel-proto`.
6. Sign the wheel into the update repository with the release tool (the texzel-updates repository), from the owner's machine with the targets key:

   ```
   texzel-release stage --repo <repo> --part tray --version X.Y.Z --channel stable --commit <commit of the tag> \
     --requires proto=1 --notes <release notes address> dist/texzel_tray-X.Y.Z-py3-none-any.whl
   ```

   Upload the staged file, then run `texzel-release add` and `texzel-release refresh` in that order. A beta is `X.Y.Z-beta.N` on channel `beta`, and its wheel file is named with that version. The tray reads the result as described in `docs/update-tray.md`. There is no checksum file and no `.sig` file any more.
