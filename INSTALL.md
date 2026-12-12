# Install ShaderReforge public.7

1. Install Unity and Python 3.10 or later. Public.7 was qualified on Windows with Unity 2022.3.22f1, Direct3D 11 and Built-in Render Pipeline. Read and expressly accept the [OSL-3.0 license](LICENSE) before installing or using the tool.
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
python asset_browser.py discover "path/to/folder"
```

The first batch has an `ExportReport.json` in the input hash directory. Later batches have their own `Batch-…/ExportReport.json`. Earlier shader files and Unity .meta files stay in place. A project-level lock serializes ShaderReforge exports. Its file can remain after the process exits, which releases the lock.

For earlier releases, see [Migration](MIGRATION.md).

The tested target is Windows, Direct3D 11, Unity 2022.3.22f1 and the Built-in Render Pipeline. Observed-only candidates intentionally reject keyword combinations missing from the input. Reuse an existing installation path when updating from public.5 or public.6.
