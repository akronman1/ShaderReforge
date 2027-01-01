"""Discover and browse Unity assets without importing them into the Unity project."""
import argparse
import json
import os
import stat
import sys
from pathlib import Path

from gpu_programs import classify, shader_program_formats
from unity_reader import SerializedFile, fallback_files, input_files, sniff, unitypy_serialized, unitypy_value

CLASSES={1:'GameObject', 21:'Material', 28:'Texture2D', 43:'Mesh', 48:'Shader',
         49:'TextAsset', 72:'ComputeShader', 83:'AudioClip', 84:'RenderTexture', 89:'Cubemap',
         114:'MonoBehaviour', 117:'Texture3D', 147:'ResourceManager', 150:'PreloadData',
         187:'Texture2DArray', 188:'CubemapArray', 213:'Sprite', 240:'AudioMixer',
         142:'AssetBundle', 329:'VideoClip'}
TARGETS={5:'Windows',9:'iOS',13:'Android',19:'Windows x64',20:'WebGL',24:'Linux x64'}
COMPRESSION={0:'None',1:'LZMA',2:'LZ4',3:'LZ4HC'}
MAX_RESULTS=2000
MAX_SCAN=100000
PAGE=250


def discover(paths):
    rows=[]
    seen=set()
    errors=[]
    scanned=0

    def failed(path, error):
        if len(errors)<30:
            errors.append(f'{path}: {error}')

    def inspect(path,explicit=False):
        nonlocal scanned
        if scanned>=MAX_SCAN or len(rows)>=MAX_RESULTS:return
        scanned+=1
        try:
            key=path.resolve()
            if key in seen:return
            seen.add(key)
            kind=sniff(key)
            if kind or explicit:
                rows.append(dict(path=str(key),format=kind or 'Unrecognized'))
        except (OSError,ValueError) as ex:
            failed(path,ex)

    def linked(path):
        info=path.lstat()
        return path.is_symlink() or bool(getattr(info,'st_file_attributes',0)&stat.FILE_ATTRIBUTE_REPARSE_POINT)

    for given in paths:
        path=Path(given).resolve()
        if path.is_file():
            inspect(path,True)
        elif path.is_dir():
            for root,dirs,files in os.walk(path,followlinks=False,onerror=lambda ex:failed(path,ex)):
                root=Path(root)
                try:
                    dirs[:]=sorted(d for d in dirs if not linked(root/d))
                    for name in sorted(files):
                        if scanned>=MAX_SCAN or len(rows)>=MAX_RESULTS:break
                        child=root/name
                        if not linked(child) and child.is_file():inspect(child)
                except OSError as ex:
                    failed(root,ex)
                if scanned>=MAX_SCAN or len(rows)>=MAX_RESULTS:break
        else:
            failed(path,'File or directory does not exist')
    if scanned>=MAX_SCAN or len(rows)>=MAX_RESULTS:
        errors.append(f'Discovery limit reached ({MAX_SCAN} files scanned or {MAX_RESULTS} inputs listed).')
    return dict(inputs=rows,errors=errors)


def target_label(target):
    return f'{TARGETS.get(target,"Build target")} ({target})'


def object_page(rows, page, query):
    shaders_only=query.startswith('shader:')
    query=query[7:].casefold() if shaders_only else query.casefold()
    start=page*PAGE
    entries=[]
    total=0
    counts=dict(shaders=0, compute=0, builtins=0, postprocessing=0)
    if shaders_only:
        from selection import selection_reason
    for row in rows:
        if shaders_only and row["classId"] not in (48,72):continue
        if shaders_only:
            reason=selection_reason(row["name"]) if row["classId"]==48 else None
            counts["shaders" if row["classId"]==48 else "compute"]+=1
            if reason=="KNOWN_BUILTIN_NAME":counts["builtins"]+=1
            if reason=="KNOWN_POSTPROCESSING_NAMESPACE":counts["postprocessing"]+=1
            if reason:row=dict(row,exclusion=reason)
        if query and query not in f'{row["kind"]} {row["name"]} {row["id"]}'.casefold():continue
        if start<=total<start+PAGE:entries.append(row)
        total+=1
    result=dict(objects=entries,total=total,pageSize=PAGE)
    if shaders_only:result.update(counts)
    return result


