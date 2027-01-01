import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'Assets/ShaderReforge/Core'))
import asset_browser as browser


def shader(*passes):
    return {'m_ParsedForm':{'m_Name':'Example','m_KeywordNames':['A','B','STEREO_INSTANCING_ON'],
                            'm_SubShaders':[{'m_Passes':passes}]}}


def programs(*keys):
    return {'m_PlayerSubPrograms':[[],[],[],[{'m_KeywordIndices':x} for x in keys]]}


class CatalogTests(unittest.TestCase):
    def test_first_open(self):
        pa={'progVertex':programs([],[],[0],[2]),'progFragment':programs([],[0],[2])}
        row=browser.catalog_row(7,48,100,lambda:shader(pa,pa),lambda:'')
        result=browser.catalog_page([row],0,'','catalog')
        self.assertEqual(result['objects'][0]['variants'],4)

    def test_stage_masks(self):
        pa={'progVertex':programs([],[0]),'progFragment':programs([],[1])}
        self.assertEqual(browser.catalog_variants(shader(pa),48),4)
        pa['progFragment']['m_SerializedKeywordStateMask']=[0,1]
        self.assertEqual(browser.catalog_variants(shader(pa),48),2)

    def test_legacy(self):
        pa={'m_NameIndices':[('STEREO_MULTIVIEW_ON',3),('A',1)],
            'progVertex':{'m_SubPrograms':[{'m_GlobalKeywordIndices':k} for k in ([],[1],[3])]}}
        self.assertEqual(browser.catalog_variants(shader(pa),48),2)

    def test_compute(self):
        obj={'variants':[{'kernels':[{'uniqueVariants':[{},{}]},{'uniqueVariants':[{}]}]}]}
        self.assertEqual(browser.catalog_variants(obj,72),3)

    def test_legacy_compute(self):
        obj={'variants':[{'kernels':[{'code':b'one'},{'code':b'two'}]}]}
        self.assertEqual(browser.catalog_variants(obj,72),2)

    def test_missing_metadata(self):
        row=browser.catalog_row(7,48,100,lambda:{},lambda:'Example')
        self.assertEqual((row['name'],row['variants']),('Example',-1))
