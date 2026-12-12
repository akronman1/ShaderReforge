"""Conservative name-based selection. Classification is a policy, not proof
that a shader is byte-identical to Unity's stock implementation."""
KNOWN_BUILTINS = frozenset({
    'Standard','Standard (Specular setup)', 'Legacy Shaders/VertexLit',
    'Legacy Shaders/Diffuse','Particles/Additive','Mobile/Unlit (Supports Lightmap)',
    'Mobile/Particles/Additive','Unlit/Color','Unlit/Texture','Unlit/Transparent',
    'Unlit/Transparent Cutout','Skybox/Procedural','Skybox/6 Sided','Skybox/Cubemap',
    'Sprites/Default','Sprites/Diffuse','UI/Default','UI/DefaultETC1',
    'Hidden/InternalErrorShader','Hidden/Internal-Colored','Hidden/InternalClear',
    'Hidden/Internal-GUITexture','Hidden/Internal-DepthNormalsTexture',
    'Hidden/Internal-MotionVectors','Hidden/Internal-ScreenSpaceShadows',
    'Particles/Alpha Blended','Particles/Multiply','Particles/VertexLit Blended',
    'Legacy Shaders/Transparent/Diffuse','Legacy Shaders/Transparent/VertexLit',
    'Legacy Shaders/Transparent/Cutout/VertexLit','Legacy Shaders/Transparent/Cutout/Diffuse',
    'Particles/Standard Unlit','Particles/Standard Surface','Autodesk Interactive','UI/Unlit/Detail',
    'Mobile/Diffuse','Mobile/Bumped Diffuse','Mobile/Bumped Specular',
    'Particles/Additive (Soft)','Legacy Shaders/Particles/Additive (Soft)',
    'Legacy Shaders/Specular','Legacy Shaders/Transparent/Cutout/Specular',
})

def selection_reason(name, include_known=False, include_postprocessing=False, names=()):
    if names:
        return None if name in names else 'NOT_SELECTED'
    if not include_known and name in KNOWN_BUILTINS:return 'KNOWN_BUILTIN_NAME'
    if not include_postprocessing and name.startswith('Hidden/PostProcessing/'):return 'KNOWN_POSTPROCESSING_NAMESPACE'
    return None
