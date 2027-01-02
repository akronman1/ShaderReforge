"""Exercise worker isolation and cross-shader ordering on a tiny saved analysis."""
import os
import struct
from contextvars import ContextVar
from threading import Barrier, get_ident
from unittest.mock import patch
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
    @unittest.skipUnless(os.getenv('SHADERREFORGE_NATIVE'), 'requires the Rust DLL')
    def test_rayon_binary_stage(self):
        from dxbc import analyze
        from lift2 import binary_stage, lift, program_packet, program_result
        from native_bridge import transform
        # A minimal vertex stage with one output and a return instruction.
        output = struct.pack('<8I', 1, 8, 32, 0, 1, 3, 0, 15) + b'SV_Position\0'
        tokens = struct.pack('<3I', 0x10050, 3, 0x0100003e)
        body = b''
        offsets = []
        for tag, payload in [(b'ISGN', bytes(8)), (b'OSGN', output), (b'SHDR', tokens)]:
            offsets.append(44 + len(body))
            body += tag + struct.pack('<I', len(payload)) + payload
        data = b'DXBC' + bytes(16) + struct.pack('<6I', 1, 44+len(body), 3, *offsets) + body
        full = analyze(data)
        expected = lift(full)
        packet = program_packet(data)
        synchronous = transform(20, packet)
        self.assertIsNotNone(synchronous)
        self.assertEqual(program_result(synchronous)['hlsl'], expected)
        overlapping = bytearray(data)
        overlapping[36:40] = overlapping[32:36]
        self.assertIsNone(transform(20, program_packet(bytes(overlapping))))
        with patch.dict(os.environ, SHADERREFORGE_PARALLEL='rust'):
            with worker_pool(3) as pool:
                self.assertTrue(pool.native_programs)
                tasks = [pool.submit(program_result, packet=packet) for _ in range(24)]
                for task in tasks:
                    self.assertEqual(task.result(timeout=10), program_result(synchronous))
                with tempfile.TemporaryDirectory() as tmp:
                    path = Path(tmp)/'stage.dxbc'
                    with patch('shader_decompiler.analyze', side_effect=AssertionError('fallback')):
                        result = pool.submit(_decode_program, path, data, False, packet=packet).result(timeout=10)
                    self.assertEqual(result['ir_status'], 'PARSED')
                    self.assertEqual(path.with_suffix('.native.hlsl').read_text(encoding='utf8'), expected)
                    failed = pool.submit(_decode_program, path, b'bad', False, packet=program_packet(b'bad'))
                    self.assertEqual(failed.result(timeout=10)['ir_status'], 'ERROR')
                tasks = [pool.submit(lambda: analyze(data, binary_stage=binary_stage)) for _ in range(12)]
                for task in tasks:
                    summary = task.result(timeout=10)
                    self.assertEqual(summary['hlsl'], expected)
                    self.assertEqual(summary['opcode_histogram'], full['opcode_histogram'])
                    self.assertEqual(summary['instruction_count'], full['instruction_count'])

    @unittest.skipUnless(os.getenv('SHADERREFORGE_NATIVE'), 'requires the Rust DLL')
    def test_rayon_slots(self):
        state = ContextVar('worker_state')
        gate = Barrier(3, timeout=10)

        def initialize():
            state.set([get_ident(), 0])

        def job():
            local = state.get()
            self.assertEqual(local[0], get_ident())
            local[1] += 1
            gate.wait()
            return get_ident(), local[1]

        with patch.dict(os.environ, SHADERREFORGE_PARALLEL='rust'):
            with worker_pool(3, initialize) as pool:
                self.assertEqual(pool.backend, 'rust')
                for count in range(1, 4):
                    tasks = [pool.submit(job) for _ in range(3)]
                    results = [f.result(timeout=15) for f in tasks]
                    self.assertEqual(len(set(results)), 3)
                    self.assertEqual({value for _, value in results}, {count})
                with self.assertRaises(ZeroDivisionError):
                    pool.submit(lambda: 1/0).result(timeout=10)
                tasks = [pool.submit(abs, -i) for i in range(100)]
                self.assertEqual([f.result(timeout=10) for f in tasks], list(range(100)))
            self.assertIsNone(state.get(None))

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