def compute_details(obj):
    counts={}
    kernels=[]
    for group in obj.get('variants',[]):
        slot=group.get('targetRenderer',-1)
        for k in group.get('kernels',[]):
            variants=k.get('uniqueVariants',[])
            sizes=set()
            for v in variants:
                fmt,_,_=classify(bytes(v.get('code') or b''))
                counts[slot,fmt]=counts.get((slot,fmt),0)+1
                sizes.add('x'.join(map(str,v.get('threadGroupSize',[]))))
            kernels.append(f"Renderer {slot} / {k.get('name','?')}   {len(variants)} × [{', '.join(sorted(sizes))}]")
    return dict(name=obj.get('m_Name',''),references=kernels,
                programs=[dict(slot=s,format=f,count=n) for (s,f),n in counts.items()])


def shader_details(shader,unity):
    name=shader.get('m_ParsedForm',{}).get('m_Name') or shader.get('m_Name','')
    groups=shader_program_formats(shader,unity)
    dependencies=shader.get('m_Dependencies',[])
    refs=references(dict(dependencies=dependencies,textures=shader.get('m_NonModifiableTextures',[])))
    return dict(name=name,programs=[dict(slot=slot,format=fmt,count=count) for slot,(counts,_) in groups.items()
                                   for fmt,count in sorted(counts.items())],
                errors=[f'Compiler slot {slot}: {err}' for slot,(_,errors) in groups.items() for err in errors],
                references=refs)


def references(data):
    found=[]

    def visit(value,label,depth):
        if depth>16 or len(found)>=128:return
        if isinstance(value,dict):
            if 'm_FileID' in value and value.get('m_PathID'):
                found.append(f'{label}: file #{value["m_FileID"]}, object {value["m_PathID"]}')
            else:
                for key,child in value.items():
                    visit(child,f'{label}.{key}' if label else str(key),depth+1)
        elif isinstance(value,list):
            for i,child in enumerate(value):
                visit(child,f'{label}[{i}]',depth+1)

    visit(data,'',0)
    return found


def object_row(pid,cl,size,name):
    return dict(id=str(pid),classId=cl,kind=CLASSES.get(cl,f'Class {cl}'),size=size,name=name)

def outline(info,files):
    info['compressionLabel']=', '.join(COMPRESSION.get(c,f'Unknown ({c})') for c in info['compression'])
    if 'metadata_compression' in info:
        info['metadataCompression']=COMPRESSION.get(info['metadata_compression'],'Unknown')
    info['files']=[dict(index=i,name=name,size=len(data),serialized=bool(flag&4))
                   for i,(name,flag,data) in enumerate(files)]
    return info

def serialized_entry(files,node):
    if not 0<=node<len(files):raise ValueError('Internal file index out of range')
    name,flag,data=files[node]
    if not flag&4:raise ValueError('This entry is a resource stream')
    return name,data


def catalog_page(rows, page, query, operation):
    if operation != 'catalog':
        return object_page(rows, page, query)
    from selection import selection_reason
    items=[]
    for row in rows:
        if row["classId"] not in (48,72):
            continue
        if row["classId"] == 48:
            row["exclusion"]=selection_reason(row["name"]) or ""
        items.append(row)
    return dict(objects=items,total=len(items),pageSize=len(items))


def attach_report(body, path, source, project):
    import hashlib
    digest=hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024*1024), b""):
            digest.update(chunk)
    sha=digest.hexdigest()
    body["outputKey"]=sha[:12]
    root=Path(project)/"Assets"/"RecoveredShaders"/sha[:12]
    prefix=hashlib.sha256(source.encode()).hexdigest()[:8]+"_"
    try:
        report=json.loads((root/"ExportReport.json").read_bytes())
        if report.get("input_sha256")!=sha:
            return
        folders={}
        for record in report["shaders"]:
            folder=record["folder"]
            if folder.startswith(prefix) and Path(folder).name==folder:
                folders[folder.split("_",2)[1]]=folder
    except (OSError,ValueError,TypeError,KeyError,IndexError,AttributeError):
        return
    for row in body["objects"]:
        if row["classId"]!=48:continue
        folder=folders.get(row["id"])
        if not folder:
            continue
        try:
            plan=json.loads((root/folder/"ValidationPlan.json").read_bytes())
            row["variants"]=sum(len(p["variants"]) for p in plan["passes"])
        except (OSError,ValueError,TypeError,KeyError):
            continue


