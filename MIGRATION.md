# Migrate to ShaderReforge public.8

For public.5, public.6 or public.7, import public.8 over Assets/ShaderReforge. Back up local edits to the tool first. Existing recovered assets stay where they are.

Use a fresh analysis to capture the new property and binding metadata. Existing published shaders are preserved on repeated exports. Compare regenerated shaders in an isolated project. For public.3 and public.4 follow these steps.

1. Close Unity and back up the project.
2. Move the old standalone folder and its adjacent .meta together to a backup outside Assets and Packages. Use `Assets/FACSShaderDecompiler` for FACS Shader Decompiler public.3 or `Assets/UnityShaderDecompiler` for Unity Shader Decompiler public.4. Back up any personal files or edits inside the old product folder before importing.
3. Open Unity, wait for the Editor to finish refreshing the previous installation, import public.8 and open **Tools → ShaderReforge**. The package uses the same asset GUIDs for the existing standalone files and folders.
4. In **Python and export options**, verify the interpreter and external backend. On first open ShaderReforge reads the most recent available standalone preferences.

For the integrated public.2 FACS Shader Decompiler, use its installation manifest to identify the decompiler files. The public.2 installation manifest is at `FACS_ShaderDecompiler_Install/manifest.json`. Back up only the four decompiler-owned Editor scripts listed there and their .meta files: `FACSShaderDecompilerWindow.cs`, `FACSLongEnumDrawer.cs`, `FACSShaderValidation.cs` and `FACSShaderVariantValidation.cs`. Leave original FACS Utilities files and any pre-existing files in their package.

Keep existing scenes, materials, caches, recovered shaders and .meta files. The `FACSLongEnum` ShaderLab drawer and HLSL symbols used in earlier exports retain their identifiers. Choose **Use legacy export paths and shader names** if new recoveries should continue under `Assets/FACSRecoveredShaders` and `FACS/Recovered/…`.

For rollback, close Unity, move `Assets/ShaderReforge` and its .meta outside Assets and restore the old directory and .meta to their former paths.
