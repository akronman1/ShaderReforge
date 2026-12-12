# ShaderReforge

**From bytecode to source.**  
**0.7.0-preview-public.7** · Unity 2022.3.22f1 · Python 3.10+

Open **Tools → ShaderReforge** and choose **Open File**, **Open Folder**, or drop files or folders onto the window. Inputs are detected by header. Expand a container and its serialized files to browse objects, search by name or path ID, and inspect shader GPU formats.

Choose **Decompile Selected** or **Decompile All**. The two exclusion toggles above the buttons are enabled by default and saved in EditorPrefs. They skip known Unity built-in names and the Hidden/PostProcessing namespace in Decompile All only. Name-based filtering is not proof of stock shader identity. Explicit selections follow unambiguous `UsePass` and `Fallback` dependencies. ShaderReforge can add another selection from the same input to its existing export. Each new batch is published as one directory and prior files are preserved.

The default export uses `Assets/RecoveredShaders` and `Recovered/<input hash>/…`. Older projects can use the legacy paths and ShaderLab names. DXBC is the decompilation backend.

[Install](INSTALL.md) · [Migration](MIGRATION.md) · [Supported formats](SUPPORTED_FORMATS.md) · [Provenance](THIRD_PARTY_NOTICES.md) · [Changelog](CHANGELOG.md) · [Русский](README_RU.md)

## License

Copyright © 2026 akronman1 (original ShaderReforge contributions).

Licensed under the Open Software License version 3.0 ([OSL-3.0](LICENSE)). Please read and expressly accept the license before using or redistributing the tool. Third-party terms and provenance are described in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). The license does not automatically apply to input assets or recovered shaders merely because ShaderReforge processed them.