def shader_metadata(index,pid):
    """Skip bindings and bytecode, including large Unity 2019 parameter arrays."""
    from unity_reader import (metadata_reader,DecodeBudget,MAX_BLOCK,MAX_VALUE_DEPTH,
                              MAX_SHADER_NAME_SCAN,skip_value,value)
    offset,size,cl,tree=index.objects[pid]
    if cl!=48:return index.read(pid)
    if tree is None or size>MAX_BLOCK:raise ValueError('shader metadata unavailable')
    reader=metadata_reader(index.data,offset,size,index.endian)
    budget=DecodeBudget()
    steps=[MAX_SHADER_NAME_SCAN]
    fields={'m_ParsedForm','m_SubShaders','m_Passes','progVertex','progFragment','progGeometry',
            'progHull','progDomain','progRayTracing','m_SubPrograms','m_PlayerSubPrograms'}
    leaves={'m_Name','m_KeywordNames','m_NameIndices','m_KeywordIndices','m_GlobalKeywordIndices',
            'm_LocalKeywordIndices','m_SerializedKeywordStateMask','m_GpuProgramType'}

    def extract(node,depth=0):
        if depth>MAX_VALUE_DEPTH:raise ValueError('shader nesting exceeds limit')
        kind,_,_,flags,children=node
        budget.charge(values=1,heap=64)
        if kind=='Array' or (children and children[0][0]=='Array'):
            array=node if kind=='Array' else children[0]
            count=reader.count(budget.values)
            budget.charge(heap=16*count)
            result=[extract(array[4][1],depth+1) for _ in range(count)]
            if array[3]&0x4000:reader.align()
        else:
            result={}
            for child in children:
                key=child[1]
                if key in leaves:
                    result[key]=value(reader,child,budget,depth+1)
                elif key in fields:
                    result[key]=extract(child,depth+1)
                else:
                    skip_value(reader,child,steps)
            budget.charge(heap=72*len(result))
        if flags&0x4000:reader.align()
        return result

    data=extract(tree)
    if reader.pos!=size:raise ValueError('incomplete shader metadata')
    return data


def catalog_variants(obj, cl):
    """Count desktop keyword combinations per pass without decoding GPU blobs."""
    from collections import Counter
    from variant_export import STEREO
    if cl==72:
        return sum(len(k['uniqueVariants']) if 'uniqueVariants' in k else int('code' in k)
                   for g in obj['variants'] for k in g['kernels'])
    parsed=obj['m_ParsedForm']
    total=0
    for sub in parsed['m_SubShaders']:
        for pa in sub['m_Passes']:
            names=pa.get('m_NameIndices',[])
            if isinstance(names,dict):names=names.items()
            pairs=((v['first'],v['second']) if isinstance(v,dict) else v for v in names)
            legacy={int(index):label for label,index in pairs}
            stages=[]
            for stage in ('progVertex','progFragment','progGeometry','progHull','progDomain','progRayTracing'):
                prog=pa.get(stage) or {}
                players=prog.get('m_PlayerSubPrograms',[])
                programs=[sp for group in players for sp in group] or prog.get('m_SubPrograms',[])
                if not programs:continue
                desktop=[sp for sp in programs if sp.get('m_GpuProgramType') in range(15,23)]
                keys=set()
                modern=any(players) and parsed.get("m_KeywordNames")
                for sp in desktop or programs:
                    if modern:
                        key=frozenset(parsed['m_KeywordNames'][i] for i in sp['m_KeywordIndices'])
                    else:
                        key=frozenset(legacy.get(i,i) for field in ('m_KeywordIndices','m_GlobalKeywordIndices','m_LocalKeywordIndices')
                                      for i in sp.get(field,[]))
                    if not key & STEREO:keys.add(key)
                if keys:
                    mask=prog.get('m_SerializedKeywordStateMask')
                    scope=({parsed['m_KeywordNames'][i] for i in mask}
                           if mask and parsed.get('m_KeywordNames') else set().union(*keys))
                    stages.append((keys,scope))
            # Shared switches must agree. Independent stage switches can combine.
            if len(stages)==2:
                (a,ak),(b,bk)=stages
                shared=ak & bk
                buckets=Counter(k & shared for k in b)
                total+=sum(buckets[k & shared] for k in a)
            elif stages:
                total+=max(len(keys) for keys,_ in stages)
    return total


