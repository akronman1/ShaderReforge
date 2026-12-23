# ShaderReforge

**From bytecode to source.**  
**0.7.0-preview-public.9-dev.1 + Results UI Hotfix 1** · Unity 2022.3.22f1 · Python 3.10+

Open **Tools → ShaderReforge** and choose **Open File**, **Open Folder**, or drop files or folders onto the window. Inputs are detected by header. Expand a container and its serialized files to browse objects, search by name or path ID, and inspect shader GPU formats.

Choose **Decompile Selected** or **Decompile All**. The two exclusion toggles above the buttons are enabled by default and saved in EditorPrefs. They skip known Unity built-in names and the Hidden/PostProcessing namespace in Decompile All only. Name-based filtering is not proof of stock shader identity. Explicit selections follow unambiguous `UsePass` and `Fallback` dependencies. ShaderReforge can add another selection from the same input to its existing export. Each new batch is published as one directory and prior files are preserved.

After a run, the **ShaderReforge Results** dashboard displays recovery counts, status filters, diagnostics and file links. Open it again with **Tools → ShaderReforge Results** or the Recovery results button. The hotfix handles empty, invalid and missing report paths on reopening.

**Newer Unity source assets:** the opt-in CLI source probe attempts schema-qualified recovery from Unity 2022.3 patch releases, including 2022.3.67f2. The maintainer confirms successful shader recovery from KF3 in local testing. This is not a blanket compatibility or GPU-equivalence guarantee; stripped type trees and compute semantics remain subject to the documented limits. See [source-probe instructions (RU)](README_SOURCE_PROBE_RU.md). The regular Editor workflow retains its existing qualified target.

The default export uses `Assets/RecoveredShaders` and `Recovered/<input hash>/…`. Older projects can use the legacy paths and ShaderLab names. DXBC is the decompilation backend.

For Unity 2022.3.22f1 Win64 D3D11 PlayerSubPrograms, enable **Reconstruct Unity 2022.3.22f1 D3D11 PlayerSubPrograms** under **Python and export options** or use `--modern`. Start with a new project for comparisons. **Include partial keyword variants** (`--observed-sparse`) also allows explicitly marked inferred stage pairs and exact UsePass dependencies. Review `ExportReport.json`, `ValidationPlan.json` and any `SparseCoverage.json`. Compilation alone cannot establish equivalence to the original scene.

[Baseline public.8 validation report (RU)](TEST_REPORT_RU.md) · [Parameter layout](BINARY_FORMAT.md) · [Install](INSTALL.md) · [Migration](MIGRATION.md) · [Supported formats](SUPPORTED_FORMATS.md) · [Provenance](THIRD_PARTY_NOTICES.md) · [Changelog](CHANGELOG.md) · [Русский](README_RU.md)
