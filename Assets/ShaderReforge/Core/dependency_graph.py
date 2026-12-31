"""Resolve ShaderLab references without silently replacing missing custom shaders."""
from collections import defaultdict, Counter
import hashlib
from selection import RUNTIME_BUILTINS, PARTICLE_ALIASES

LEGACY_ALIASES = {'Diffuse':'Legacy Shaders/Diffuse', 'VertexLit':'Legacy Shaders/VertexLit',
                  'Transparent/Diffuse':'Legacy Shaders/Transparent/Diffuse',
                  'Transparent/Cutout/Diffuse':'Legacy Shaders/Transparent/Cutout/Diffuse'}
# Only known named passes of the stock shader; arbitrary UsePass is not guessed.
BUILTIN_PASSES = {'Standard': {'DEFERRED'}}

# Checked with Shader.Find in the 2022.3.22f1 Win64 Built-in editor.
# These references are allowed only as explicitly reported research edges.
ENGINE_TARGETS = frozenset({
    'Hidden/TerrainEngine/Splatmap/'+n for n in
    ('Diffuse-AddPass','Diffuse-Base','Standard-Base','Standard-AddPass','Diffuse-BaseGen','Standard-BaseGen')
} | {
    'Nature/Terrain/Diffuse','Nature/Terrain/Standard',
    'Hidden/TerrainEngine/Details/Vertexlit','Hidden/TerrainEngine/Details/WavingDoublePass',
    'Hidden/TerrainEngine/Details/BillboardWavingDoublePass','Hidden/TerrainEngine/BillboardTree',
    'Hidden/Nature/Tree Creator Bark Rendertex','Hidden/Nature/Tree Creator Leaves Rendertex'
})
VERTEX_ALIASES = {'Transparent/VertexLit':'Legacy Shaders/Transparent/VertexLit',
                  'Transparent/Cutout/VertexLit':'Legacy Shaders/Transparent/Cutout/VertexLit'}


def local_targets(owner, pointers, candidates):
    file=owner.get('serialized_file')
    ids={str(p['m_PathID']) for p in pointers if isinstance(p,dict) and p.get('m_FileID')==0
         and type(p.get('m_PathID')) is int and p['m_PathID']}
    return [s for s in candidates if file and s.get('serialized_file')==file and str(s.get('path_id')) in ids]


class DependencyError(ValueError): pass


def recovered_names(namespace, shaders):
    """Keep unique names byte-identical; distinguish repeated names by object folder.
    Never let a generated duplicate name collide with an existing original name.
    """
    legacy=namespace.startswith('FACS/Recovered/')
    def comparable(name):return name if legacy else name.casefold()
    counts=Counter(comparable(s['name']) for s in shaders)
    used={comparable(namespace+'/'+s['name']) for s in shaders}
    result={}
    for s in sorted(shaders,key=lambda s:s['folder']):
        key=s['folder']; name=namespace+'/'+s['name']
        if key in result:raise DependencyError('duplicate shader object folder '+key)
        if counts[comparable(s['name'])]>1:
            suffix='__FACS_' if legacy else '__'
            name+=suffix+hashlib.sha256(key.encode('utf-8')).hexdigest()[:16]
            while comparable(name) in used:name+='_' 
            used.add(comparable(name))
        result[key]=name
    return result


class DependencyGraph:
    def __init__(self, namespace, shaders, read_parsed, *, names=None, available_passes=None):
        self.read_parsed = read_parsed
        self.recovered_names = names if names is not None else recovered_names(namespace, shaders)
        self.available_passes = available_passes
        self.by_name = defaultdict(list)
        for shader in shaders: self.by_name[shader['name']].append(shader)
        self.active = set()
        self.edges = defaultdict(list)

    def resolve(self, owner, reference, kind, build, *, research_pass=None, local=None, modern=False, engine=False):
        if kind == 'UsePass':
            target, sep, pass_name = reference.rpartition('/')
            if not sep or not target or not pass_name: raise DependencyError('invalid UsePass reference '+reference)
        else:
            target, pass_name = reference, None
        original = target
        selected = self.by_name.get(target, [])
        if len(selected)>1 and local is not None:
            selected=local(selected)
            if len(selected)!=1:raise DependencyError('ambiguous '+kind+' shader '+target)
        if len(selected) > 1: raise DependencyError('ambiguous '+kind+' shader '+target)
        if selected:
            shader = selected[0]; key = shader['folder']
            if key in self.active: raise DependencyError('cyclic '+kind+' dependency '+target)
            if len(self.active)>=96: raise DependencyError('shader dependency chain exceeds depth limit')
            if pass_name:
                parsed = self.read_parsed(shader)
                passes = [p for sub in parsed['m_SubShaders'] for p in sub['m_Passes']
                          if p.get('m_Type',0)==0 and p.get('m_State',{}).get('m_Name','').upper()==pass_name.upper()]
                if len(passes)!=1: raise DependencyError('missing or ambiguous UsePass '+reference)
                existing=self.available_passes(key) if self.available_passes else None
                if existing is not None and pass_name.upper() not in existing:
                    raise DependencyError('published shader no longer declares UsePass target '+reference)
            if build(shader):source = 'recovered'
            elif engine and kind in ('Fallback','Dependency') and target in ENGINE_TARGETS:
                source='research_engine_reference'
            elif kind=='UsePass' and research_pass is not None and research_pass(shader,pass_name):source='research_exact_pass_of_inferred_target'
            else:raise DependencyError(kind+' target blocked: '+target)
            resolved = target if source=='research_engine_reference' else self.recovered_names[key]
        else:
            target = LEGACY_ALIASES.get(target,target)
            if modern and kind=='Fallback':target=VERTEX_ALIASES.get(target,target)
            builtin=engine and kind in ('Fallback','Dependency') and target in ENGINE_TARGETS
            # Editor-only resources are excluded from recovery but cannot satisfy player references.
            if not builtin and (target in ENGINE_TARGETS or target not in RUNTIME_BUILTINS | PARTICLE_ALIASES): raise DependencyError('unresolved '+kind+' shader '+original)
            if pass_name and pass_name.upper() not in BUILTIN_PASSES.get(target,set()):
                raise DependencyError('unqualified builtin UsePass '+reference)
            resolved = target
            source = 'research_engine_reference' if builtin else 'unity_builtin_reference'
        if pass_name: resolved += '/'+pass_name.upper()
        self.edges[owner].append({'kind':kind,'original':reference,'resolved':resolved,'source':source})
        return resolved