def catalog_row(pid,cl,size,read,name):
    try:
        obj=read()
        label=(obj.get('m_ParsedForm') or {}).get('m_Name') or obj.get('m_Name','')
        count=catalog_variants(obj,cl)
    except (ValueError,TypeError,KeyError,IndexError,AttributeError,OverflowError):
        try:label=name()
        except (ValueError,TypeError,KeyError,IndexError,AttributeError,OverflowError):label=""
        count=-1
    return dict(object_row(pid,cl,size,label),variants=count)


def native(path, operation, node, pid, page, query):
    with input_files(path) as (info,files):
        if operation=='outline':return outline(info,files)
        _,data=serialized_entry(files,node)
        index=SerializedFile(data)
        if operation=='catalog':
            rows=(catalog_row(key,cl,size,lambda:shader_metadata(index,key),lambda:index.name(key,extended=True))
                  for key,(_,size,cl,_) in index.objects.items() if cl in (48,72))
            return dict(catalog_page(rows,page,query,operation),unity=index.unity)
        if operation=='objects':
            # Unfiltered pages only touch object metadata and names on that page.
            rows=(object_row(pid,cl,size,index.name(pid) if query and cl in (21,48,72) else '')
                  for pid,(_,size,cl,_) in index.objects.items())
            body=object_page(rows,page,query)
            for row in body['objects']:
                if not query and row['classId'] in (21,48,72):row['name']=index.name(int(row['id']))
            return dict(body,version=index.version,unity=index.unity,target=target_label(index.platform),
                        typeTree='Embedded' if index.has_tree else 'Stripped')
        if pid not in index.objects:raise ValueError('Object no longer exists')
        cl=index.objects[pid][2]
        if cl not in (21,48,72):raise ValueError('Details are available for shaders and materials')
        obj=index.read(pid)
        return (compute_details(obj) if cl==72 else shader_details(obj,index.unity) if cl==48 else
                dict(name=obj.get('m_Name',''),references=references(obj)))


def fallback(path, operation, node, pid, page, query):
    with fallback_files(path) as (info,files):
        if operation=='outline':return dict(outline(info,files),reader='UnityPy')
        name,source=serialized_entry(files,node)
        asset=unitypy_serialized(name,source)
    unity=str(asset.unity_version)
    if operation in ('objects','catalog'):
        rows=[]
        for obj in asset.objects.values():
            cl=int(obj.type.value)
            if operation=='catalog' and cl in (48,72):
                rows.append(catalog_row(obj.path_id,cl,obj.byte_size,lambda:unitypy_value(obj),
                                        lambda:unitypy_value(obj,name_only=True)))
                continue
            name=''
            if cl in (21,48,72):
                try:name=unitypy_value(obj,name_only=True)
                except (AttributeError,ValueError,TypeError):pass
            rows.append(object_row(obj.path_id,cl,obj.byte_size,name))
        return dict(catalog_page(rows,page,query,operation),unity=unity,target=str(asset.target_platform),reader='UnityPy',
                    version=asset.header.version,typeTree='Embedded' if asset._enable_type_tree else 'Stripped')
    obj=asset.objects.get(pid)
    if obj is not None and int(obj.type.value) in (21,48,72):
        data=unitypy_value(obj)
        return (compute_details(data) if int(obj.type.value)==72 else shader_details(data,unity) if int(obj.type.value)==48 else
                dict(name=data.get('m_Name',''),references=references(data)))
    raise ValueError('Shader or material no longer exists')


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation',choices=('discover','outline','objects','details','catalog'))
    parser.add_argument('paths',nargs='+')
    parser.add_argument('--node',type=int,default=0)
    parser.add_argument('--id',type=int,default=0)
    parser.add_argument('--page',type=int,default=0)
    parser.add_argument('--project',default='')
    parser.add_argument('--source',default='')
    parser.add_argument('--query',default='')
    parser.add_argument('--reader',choices=('native','unitypy'),default='native')
    args=parser.parse_args(argv)
    try:
        if args.operation=='discover':
            result=discover(args.paths)
        else:
            if len(args.paths)!=1 or args.page<0:raise ValueError('Choose one input and a valid page')
            reader=native if args.reader=='native' else fallback
            result=reader(args.paths[0],args.operation,args.node,args.id,args.page,args.query)
        if args.operation=='catalog' and args.project:
            attach_report(result,args.paths[0],args.source,args.project)
        print(json.dumps(result,ensure_ascii=True,separators=(',',':')),flush=True)
        return 0
    except Exception as ex:
        print(str(ex),file=sys.stderr)
        return 2


if __name__=='__main__':
    sys.exit(main())
