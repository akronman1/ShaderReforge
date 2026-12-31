"""Regression cases for modern stage pairing and instanced tessellation."""
import unittest
from unittest.mock import patch
from test_public8_dev2 import row
from test_public18 import project
from variant_export import VariantError, partial_shared_domain
from project_export import check_tessellation_instancing, Blocked, INSTANCING_FIELDS


def rows():
    return [dict(row(stage,common+toggle),modern_stage_mask=list('AB'+axis))
            for stage,axis in [('progVertex','V'),('progFragment','F')]
            for common in ('','A','B','AB') if axis=='F' or common!='AB'
            for toggle in ('',axis)]


class SharedProjection(unittest.TestCase):
    def test_exact_intersection(self):
        domain,expanded,notes=project(rows())
        self.assertEqual(len(domain),12)
        self.assertEqual(expanded-set(domain),set(map(frozenset,['AB','ABF','ABV','ABVF'])))
        self.assertEqual(notes[0]['missingStage'],'progVertex')
        for k,(vs,ps) in domain.items():
            self.assertEqual(set(vs['keywords_from_pass']),k-{'F'})
            self.assertEqual(set(ps['keywords_from_pass']),k-{'V'})
        with self.assertRaises(VariantError):project(rows(),False)

    def test_incomplete_axes_and_two_sided_gaps(self):
        for v in [rows()[1:],rows()[:8]+rows()[10:]]:
            with self.assertRaises(VariantError):partial_shared_domain(v)


class Tessellation(unittest.TestCase):
    def test_instance_interface_and_layout(self):
        stages=[row(s,['INSTANCING_ON']) for s in ('progVertex','progFragment','progHull','progDomain')]
        fields=[dict(resolved_name=n,m_Index=i*64,m_Type=0,m_RowCount=4,m_ArraySize=0)
                for i,n in enumerate(INSTANCING_FIELDS)]
        st=dict(resolved_name='unity_Builtins0Array',m_Index=0,m_StructSize=128,m_ArraySize=2,m_MatrixMembers=fields)
        cb=dict(resolved_name='UnityInstancing_PerDraw0',m_Size=256,m_StructParams=[st])
        for stage in stages[2:]:
            stage['bindings']=dict(m_ConstantBuffers=[cb],m_ConstantBufferBindings=[cb])
        sig=dict(semantic='SV_InstanceID',index=0,system_value=0,component_type=1,register=5,mask=1)
        irs=[[dict(sig,system_value=8)],[dict(sig)],[],[sig]]
        with patch('tess_research.sig',lambda ir,out=False:ir):
            check_tessellation_instancing(stages,irs)
            sig['register']=6
            with self.assertRaises(Blocked):check_tessellation_instancing(stages,irs)
            sig['register']=5
            cb['m_Size']=128
            with self.assertRaises(Blocked):check_tessellation_instancing(stages,irs)


class LightingFallback(unittest.TestCase):
    def test_qualified_shortcut_when_generic_layout_overflows(self):
        import variant_export as ve
        pa={'m_State':{'m_Tags':{'tags':{'LightMode':'ForwardAdd'}}}}
        lights=next(profile for mode,_,_,_,profile in ve.LIGHTING_PROFILES if mode=='FORWARDADD')
        keys=[state|extra for state in lights for extra in (set(),{'A','B'})]
        variants=[row(stage,sorted(k)) for stage in ('progVertex','progFragment') for k in keys]
        sparse=ve.sparse_groups
        def bounded(domain,scopes,**kwargs):
            if len(domain)>2:raise VariantError('sparse keyword expansion exceeds limit')
            return sparse(domain,scopes,**kwargs)
        with patch.object(ve,'sparse_groups',bounded):
            domain,fixed,groups=ve.plan(pa,variants,True,True,qualified_shortcuts=True,projection_records=[])
            self.assertTrue(any(scope.startswith('native:') for scope,_ in groups))
            self.assertEqual(set(domain),set(keys))
            self.assertLessEqual(set(domain),ve.expanded_domain(fixed,groups))
            with self.assertRaises(VariantError):
                ve.plan(pa,variants,True,True,projection_records=[])
