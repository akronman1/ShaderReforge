"""Exercise the spawn path and cross-shader ordering on a tiny saved analysis."""
import json
import io
from contextlib import redirect_stdout
from concurrent.futures import Future
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'Assets/ShaderReforge/Core'))
from project_export import export_report
from parallel_jobs import worker_pool, export_progress
from shader_decompiler import _decode_program


class ParallelTests(unittest.TestCase):
    def test_progress_order(self):
        independent=Future()
        independent.set_result(({},[]))
        deferred=Future()
        deferred.set_result(None)
        output=io.StringIO()
        with redirect_stdout(output):
            notify=export_progress(2)
            notify('second',independent)
            notify('first',deferred)
            self.assertEqual(output.getvalue().splitlines(),['SR_EXPORT 1 2'])
            notify('first')
            notify('second')
        self.assertEqual(output.getvalue().splitlines(),['SR_EXPORT 1 2','SR_EXPORT 2 2'])

    def test_program_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            data=b'bad'
            expected=_decode_program(root/'serial.dxbc',data,False)
            with worker_pool(2) as pool:
                result=pool.submit(_decode_program,root/'parallel.dxbc',data,False).result()
            self.assertEqual(expected,result)
            self.assertEqual(result['ir_status'],'ERROR')
            self.assertEqual((root/'parallel.dxbc').read_bytes(),data)

    def test_dependencies(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            source=root/'analysis'
            rows=[]
            for name,ref in [('Owner','Target'),('Missing','UnknownShader'),('Target','Diffuse'),
                             ('CycleA','CycleB'),('CycleB','CycleA')]:
                folder=source/'shaders'/name
                folder.mkdir(parents=True)
                rows.append(dict(folder='shaders/'+name,name=name,errors=[],unity_version='2019.4.31f1'))
                parsed=dict(m_Name=name,m_FallbackName=ref,m_PropInfo=dict(m_Props=[]),
                            m_SubShaders=[dict(m_Tags={},m_LOD=0,m_Passes=[
                                dict(m_Type=1,m_UseName='Standard/DEFERRED')])])
                (folder/'metadata.json').write_text(json.dumps(dict(m_ParsedForm=parsed)))
                (folder/'variants.json').write_text('[]')
            report=dict(input='test',input_sha256='1'*64,shaders=rows,status='EXTRACTED',excluded_shaders=[])
            (source/'report.json').write_text(json.dumps(report))
            outputs=[]
            for workers in (1,3):
                project=root/str(workers)
                (project/'ProjectSettings').mkdir(parents=True)
                (project/'ProjectSettings/ProjectVersion.txt').write_text('m_EditorVersion: 2022.3.22f1')
                assets=project/'Assets'
                assets.mkdir()
                summary=export_report(source,project,compatibility=False,workers=workers)
                self.assertEqual(summary['statuses'],{'DESKTOP_CANDIDATE':2,'BLOCKED':3})
                outputs.append({p.relative_to(assets):p.read_bytes() for p in assets.rglob('*') if p.is_file()})
            self.assertEqual(*outputs)
