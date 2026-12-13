"""Verify stage requests against named plans, source bytes and original payloads."""
import argparse
import collections
import hashlib
import json
import re
from pathlib import Path

def digest(data):
    return hashlib.sha256(data).hexdigest()

def validate(export,analysis,checks):
    original=json.loads((analysis/'report.json').read_bytes())
    report=json.loads((export/'ExportReport.json').read_bytes())
    if report['input_sha256']!=original['input_sha256']:
        raise ValueError('Different input')
    inventory={}
    for root in checks:
        for path in sorted(root.glob('*/checks.tsv')):
            rows=collections.defaultdict(list)
            for line in path.read_text(encoding='utf-8-sig').splitlines():
                row=line.split('\t',9)
                rows[row[0]].append(row)
            for p in (path.parent/'Assets/Recovered').glob('*/ValidationPlan.json'):
                plan=json.loads(p.read_bytes())
                source=p.with_name('Recovered.shader').read_bytes()
                if digest(source)!=plan['sourceSha256']:
                    raise ValueError('Changed compiler input')
                inventory[plan['shader']]=(source,plan,rows[plan['shader']],path)
    results=[]
    for item in report['shaders']:
        if item['status']=='BLOCKED':continue
        folder=export/item['folder']
        plan=json.loads((folder/'ValidationPlan.json').read_bytes())
        name=plan['shader']
        source=(folder/'Recovered.shader').read_bytes()
        if name!=item['shader'] or digest(source)!=plan['sourceSha256']:
            raise ValueError('Source mismatch '+name)
        compiled,checked,rows,path=inventory[name]
        # An earlier compiler request is reusable only for identical plans
        # and identical bytes from the first SubShader through end of file.
        sep=b'\n SubShader {'
        if sep not in source or sep not in compiled or compiled.split(sep,1)[1]!=source.split(sep,1)[1] or plan['passes']!=checked['passes']:
            raise ValueError('Changed pass '+name)
        expected=[]
        inferred=0
        for p in plan['passes']:
            for row in p['variants']:
                inferred+=int(row.get('inferredPair',False))
                for stage in ('Vertex','Fragment'):
                    sha=row[stage.lower()+'Sha256']
                    file=(analysis/original['unique_programs'][sha]['file']).resolve()
                    if not file.is_relative_to(analysis.resolve()) or digest(file.read_bytes())!=sha:
                        raise ValueError('Invalid original DXBC')
                    expected.append([name,str(p['subshader']),str(p['passIndex']),stage,' '.join(row['keywords']),
                                     row['marker'],sha,str(row.get('inferredPair',False))])
        if [r[:8] for r in rows]!=expected or not all(len(r)==10 and re.fullmatch('[a-f0-9]{64}',r[8]) for r in rows):
            raise ValueError('Incomplete or failed checks '+name)
        results.append(dict(shader=name,source=plan['sourceSha256'],compiledSource=checked['sourceSha256'],
                            propertiesOnlyDifference=compiled!=source,checks=str(path),stages=len(rows),passes=len(plan['passes']),
                            inferredPairs=inferred,withMessages=sum(bool(x[9]) for x in rows)))
    return {**{k:sum(r[k] for r in results) for k in ('stages','passes','inferredPairs','withMessages','propertiesOnlyDifference')},
            'shaders':len(results),'details':results}

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('export',type=Path)
    p.add_argument('analysis',type=Path)
    p.add_argument('checks',nargs='+',type=Path,help='Compiler work roots. Later runs replace whole shaders.')
    print(json.dumps(validate(**vars(p.parse_args())),ensure_ascii=False,indent=2))
