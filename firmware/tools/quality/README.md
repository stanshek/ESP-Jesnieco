# Optional firmware checks

Run these commands from the **Jesnieco repository root**, the directory
containing `firmware/`. Use a Git checkout with the sibling
`../esp-mosaico-vibe/` framework and its submodules prepared as described
in the [setup guide](../../../docs/SETUP.md). The checks use Bash, Python
and the official framework's `check_project.py`. They only target firmware.

```sh
python3.12 -m venv firmware/.venv-quality
source firmware/.venv-quality/bin/activate
python -m pip install -r firmware/tools/quality/requirements.txt
python -m pre_commit run --config firmware/.pre-commit-config.yaml --all-files
```

The first run downloads the pinned tools. Formatters may edit tracked files.
Review the changes before staging them. To run checks automatically on
commits that touch firmware, install the hook in this clone.

```sh
python -m pre_commit install --config firmware/.pre-commit-config.yaml
```

The config passes paths relative to `firmware/` to the framework checker.
Its rules and policy live in `firmware/tools/quality/`. Keep the framework
revision under review along with its build tools.

## Default checks

- Text hooks clean up trailing spaces, final newlines and LF endings.
  They preserve Markdown line breaks and skip binary assets.
- AStyle checks C and C++ with ESP-IDF 6.2 defaults. Ruff checks Python.
- Syntax checks cover YAML, JSON and TOML.
- Private-key detection and detect-secrets run without an accepted baseline.
  Review false positives individually before allowlisting any value.
- The commit checks flag conflict markers, files above 5 MiB, forced additions
  of build outputs, downloaded components, caches and local credential files.
  The size check exempts only the bundled Noto Sans CJK SC Regular font.
- File checks cover case collisions, broken symlinks and executable flags.
  Run the animation packer explicitly with `node pack.cjs`. Its shebang
  does not require the file to have the executable bit set.
- Component checks cover naming and discovery. Each directory under
  `firmware/components/` needs a tracked `CMakeLists.txt` and a component
  name accepted by IDF Component Manager. The local policy requires `app_`.

Source formatters and static analysis exclude third-party and generated trees.
Artifact checks still cover those paths. The checked-in
`firmware/dependencies.lock` records indirect dependencies alongside the
component manifests. Keep this file when distributing the project. For
an intentional upgrade, regenerate the lock with IDF Component Manager
and check that local component paths remain relative before committing.

## Manual C/C++ analysis

For a build whose compilation database refers to this checkout's firmware
sources, set `compile_commands` in `firmware/tools/quality/policy.json` to
the database path relative to `firmware/`. The default is
`build/compile_commands.json`. The normal build script compiles a staged
copy, so its database may refer to a different source tree. Check the
source paths before using that database.

```sh
python -m pre_commit run mosaico-cppcheck --config firmware/.pre-commit-config.yaml --hook-stage manual --all-files
```

The hook installs the pinned `cppcheck` wheel 1.5.1. This manual stage
uses exhaustive analysis and can take longer than commit checks.

The checker selects only application C and C++ sources. Missing tools,
missing databases and databases without application sources cause errors.
GCC-specific constructs can trigger diagnostics even after a successful
firmware build. Parsing errors fail the check. This step leaves the device
and the build untouched.

## Project-specific rules

`firmware/tools/quality/policy.json` sets `application_component_prefix` to
`app_`. Its optional lists start empty. Add C identifiers to `forbidden_apis`
to flag calls and declarations. Add command argument lists to
`generated_checks` to verify generated sources. Each command runs from
`firmware/` without a shell and should exit with a nonzero code if files
are stale. The checker substitutes its Python interpreter for `{python}`.

Once configured, run the synchronization checks from the repository root.

```sh
python -m pre_commit run mosaico-generated --config firmware/.pre-commit-config.yaml --hook-stage manual --all-files
```

Project policy and external hook pins belong to this application. Put project-only
checkers beside the corresponding generator and refer to them in `generated_checks`.
Shared rules belong in the utils checker. Review both configuration and the utils
revision before enabling hooks. See the [pre-commit documentation](https://pre-commit.com/)
for hook installation and configuration.
