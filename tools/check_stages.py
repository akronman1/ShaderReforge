"""Run explicit Unity VS/PS checks in new disposable Built-in projects."""
import argparse, concurrent.futures, json, shutil, subprocess
from pathlib import Path
def run(args):
    groups=[[] for _ in range(args.jobs)]
    sizes=[0]*args.jobs
    files=list(args.export.glob('*/ValidationPlan.json'))
    assert files and all(p.parent.resolve().parent==args.export.resolve() for p in files)
    data={p:json.loads(p.read_bytes()) for p in files}
    names={d['shader']:p for p,d in data.items()}
    def cost(p):return sum(len(a['variants']) for a in data[p]['passes'])
    for p in sorted(files,key=lambda p:(-cost(p),p.name,str(p))):
        i=sizes.index(min(sizes))
        groups[i].append(p)
        sizes[i]+=cost(p)
    def shard(i):
        project=args.work.resolve()/str(i)
        (project/'Assets/Editor').mkdir(parents=True)
        (project/'ProjectSettings').mkdir()
        (project/'Packages').mkdir()
        (project/'ProjectSettings/ProjectVersion.txt').write_text('m_EditorVersion: 2022.3.22f1\n')
        (project/'Packages/manifest.json').write_text('{"dependencies":{"com.unity.modules.jsonserialize":"1.0.0"}}')
        shutil.copyfile(Path(__file__).with_name('CheckStages.cs'),project/'Assets/Editor/CheckStages.cs')
        def source(p):
            folder=project/'Assets/Recovered'/p.parent.name
            if not folder.exists():
                folder.mkdir(parents=True)
                shutil.copyfile(p.with_name('Recovered.shader'),folder/'Recovered.shader')
                for edge in data[p].get('researchDependencies',[]):
                    source(names[edge['resolved'].rsplit('/',1)[0]])
            return folder
        for p in groups[i]:shutil.copyfile(p,source(p)/p.name)
        command=[str(args.unity),'-batchmode','-quit','-force-d3d11','-job-worker-count','2','-buildTarget','Win64','-projectPath',str(project),'-executeMethod','CheckStages.Run','-logFile',str(project/'compile.log')]
        return subprocess.run(command).returncode
    args.work.mkdir(exist_ok=False)
    print('Tuples per project',sizes,flush=True)
    with concurrent.futures.ThreadPoolExecutor(args.jobs) as pool:
        results=list(pool.map(shard,range(args.jobs)))
    print('Unity exit codes',results)
    if any(results):raise SystemExit(1)
if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('unity','export','work'):p.add_argument(name,type=Path)
    p.add_argument('--jobs',type=int,default=1,choices=range(1,13))
    run(p.parse_args())
