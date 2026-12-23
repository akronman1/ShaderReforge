# ShaderReforge

**From bytecode to source.**  
**0.7.0-preview-public.9** · Unity 2022.3.22f1 · Python 3.10+

Open **Tools → ShaderReforge** and choose **Open File**, **Open Folder**, or drop files or folders onto the window. Inputs are detected by header. Expand a container and its serialized files to browse objects, search by name or path ID, and inspect shader GPU formats.

Choose **Decompile Selected** or **Decompile All**. The two exclusion toggles above the buttons are enabled by default and saved in EditorPrefs. They skip known Unity built-in names and the Hidden/PostProcessing namespace in Decompile All only. Name-based filtering is not proof of stock shader identity. Explicit selections follow unambiguous `UsePass` and `Fallback` dependencies. ShaderReforge can add another selection from the same input to its existing export. Each new batch is published as one directory and prior files are preserved.

After a run, the **ShaderReforge Results** dashboard displays recovery counts, status filters, diagnostics and file links. Open it again with **Tools → ShaderReforge Results** or the Recovery results button. The hotfix handles empty, invalid and missing report paths on reopening.

**Newer Unity source assets:** the opt-in CLI source probe attempts schema-qualified recovery from Unity 2022.3 patch releases, including 2022.3.67f2. The maintainer confirms successful recovery from newer-version assets in local testing. This is not a blanket compatibility or GPU-equivalence guarantee; stripped type trees and compute semantics remain subject to the documented limits. See [technical reference](docs/REFERENCE.md#newer-source-versions). The regular Editor workflow retains its existing qualified target.

The default export uses `Assets/RecoveredShaders` and `Recovered/<input hash>/…`. Older projects can use the legacy paths and ShaderLab names. DXBC is the decompilation backend.

For Unity 2022.3.22f1 Win64 D3D11 PlayerSubPrograms, enable **Reconstruct Unity 2022.3.22f1 D3D11 PlayerSubPrograms** under **Python and export options** or use `--modern`. Start with a new project for comparisons. **Include partial keyword variants** (`--observed-sparse`) also allows explicitly marked inferred stage pairs and exact UsePass dependencies. Review `ExportReport.json`, `ValidationPlan.json` and any `SparseCoverage.json`. Compilation alone cannot establish equivalence to the original scene.

## Install from Unity Package Manager

1. Install Git (available on PATH) and Python 3.10+.
2. Remove an existing manual installation from `Assets/ShaderReforge` (back up local edits first; leave recovered assets intact).
3. In Unity 2022.3, open **Window → Package Manager → + → Add package from git URL…**.
4. Paste:

```text
https://github.com/akronman1/ShaderReforge.git?path=/Assets/ShaderReforge
```

Open **Tools → ShaderReforge** after Unity finishes importing. Git authentication is required while the repository is private. The package uses the actual UPM resolved path for the Python backend; analysis and recovered files remain outside the package cache. Do not install the Git package and UnityPackage simultaneously.

## Installation and CLI

1. Use Unity 2022.3.22f1 on Windows with D3D11, Built-in RP and Python 3.10 or later.
2. In a clean project choose **Assets → Import Package → Custom Package** and import all items. The Editor-only product installs to `Assets/ShaderReforge/`. Open **Tools → ShaderReforge**.
3. If interpreter detection fails, set the path under **Python and export options**. The built-in reader uses the Python standard library. The optional UnityPy reader uses a separate installation into the same Python environment.
4. Choose an input and use a new analysis directory for each run. **Choose a new project output** prepares another analysis directory. Subsequent runs on the same input add files to the existing project export.

The two exclusion toggles above the decompile buttons are enabled by default and saved in EditorPrefs. Turn off either to include that category in **Decompile All**. Explicit selections and their unambiguous dependencies bypass these filters. On the CLI, use `--include-known` and/or `--include-postprocessing` to opt in.

Turn off **Create recovered shaders in Assets** to write analysis only. Enable **Use legacy export paths and shader names** to use `Assets/FACSRecoveredShaders` and `FACS/Recovered/…`.

The CLI entry point is `shaderreforge.py`. Run these commands from the installed Core folder:

```text
python shaderreforge.py --version
python shaderreforge.py bundle -o analysis-a --shader-name "My/Shader" --export-project path/to/project
python shaderreforge.py bundle -o analysis-legacy --export-project path/to/project --legacy-export
python shaderreforge.py bundle -o analysis-modern --modern --export-project path/to/clean/project
python project_export.py analysis-modern path/to/clean/project --modern --observed-sparse --stage-export path/to/new/staging
python asset_browser.py discover "path/to/folder"
```

Choose **Reconstruct Unity 2022.3.22f1 D3D11 PlayerSubPrograms** for the measured modern profile. Keep legacy paths off. The strict mode requires a complete domain. **Include partial keyword variants** additionally permits sparse coverage, inferred pairs and dependencies on fully observed passes of inferred targets. Keep the validation files and Editor integration with these candidates for D3D builds. Missing combinations can trigger compile errors. Unity may choose a different available variant at runtime for stripped states. Use a separate project or a fresh staging directory outside Assets, Packages and the analysis to compare modes.

The first batch has an `ExportReport.json` in the input hash directory. Later batches have their own `Batch-…/ExportReport.json`. Earlier shader files and Unity .meta files stay in place. A project-level lock serializes ShaderReforge exports. Its file can remain after the process exits, which releases the lock.

The Results dashboard is included; use **Tools → ShaderReforge Results** to reopen reports. For newer Unity source versions, see [technical reference](docs/REFERENCE.md#newer-source-versions); this is an opt-in CLI research path, not a change to the installed Editor target.

For upgrading older installations, see [migration](docs/REFERENCE.md#migration).

The tested target is Windows, Direct3D 11, Unity 2022.3.22f1 and the Built-in Render Pipeline. Observed-only candidates intentionally reject keyword combinations missing from the input. Reuse an existing installation path when updating from public.5, public.6 or public.7.

To build the UnityPackage and matching source ZIP from this repository:

```sh
python tools/build_release.py . dist
```

## Documentation

- [Русский](README_RU.md)
- [Technical reference](docs/REFERENCE.md) — supported formats, reader limits, source probe, migration and parameter layout.
- [Changelog](CHANGELOG.md)
- [License](LICENSE) and [third-party notices](THIRD_PARTY_NOTICES.md)

ShaderReforge is a preview; recover only assets you have permission to process and redistribute. Recovered shaders do not become OSL-3.0 merely by being processed.
