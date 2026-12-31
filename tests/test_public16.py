import sys
import unittest
import tempfile
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'Assets/ShaderReforge/Core'))
from gpu_extract import compute_source, extract_compute
from modern_bindings import qualified_slots
from asset_browser import object_page


def fill():
    rows = ['0100086a','0400009e 0011e000 0 4','0200005f 00020012',
            '02000068 1','0400009b 8 1 1','06000029 00100012 0 0002000a 00004001 1',
            '0700001e 00100012 0 0010000a 0 00004001 7',
            '080000a8 0011e012 0 0002000a 00004001 0 0010000a 0','0100003e']
    return dict(profile='cs_5_0',instructions=[dict(opcode=int(s.split()[0],16)&2047,tokens=s.split()) for s in rows])


class Compute(unittest.TestCase):
    def setUp(self):
        self.v=dict(threadGroupSize=[8,1,1],outBuffers=[dict(name='Result',bindPoint=0)])

    def test_fill(self):
        text=compute_source(fill(),'Fill',self.v)
        self.assertIn('[numthreads(8, 1, 1)]',text)
        self.assertIn('Result[srThread.x] = srTemp0;',text)

    def test_reject_unsupported(self):
        for v in [dict(self.v,threadGroupSize=[4,2,1]),dict(self.v,cbs=[1]),
                  dict(self.v,outBuffers=[dict(name='Result',bindPoint=3)])]:
            with self.assertRaises(ValueError):compute_source(fill(),'Fill',v)
        for i,k,value in [(1,3,'8'),(5,3,'2001a'),(7,5,'1'),(7,1,'11e032')]:
            ir=fill()
            ir['instructions'][i]['tokens'][k]=value
            with self.assertRaises(ValueError):compute_source(ir,'Fill',self.v)

    def test_kernel_names(self):
        for name in ['Bad Name', 'a\n#pragma kernel X', 'Result','srThread']:
            with self.assertRaises(ValueError):compute_source(fill(),name,self.v)

    def test_other_formats_and_dedup(self):
        src=b'#version 430\nvoid main(){}'
        k=dict(name='Example',uniqueVariants=[dict(code=b''),dict(code=src),dict(code=src)])
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            rows=extract_compute(dict(variants=[dict(targetRenderer=17,kernels=[k])]),root,root,True)
            self.assertEqual(rows[0]['status'],'ERROR')
            self.assertEqual(rows[1]['format'],'GLSL')
            self.assertEqual(rows[1]['file'],rows[2]['file'])
            self.assertEqual((root/rows[1]['file']).read_bytes(),src)
            self.assertFalse(any('candidate' in r for r in rows))

    def test_slot_layout(self):
        self.assertTrue(qualified_slots([4,15,18],'2022.3.22f1'))
        self.assertFalse(qualified_slots([4,15,18],'2022.3.23f1'))
        self.assertFalse(qualified_slots([4,15,18,4],'2022.3.22f1'))

    def test_browser_compute(self):
        from asset_browser import compute_details
        row=dict(classId=72,kind='ComputeShader',name='Probe',id='5')
        self.assertEqual(object_page([row,dict(row,classId=21)],0,'shader:probe')['objects'],[row])
        variant=dict(self.v,code=b'#version 430\nvoid main(){}')
        obj=dict(variants=[dict(targetRenderer=17,kernels=[dict(name='Fill',uniqueVariants=[variant])])])
        info=compute_details(obj)
        self.assertIn('8x1x1',info['references'][0])
        self.assertEqual(info['programs'],[dict(slot=17,format='GLSL',count=1)])

    def test_matrix_read(self):
        from project_export import stage_source
        src='asfloat(asuint(transpose(unity_ObjectToWorld)[2]).xyzw)'
        self.assertEqual(stage_source(src,dict(bindings={}),"Vert",{},{}),'transpose(unity_ObjectToWorld)[2]')
        for other in (src.replace('xyzw','wzyx'),src.replace('asfloat','asint')):
            self.assertEqual(stage_source(other,dict(bindings={}),"Vert",{},{}),other)
