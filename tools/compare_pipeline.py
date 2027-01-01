"""Differential checks on a saved analysis and an already verified export.

Run from a branch checkout with SHADERREFORGE_NATIVE set. No source project
files are modified. A temporary project holds the new export.
"""
import argparse
import collections
import hashlib
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'Assets/ShaderReforge/Core'))
import dxbc
import native_bridge as bridge
import project_export
import unity_reader


def check_bundle(path):
    digest=None
    for lib in (None,unity_reader._NATIVE):
        start=time.perf_counter()
        h=hashlib.sha256()
        with patch.object(unity_reader,'_NATIVE',lib),unity_reader.input_files(path) as (_,files):
            for _,flags,data in files:
                if not flags&4:continue
                h.update(len(data).to_bytes(8,'little'))
                for i in range(0,len(data),1024**2):
                    h.update(data[i:i+1024**2])
        print('Read serialized data', 'DLL' if lib else 'Python',round(time.perf_counter()-start,3),'s',flush=True)
        if digest is not None and h.digest()!=digest:
            raise AssertionError(f'Bundle data differs: {path}')
        digest=h.digest()


def check_programs(root):
    times=[0.0,0.0]
    count=0
    for path in (root/'programs').rglob('*.dxbc'):
        data=path.read_bytes()
        reports=[]
        for i,fn in enumerate((None,bridge._transform)):
            with patch.object(bridge,'_transform',fn):
                start=time.perf_counter()
                reports.append(dxbc.analyze(data))
                times[i]+=time.perf_counter()-start
        if reports[0]!=reports[1]:
            raise AssertionError(f'DXBC mismatch: {path}')
        count+=1
    if not count:raise ValueError('No DXBC programs found')
    print(f'{count} DXBC reports match. Python {times[0]:.3f}s, DLL {times[1]:.3f}s',flush=True)


def hashes(folder):
    files={}
    for shader in folder.glob('*/*'):
        if not shader.is_dir():continue
        for name in ('Recovered.shader','ValidationPlan.json'):
            path=shader/name
            if path.is_file():files[path.relative_to(folder)]=hashlib.sha256(path.read_bytes()).digest()
    return files


def check_export(analysis,reference):
    counts=collections.Counter()
    transform=bridge.transform
    def track(op,data):
        result=transform(op,data)
        counts[op,result is not None]+=1
        return result
    expected=hashes(reference)
    if not expected:raise ValueError('Expected an Assets/RecoveredShaders directory with reference files')
    with tempfile.TemporaryDirectory() as work,patch.object(bridge,'transform',track):
        project=Path(work)
        (project/'ProjectSettings').mkdir()
        (project/'ProjectSettings/ProjectVersion.txt').write_text('m_EditorVersion: 2022.3.22f1\n')
        (project/'Assets').mkdir()
        project_export.export_report(analysis,project,True,compatibility=False,modern=True)
        actual=hashes(project/'Assets/RecoveredShaders')
    errors=[p for p in actual.keys()|expected.keys() if actual.get(p)!=expected.get(p)]
    print('Rust calls by (operation, success)',counts)
    if errors:raise AssertionError(f'{len(errors)} mismatches, first: {errors[0]}')
    print(f'{len(actual)} files identical')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundle',type=Path)
    parser.add_argument('--analysis',type=Path)
    parser.add_argument('--reference',type=Path,help='Assets/RecoveredShaders for this analysis only')
    args=parser.parse_args()
    if not bridge._transform or not bridge._lzma:parser.error('Build the current DLL and set SHADERREFORGE_NATIVE')
    if not (args.bundle or args.analysis):parser.error('Pass --bundle or --analysis')
    if args.reference and not args.analysis:parser.error('--reference requires --analysis')
    if args.bundle:check_bundle(args.bundle)
    if args.analysis:check_programs(args.analysis)
    if args.reference:check_export(args.analysis,args.reference)


if __name__=='__main__':main()
