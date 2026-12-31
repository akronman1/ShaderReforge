import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'Assets/ShaderReforge/Core'))
import selection as s
from dependency_graph import DependencyGraph, DependencyError


class BuiltinTests(unittest.TestCase):
    def test_inventory(self):
        self.assertEqual((len(s.BUILTIN_EXTRA),len(s.DEFAULT_RESOURCES),len(s.EDITOR_RESOURCES)),(196,6,92))
        self.assertEqual(len(s.KNOWN_BUILTINS),299)
        self.assertEqual(len(s.RUNTIME_BUILTINS),202)
        self.assertFalse(s.RUNTIME_BUILTINS & s.EDITOR_RESOURCES)
        for name in s.KNOWN_BUILTINS:
            self.assertTrue(name and name.strip()==name)
            self.assertEqual(s.selection_reason(name),'KNOWN_BUILTIN_NAME')
            self.assertIsNone(s.selection_reason(name,include_known=True))
            self.assertIsNone(s.selection_reason(name,names=[name]))

    def test_runtime_names(self):
        for name in ['Nature/SpeedTree8','Skybox/Panoramic','Legacy Shaders/Particles/Additive',
                     'Hidden/Nature/Terrain/Utilities','Hidden/TerrainEngine/PaintHeight','GUI/Text Shader']:
            self.assertIn(name,s.RUNTIME_BUILTINS)
        for name in s.PARTICLE_ALIASES:
            self.assertIn('Legacy Shaders/'+name,s.RUNTIME_BUILTINS)

    def test_exact_matching(self):
        for name in ['Nature/Tree Creator Bark Optimized Tumbling','UI/Default_OverlayNoZTest',
                     'Hidden/RED_SIM/EmissiveTerrainAddPass','Standard-DoubleSided','standard',
                     'Unlit/MyShader','Hidden/TerrainEngine/Custom','Custom/Standard']:
            self.assertIsNone(s.selection_reason(name))

    def test_independent_postprocessing(self):
        name='Hidden/PostProcessing/Bloom'
        self.assertEqual(s.selection_reason(name,include_known=True),'KNOWN_POSTPROCESSING_NAMESPACE')
        self.assertIsNone(s.selection_reason(name,include_postprocessing=True))
        self.assertEqual(s.selection_reason('Standard',names=['Other']),'NOT_SELECTED')

    def test_editor_only_is_not_a_player_dependency(self):
        g=DependencyGraph('Recovered',[],None)
        self.assertEqual(s.selection_reason('Editor/Diffuse'),'KNOWN_BUILTIN_NAME')
        self.assertRaises(DependencyError,g.resolve,'owner','Editor/Diffuse','Fallback',None,engine=True)
        self.assertEqual(g.resolve('owner','Skybox/Panoramic','Fallback',None),'Skybox/Panoramic')
        self.assertRaises(DependencyError,g.resolve,'owner','Skybox/Panoramic/UNKNOWN','UsePass',None)
