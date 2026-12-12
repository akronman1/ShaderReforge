"""D3D11 compiler workarounds scoped to verified program bytes.

AssetBundle names, hashes, PathIDs and materials do not participate in lookup.
"""

# Unity 2022.3 FXC rejected the partially initialized GS output of this program.
EXPLICIT_GS_INIT_SHA256 = frozenset({
    'bebe67fb5b8e44c6d900c9b5052b2d22307a56369bf2400ed366b0d729ad2bbc',
})

# Qualified SM5 FP64 instruction pattern. D3D11 optimization is skipped only
# for the pass that contains this program, where optimization cost was measured.
QUALIFIED_FP64_SHA256 = 'b778715463f74220dde8543e2fc6e16abfab0f4805f38c19af179930ead76a9f'
