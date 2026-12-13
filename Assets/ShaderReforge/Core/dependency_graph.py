"""Resolve ShaderLab references without silently replacing missing custom shaders."""
from collections import defaultdict, Counter
import hashlib
from selection import KNOWN_BUILTINS

LEGACY_ALIASES = {'Diffuse':'Legacy Shaders/Diffuse', 'VertexLit':'Legacy Shaders/VertexLit',
                  'Transparent/Diffuse':'Legacy Shaders/Transparent/Diffuse',
                  'Transparent/Cutout/Diffuse':'Legacy Shaders/Transparent/Cutout/Diffuse'}
# Only known named passes of the stock shader; arbitrary UsePass is not guessed.
BUILTIN_PASSES = {'Standard': {'DEFERRED'}}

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

    def resolve(self, owner, reference, kind, build, *, research_pass=None):
        if kind == 'UsePass':
            target, sep, pass_name = reference.rpartition('/')
            if not sep or not target or not pass_name: raise DependencyError('invalid UsePass reference '+reference)
        else:
            target, pass_name = reference, None
        original = target
        selected = self.by_name.get(target, [])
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
            elif kind=='UsePass' and research_pass is not None and research_pass(shader,pass_name):source='research_exact_pass_of_inferred_target'
            else:raise DependencyError(kind+' target blocked: '+target)
            resolved = self.recovered_names[key]
        else:
            target = LEGACY_ALIASES.get(target,target)
            if target not in KNOWN_BUILTINS: raise DependencyError('unresolved '+kind+' shader '+original)
            if pass_name and pass_name.upper() not in BUILTIN_PASSES.get(target,set()):
                raise DependencyError('unqualified builtin UsePass '+reference)
            resolved = target
            source = 'unity_builtin_reference'
        if pass_name: resolved += '/'+pass_name.upper()
        self.edges[owner].append({'kind':kind,'original':reference,'resolved':resolved,'source':source})
        return resolved
