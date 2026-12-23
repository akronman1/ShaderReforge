# Install ShaderReforge public.9-dev.1 + Results UI Hotfix 1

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

The Results dashboard is included; use **Tools → ShaderReforge Results** to reopen reports. For newer Unity source versions, see [source-probe instructions (RU)](README_SOURCE_PROBE_RU.md); this is an opt-in CLI research path, not a change to the installed Editor target.

For earlier releases, see [Migration](MIGRATION.md).

The tested target is Windows, Direct3D 11, Unity 2022.3.22f1 and the Built-in Render Pipeline. Observed-only candidates intentionally reject keyword combinations missing from the input. Reuse an existing installation path when updating from public.5, public.6 or public.7.
