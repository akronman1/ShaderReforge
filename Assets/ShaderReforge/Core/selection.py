"""Exact Unity 2022.3.22f1 Built-in shader names, Windows x64, D3D11.

Collected via AssetDatabase and checked against the three serialized resource
files. A name match is an exclusion policy, not a bytecode identity check.
"""

import json
from pathlib import Path

_catalog = json.loads(Path(__file__).with_name("unity_builtins.json").read_bytes())
BUILTIN_EXTRA = frozenset(_catalog["BUILTIN_EXTRA"])
DEFAULT_RESOURCES = frozenset(_catalog["DEFAULT_RESOURCES"])
EDITOR_RESOURCES = frozenset(_catalog["EDITOR_RESOURCES"])
# Preserve historical particle names recognized before public.22.
PARTICLE_ALIASES = frozenset(_catalog["PARTICLE_ALIASES"])
del _catalog
RUNTIME_BUILTINS = BUILTIN_EXTRA | DEFAULT_RESOURCES
KNOWN_BUILTINS = RUNTIME_BUILTINS | EDITOR_RESOURCES | PARTICLE_ALIASES


def selection_reason(name, include_known=False, include_postprocessing=False, names=()):
    if names:
        return None if name in names else 'NOT_SELECTED'
    if not include_known and name in KNOWN_BUILTINS:return 'KNOWN_BUILTIN_NAME'
    if not include_postprocessing and name.startswith('Hidden/PostProcessing/'):return 'KNOWN_POSTPROCESSING_NAMESPACE'
    return None
