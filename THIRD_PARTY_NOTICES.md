# Licensing, provenance and third-party notices

## ShaderReforge

Copyright © 2026 akronman1 (original ShaderReforge contributions).

Licensed under the Open Software License version 3.0 (SPDX: OSL-3.0).

ShaderReforge's original components are distributed under OSL-3.0. The complete, unmodified license text is in the repository's `LICENSE` and the Unity package's `OSL-3.0.txt`. Third-party material remains subject to its applicable terms; this notice does not claim ownership of third-party works or relicense them.

By using or redistributing ShaderReforge under this license, you are asked to expressly accept its terms. The corresponding source is available in the [ShaderReforge repository](https://github.com/akronman1/ShaderReforge) and the matching source distribution.

## Development history

ShaderReforge is a standalone tool. Its Python decompiler and ShaderLab exporter were carried forward through the local FACS Shader Decompiler public.2 and standalone public.3 releases. The Editor-only integration and long enum drawer continue the local public.3 standalone code. Public.4 adds the browser, bounded input readers, GPU identification and integration. ShaderReforge public.5 adds decoding limits and incremental export. Existing standalone asset GUIDs are carried forward. Historical FACS identifiers remain for compatibility; the installed tool does not require FACS Utilities.

[FACS Utilities](https://github.com/FACS01-01/FACS_Utilities) upstream declares OSL-3.0. That upstream license and any applicable attribution notices are retained for any upstream-derived material. A comparison with the public upstream tree has not identified a specific copied program file in the current standalone distribution; incomplete early development history prevents a conclusive determination of all code provenance. Independently authored replacements are ShaderReforge contributions where the relevant rights are held by the project owner. This notice does not assert that rewriting alone removes obligations for derivative works.

## Other dependencies and data

The sampler calibration data retains its provenance digest. Optional UnityPy and external DXBC executables are obtained separately and remain subject to their own terms. This package contains no UnityPy source, shader decompiler executables, third-party GPU programs or private research inputs. Shader GPU recognition uses documented format identifiers and observations on locally authored fixtures. [UnityPy GPU program identifiers](https://github.com/K0lb3/UnityPy/blob/master/UnityPy/enums/ShaderGpuProgramType.py) · [SMOL-V](https://github.com/aras-p/smol-v)

## Recovered shaders

OSL-3.0 covers ShaderReforge itself. It does not automatically license the input assets or recovered shader source merely because the tool processed them. Rights and permissions relating to the input and output remain with their respective rights holders; any separately licensed ShaderReforge code actually incorporated in an output retains its applicable terms. Users are responsible for obtaining the permissions required to use and distribute recovered material.

## dev.2 independent reference review

Public RED_SIM repositories were consulted as external references for keyword declarations and layout investigation. Reference revisions are documented in the historical public.8 validation materials retained in repository history. No RED_SIM shader source, library, asset or runtime dependency is incorporated in this distribution. Original authorship and applicable upstream terms are unchanged.

## Optional Rust backend

The experimental native library uses [lzma-rust2 0.21.0](https://crates.io/crates/lzma-rust2/0.21.0) under Apache-2.0. Cargo resolves this dependency separately. The Unity package does not include the compiled DLL.

The native worker pool uses [Rayon 1.12.0](https://crates.io/crates/rayon/1.12.0), rayon-core, either, crossbeam-deque, crossbeam-epoch and crossbeam-utils. These crates are available under MIT or Apache-2.0. Exact versions are recorded in `native/Cargo.lock`.

The native analysis and export pipelines also use regex 1.13.1 (MIT OR Apache-2.0), serde_json 1.0.149 (MIT OR Apache-2.0), sha2 0.10.9 (MIT OR Apache-2.0) and tempfile 3.26.0 (MIT OR Apache-2.0). Cargo.lock records the full dependency tree.
