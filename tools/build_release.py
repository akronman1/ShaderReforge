"""Build and verify deterministic local ShaderReforge archives."""
import argparse
import gzip
import hashlib
import io
import json
import re
import tarfile
import zipfile
from pathlib import Path

PREFIX='Assets/ShaderReforge'
GUID=re.compile(rb'(?m)^guid: ([0-9a-f]{32})\r?$')
TEXT_FILES={'.meta','.md','.cs','.asmdef','.py','.json','.txt'}


def describe(data):
    return {'size':len(data),'sha256':hashlib.sha256(data).hexdigest()}

def canonical(path):
    blob=path.read_bytes()
    return blob.replace(b'\r\n',b'\n') if path.suffix in TEXT_FILES or path.name=='.gitignore' else blob


def content(root):
    product=root/PREFIX
    assets={str(path.relative_to(root).as_posix()):canonical(path)
            for path in product.rglob('*') if path.is_file() and '__pycache__' not in path.parts and path.suffix!='.pyc'}
    assets[PREFIX+'.meta']=canonical(root/(PREFIX+'.meta'))
    guids={}
    for path,blob in sorted(assets.items()):
        if path.endswith('.meta'):
            match=GUID.search(blob)
            if not match:raise ValueError('Missing GUID: '+path)
            guid=match[1].decode()
            if guid in guids:raise ValueError('Duplicate GUID: '+guid)
            guids[guid]=path[:-5]
    if any(not path.endswith('.meta') and path+'.meta' not in assets for path in assets):
        raise ValueError('Missing Unity meta file')
    return assets,guids


def manifest(assets,guids):
    return {'product':'ShaderReforge','release':json.loads(assets[PREFIX+'/package.json'])['version'],'unity':'2022.3.22f1','productRoot':PREFIX,
            'editorAssembly':'ShaderReforge.Editor','cli':'shaderreforge','assetGuids':guids,
            'files':[{'path':path,**describe(data)} for path,data in sorted(assets.items())]}


def unity_package(path,assets,guids):
    expected={}
    with path.open('wb') as stream, gzip.GzipFile(filename='',fileobj=stream,mode='wb',mtime=0) as compressed, \
         tarfile.open(fileobj=compressed,mode='w',format=tarfile.GNU_FORMAT) as pack:
        for guid,dest in sorted(guids.items()):
            folder=tarfile.TarInfo(guid)
            folder.type=tarfile.DIRTYPE
            folder.mode=0o755
            pack.addfile(folder)
            entries={'pathname':dest.encode(), 'asset.meta':assets[dest+'.meta']}
            if dest in assets:entries['asset']=assets[dest]
            for name,data in sorted(entries.items()):
                entry=tarfile.TarInfo(guid+'/'+name)
                entry.size=len(data)
                entry.mode=0o644
                pack.addfile(entry,io.BytesIO(data))
                expected[entry.name]=data
    with gzip.open(path,'rb') as f:
        while f.read(1024**2):pass
    with tarfile.open(path,'r:gz') as check:
        members=[m for m in check if m.isfile()]
        assert len(members)==len(expected)
        assert {m.name:check.extractfile(m).read() for m in members}==expected


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source',type=Path)
    parser.add_argument('dist',type=Path)
    parser.add_argument('--manifest-only',action='store_true')
    a=parser.parse_args()
    root=a.source.resolve()
    assets,guids=content(root)
    base=manifest(assets,guids)
    if a.manifest_only:
        (root/'PACKAGE_MANIFEST.json').write_text(json.dumps(base,indent=2,sort_keys=True)+'\n',encoding='utf-8',newline='\n')
        return
    assert json.loads((root/'PACKAGE_MANIFEST.json').read_bytes())==base, 'Source manifest is stale'
    dist=a.dist.resolve()
    dist.mkdir(parents=True,exist_ok=True)
    name='ShaderReforge_'+base['release']
    pack=dist/(name+'.unitypackage')
    unity_package(pack,assets,guids)
    source=dist/(name+'_Source.zip')
    documents=[*root.glob('*.md'),*root.glob('docs/**/*.md'),*root.glob('docs/**/*.json')]
    extra=[*documents,root/'native/Cargo.toml',root/'native/Cargo.lock',*root.glob('native/src/**/*.rs'),
           root/'native/src/unity_layouts.json',root/'native/src/lighting_profiles.json',
           root/'LICENSE',root/'.gitignore',root/'PACKAGE_MANIFEST.json',
           *root.glob('tests/*.py'),*root.glob('tools/*.py'),*root.glob('tools/*.cs'),*root.glob('tools/*.txt'),
           root/'tools/Probe.compute',root/'tools/Test.shader',root/'tools/Properties.shader',root/'tools/Scopes.shader']
    if any(Path(p).suffix not in TEXT_FILES for p in assets):
        raise ValueError('Unexpected asset in product directory')
    contents={**assets,**{path.relative_to(root).as_posix():canonical(path) for path in extra}}
    with zipfile.ZipFile(source,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=9) as output:
        for name,data in sorted(contents.items()):
            entry=zipfile.ZipInfo(name,(1980,1,1,0,0,0))
            entry.compress_type=zipfile.ZIP_DEFLATED
            entry.external_attr=0o100644<<16
            output.writestr(entry,data)
    with zipfile.ZipFile(source) as check:
        assert check.testzip() is None
        assert {name:check.read(name) for name in check.namelist()}==contents
    base['archives']={path.name:describe(path.read_bytes()) for path in (pack,source)}
    (dist/'PACKAGE_MANIFEST.json').write_text(json.dumps(base,indent=2,sort_keys=True)+'\n',encoding='utf-8',newline='\n')
    for doc in documents:
        target=dist/doc.relative_to(root)
        target.parent.mkdir(parents=True,exist_ok=True)
        target.write_bytes(canonical(doc))
    (dist/'LICENSE').write_bytes(canonical(root/'LICENSE'))
    checksums=dist/'SHA256SUMS.txt'
    checksums.write_text(''.join(f"{describe(path.read_bytes())['sha256']}  {path.relative_to(dist).as_posix()}\n"
                               for path in sorted(dist.rglob('*')) if path.is_file() and path!=checksums),
                         encoding='utf-8',newline='\n')
    print(f'{len(assets)} Unity paths, {len(guids)} GUIDs and two verified archives')


if __name__=='__main__':
    main()
