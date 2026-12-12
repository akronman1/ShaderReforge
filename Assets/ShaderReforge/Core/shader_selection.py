"""Discover the transitive serialized dependencies of an explicit shader selection."""
from collections import defaultdict, deque

def selection_closure(objects, selected, matches_name, identity):
    rows={}
    by_name=defaultdict(list)
    roots=[]
    dependencies={}
    for file,pid,cl,_,_,obj,error in objects:
        if cl!=48 or error:continue
        key=(file,str(pid))
        form=obj.get('m_ParsedForm',{})
        name=form.get('m_Name') or obj.get('m_Name') or 'Unnamed'
        rows[key]={'name':name,'folder':'shaders/'+identity(file,pid,name)}
        by_name[name].append(key)
        if key in selected or matches_name(name):roots.append(key)
        refs={p['m_UseName'].rpartition('/')[0] for sub in form.get('m_SubShaders',[])
              for p in sub.get('m_Passes',[]) if p.get('m_Type')==1 and p.get('m_UseName')}
        if form.get('m_FallbackName'):refs.add(form['m_FallbackName'])
        dependencies[key]=refs
    queue=deque(roots)
    included=set(roots)
    while queue:
        for name in sorted(dependencies[queue.popleft()]):
            candidates=by_name.get(name,[])
            if len(candidates)==1 and candidates[0] not in included:
                included.add(candidates[0])
                queue.append(candidates[0])
    return list(rows.values()),included
