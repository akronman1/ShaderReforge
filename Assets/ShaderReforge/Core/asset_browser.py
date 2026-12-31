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
    for row in rows:
        if shaders_only and row["classId"] not in (48,72):continue
        if query and query not in f'{row["kind"]} {row["name"]} {row["id"]}'.casefold():continue
        if start<=total<start+PAGE:entries.append(row)
        total+=1
    return dict(objects=entries,total=total,pageSize=PAGE)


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


def native(path, operation, node, pid, page, query):
    with input_files(path) as (info,files):
        if operation=='outline':return outline(info,files)
        _,data=serialized_entry(files,node)
        index=SerializedFile(data)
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
    if operation=='objects':
        rows=[]
        for obj in asset.objects.values():
            cl=int(obj.type.value)
            name=''
            if cl in (21,48,72):
                try:name=unitypy_value(obj,name_only=True)
                except (AttributeError,ValueError,TypeError):pass
            rows.append(object_row(obj.path_id,cl,obj.byte_size,name))
        return dict(object_page(rows,page,query),unity=unity,target=str(asset.target_platform),reader='UnityPy',
                    version=asset.header.version,typeTree='Embedded' if asset._enable_type_tree else 'Stripped')
    obj=asset.objects.get(pid)
    if obj is not None and int(obj.type.value) in (21,48,72):
        data=unitypy_value(obj)
        return (compute_details(data) if int(obj.type.value)==72 else shader_details(data,unity) if int(obj.type.value)==48 else
                dict(name=data.get('m_Name',''),references=references(data)))
    raise ValueError('Shader or material no longer exists')


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation',choices=('discover','outline','objects','details'))
    parser.add_argument('paths',nargs='+')
    parser.add_argument('--node',type=int,default=0)
    parser.add_argument('--id',type=int,default=0)
    parser.add_argument('--page',type=int,default=0)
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
        print(json.dumps(result,ensure_ascii=True,separators=(',',':')),flush=True)
        return 0
    except Exception as ex:
        print(str(ex),file=sys.stderr)
        return 2


if __name__=='__main__':
    sys.exit(main())
