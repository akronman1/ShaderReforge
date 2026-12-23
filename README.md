# ShaderReforge

Unity Editor tool for recovering HLSL and ShaderLab from compiled DXBC shaders.

**Version:** 0.7.0-preview-public.14<br>
**Requirements:** Unity 2022.3, Python 3.10+, Git (for Git installation).

[Русский](README_RU.md) · [Changelog](CHANGELOG.md) · [Technical reference](docs/REFERENCE.md)

## Features

- Native reading of UnityFS v6–8 and serialized Unity files, regardless of extension.
- DXBC decompilation and reconstruction of ShaderLab, passes and shader variants.
- Material metadata, SHA-256 deduplication and recovery diagnostics.
- Results dashboard with search, filters and recovery status.
- Experimental CLI support for newer Unity 2022.3 patch versions.

## Installation

In Unity, open **Window → Package Manager → + → Add package from git URL** and paste:

```text
https://github.com/akronman1/ShaderReforge.git?path=/Assets/ShaderReforge
```

Alternatively, build the UnityPackage: `python tools/build_release.py . dist`, then import it using **Assets → Import Package → Custom Package**. Use only one installation method; back up local changes before replacing an older installation.

## Usage

1. Open **Tools → ShaderReforge**.
2. Open one Unity file or drop it into the window.
3. Click **Recover all custom shaders** or switch to **Choose shaders**, check names and click **Recover checked shaders**. Partial variants are enabled by default in Advanced settings.
4. Review the results in **Tools → ShaderReforge Results**.

Project exports appear in `Assets/RecoveredShaders/`. The modern reconstruction option is qualified for Unity 2022.3.22f1, Windows D3D11, Built-in RP.

**Limitations:** DXBC only for decompilation. Missing variants and unsupported formats are reported; recovered candidates are not guaranteed to match the original rendering. ComputeShader reconstruction is not qualified.

## License

[OSL-3.0](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md). Use only assets you have permission to process and distribute.
