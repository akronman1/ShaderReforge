"""Publish batches by rename, using an OS lock shared by cooperating exporters."""
import json
import os
import re
import stat
from collections import Counter
from contextlib import contextmanager
from pathlib import Path


class ExportConflict(ValueError):
    pass


def plain_path(path):
    """Reject links, Windows junctions and unexpected non-directory ancestors."""
    for ancestor in reversed([path,*path.parents]):
        try:
            info=ancestor.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info,'st_file_attributes',0)&0x400:
            raise ExportConflict(f'Linked export path: {ancestor}')
        if ancestor!=path and not stat.S_ISDIR(info.st_mode):
            raise ExportConflict(f'Invalid export path: {ancestor}')


@contextmanager
def publish_lock(project):
    lock=project/'.shaderreforge-export.lock'
    plain_path(lock)
    with lock.open('a+b') as stream:
        stream.seek(0)
        try:
            if os.name=='nt':
                import msvcrt
                msvcrt.locking(stream.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError as ex:
            raise ExportConflict('Another ShaderReforge export is in progress') from ex
        yield


def published_shaders(target,digest):
    plain_path(target)
    if not target.exists():return {}
    if not target.is_dir():raise ExportConflict('Existing export is not a directory')
    batches=[target,*sorted(path for path in target.glob('Batch-*') if not path.name.endswith('.meta'))]
    rows={}
    for batch in batches:
        manifest=batch/'ExportReport.json'
        plain_path(manifest)
        try:
            if manifest.stat().st_size>64*1024**2:raise ExportConflict(f'Oversized export report: {manifest}')
            payload=json.loads(manifest.read_bytes())
            if payload['input_sha256']!=digest:raise ExportConflict('Existing export belongs to a different input')
            for row in payload['shaders']:
                if row['status'] not in ('DESKTOP_CANDIDATE','OBSERVED_ONLY_CANDIDATE','RESEARCH_DEPENDENCY_CANDIDATE','INFERRED_STAGE_CANDIDATE'):continue
                folder=row['folder']
                if not folder or folder in ('.','..') or any(c in folder for c in '/\\:'):
                    raise ExportConflict('Invalid existing export folder')
                key=folder.casefold()
                if key in rows:raise ExportConflict('Duplicate shader identity in existing export')
                source=batch/folder/'Recovered.shader'
                plain_path(source)
                rows[key]=(row,source)
        except (OSError,ValueError,TypeError,KeyError) as ex:
            raise ExportConflict(f'Cannot read existing export inventory {manifest}: {ex}') from ex
    return rows


_SHADER=re.compile(r'\bShader\s+"((?:[^"\\]|\\.)*)"')
_PASS=re.compile(r'(?im)^\s*Name\s+"((?:[^"\\]|\\.)*)"')
_COMMENT=re.compile(r'"(?:[^"\\]|\\.)*"|//[^\n]*|/\*[\s\S]*?\*/')


def shader_declarations(path, *, passes=False):
    def remove_comment(match):
        return match[0] if match[0].startswith('"') else '\n' * match[0].count('\n')+' '

    with path.open('rb') as stream:
        source=stream.read(32*1024**2+1)
    if len(source)>32*1024**2:raise ExportConflict(f'Oversized existing shader: {path}')
    source=_COMMENT.sub(remove_comment,source.decode('utf-8-sig',errors='replace'))
    name=_SHADER.search(source)
    if not name:return None,set()
    declared=Counter(match[1].upper() for match in _PASS.finditer(source)) if passes else {}
    return name[1],{label for label,count in declared.items() if count==1}


def check_shader_names(assets, new_names):
    if len({name.casefold() for name in new_names})!=len(new_names):
        raise ExportConflict('Duplicate ShaderLab name in pending batch')
    if not new_names:return
    names={name.casefold() for name in new_names}
    for root,dirs,files in os.walk(assets,followlinks=False):
        root=Path(root)
        dirs[:]=[d for d in dirs if not getattr((root/d).lstat(),'st_file_attributes',0)&0x400]
        for file in files:
            if not file.lower().endswith('.shader'):continue
            path=root/file
            if path.is_symlink() or getattr(path.lstat(),'st_file_attributes',0)&0x400:continue
            name,_=shader_declarations(path)
            if name and name.casefold() in names:
                raise ExportConflict(f'ShaderLab name already exists: {name} ({path})')
