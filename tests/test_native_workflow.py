"""Exercise the actual DLL entry points without a Unity installation."""
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'Assets/ShaderReforge/Core'))
import pipeline_bridge
import project_export
import shader_decompiler


class LayoutTests(unittest.TestCase):
    def test_native_lighting_profiles_match_reference(self):
        import variant_export as ve
        path = Path(__file__).resolve().parents[1] / 'native/src/lighting_profiles.json'
        profiles = json.loads(path.read_bytes())
        qualified = [
            dict(mode=m, pragma=p, keys=sorted(u), skip=sorted(skip),
                 rows=sorted(sorted(row) for row in states))
            for m, p, u, skip, states in ve.LIGHTING_PROFILES
        ]
        self.assertEqual(profiles['qualified'], qualified)
        for profile in profiles['legacy']:
            with self.subTest(pragma=profile['pragma']):
                rows = {frozenset(row) for row in profile['rows']}
                pa = {'m_State': {'m_Tags': {'tags': {'LightMode': profile['mode']}}}}
                fixed, groups = ve.native_domain(pa, rows, {})
                self.assertEqual(ve.expanded_domain(fixed, groups), rows)

    def test_native_unity_layouts_match_reference(self):
        source = Path(__file__).resolve().parents[1] / 'native/src/unity_layouts.json'
        tables = json.loads(source.read_bytes())
        guards = tables.pop('guards')
        for field, value in tables.items():
            with self.subTest(field=field):
                expected = getattr(project_export, field)
                self.assertEqual(value, json.loads(json.dumps(expected, default=sorted)))
        for field, lines in guards.items():
            with self.subTest(guard=field):
                self.assertEqual(lines, project_export.grouped_declarations({}, {}, {field}))


@unittest.skipUnless(pipeline_bridge._pipeline, 'requires sr_pipeline_v1')
@patch.dict(os.environ, SHADERREFORGE_PARALLEL='rust')
class PipelineTests(unittest.TestCase):
    def test_analysis_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
            src = Path(tmp) / 'bundle'
            src.write_bytes(b'world')
            root = Path(tmp) / 'analysis'
            args = [str(src), '-o', str(root), '--workers', '2']
            rows = [('sample.assets', 42, 21, '2022.3.22f1', 19,
                     {'m_Name': 'material', 'm_Shader': {'m_PathID': 5}}, None)]
            with patch('unity_reader.native_objects', return_value=iter(x for x in rows)), \
                    patch('shader_decompiler._run', side_effect=AssertionError('Python analysis')):
                self.assertEqual(shader_decompiler.main(args), 0)
            report = (root / 'report.json').read_bytes()
            material, = json.loads(report)['materials']
            self.assertEqual(material['name'], 'material')
            self.assertEqual(json.loads((root / material['file']).read_bytes()), rows[0][5])
            with redirect_stderr(io.StringIO()) as errors:
                self.assertEqual(shader_decompiler.main(args), 2)
            self.assertIn('no overwrite', errors.getvalue())
            self.assertEqual((root / 'report.json').read_bytes(), report)

    def test_publish_reuse_and_staging(self):
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
            project = Path(tmp)
            (project / 'ProjectSettings').mkdir()
            (project / 'ProjectSettings/ProjectVersion.txt').write_text('m_EditorVersion: 2022.3.22f1')
            assets = project / 'Assets'
            assets.mkdir()
            root = project / 'analysis'
            folder = root / 'shaders/test'
            folder.mkdir(parents=True)
            row = dict(name='Example', folder='shaders/test', errors=[], unity_version='2022.3.22f1')
            report = dict(input='world', input_sha256='a'*64, shaders=[row],
                          excluded_shaders=[], status='EXTRACTED')
            (root / 'report.json').write_text(json.dumps(report))
            passes = [dict(m_Type=2, m_TextureName='_Grab'), dict(m_Type=1, m_UseName='Standard/DEFERRED')]
            parsed = dict(m_Name='Example', m_PropInfo=dict(m_Props=[]), m_FallbackName='Diffuse',
                          m_SubShaders=[dict(m_Tags={}, m_LOD=0, m_Passes=passes)])
            (folder / 'metadata.json').write_text(json.dumps(dict(m_ParsedForm=parsed)))
            (folder / 'variants.json').write_text('[]')
            def export(parent=None):
                return project_export.export_report(root, project, output_parent=parent,
                                                    compatibility=False, workers=2)
            with patch('project_export._make_builder', side_effect=AssertionError('Python builder')), \
                    patch('project_export.assemble', side_effect=AssertionError('Python assembly')):
                self.assertEqual(export()['statuses'], {'DESKTOP_CANDIDATE': 1})
                path, = assets.rglob('Recovered.shader')
                original = path.read_bytes()
                self.assertIn(b'GrabPass', original)
                self.assertEqual(export()['reused'], 1)
                self.assertEqual(path.read_bytes(), original)
                with self.assertRaises(project_export.Blocked):
                    export(assets / 'wrong')
                stage = project / 'stage'
                export(stage)
                with self.assertRaisesRegex(project_export.Blocked, 'already exists'):
                    export(stage)
                self.assertEqual(next(stage.rglob('Recovered.shader')).read_bytes(), original)
            with patch.dict(os.environ, SHADERREFORGE_PARALLEL='process'):
                other = project / 'reference'
                project_export.export_report(root, project, output_parent=other, compatibility=False)
                self.assertEqual(next(other.rglob('Recovered.shader')).read_bytes(), original)
