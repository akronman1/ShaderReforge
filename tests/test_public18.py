"""Regression cases for incomplete, nested stage keyword domains."""
import unittest
from test_public8_dev2 import row
from variant_export import plan, expanded_domain, VariantError, partial_stage_domain
from project_export import emit_variant_blocks


def variants(reverse=False):
    stages=['progVertex','progFragment']
    if reverse:stages.reverse()
    # Full stage observes AB, but the other stage has no AB record.
    return ([dict(row(stages[0],k), modern_stage_mask=list('ABV'))
             for k in ('','A','B','V','AB','ABV')] +
            [dict(row(stages[1],k), modern_stage_mask=list('AB'))
             for k in ('','A','B')])


def project(v, sparse=True):
    notes=[]
    d,f,g=plan({},v,sparse,True,qualified_shortcuts=True,
               experimental_local_flags=True,projection_records=notes)
    return d,expanded_domain(f,g),notes


class PartialProjection(unittest.TestCase):
    def test_both_directions(self):
        for reverse in (False,True):
            v=variants(reverse)
            d,expanded,notes=project(v)
            self.assertEqual(set(d),set(map(frozenset,('','A','B','V'))))
            self.assertTrue(set(map(frozenset,('AB','ABV'))) <= expanded-set(d))
            for keys,pair in d.items():
                self.assertEqual([s['stage'] for s in pair],['progVertex','progFragment'])
                for s in pair:
                    self.assertEqual(keys&set(s['modern_stage_mask']),set(s['keywords_from_pass']))
            self.assertEqual(notes[0]['missingStage'],'progVertex' if reverse else 'progFragment')
            self.assertEqual(notes[0]['unmatchedKeywords'],[list('AB'),list('ABV')])
            self.assertEqual(project(list(reversed(v)))[2],notes)
            code=emit_variant_blocks([(k,['body']) for k in d],set('ABV'),{},None)
            self.assertIn('#error FACS unexpected keyword combination',code)

    def test_strict_stays_strict(self):
        with self.assertRaises(VariantError):project(variants(),False)

    def test_unqualified_conflicts_and_missing_masks(self):
        for patch in [dict(modern_qualification='unknown'),dict(binding_status='UNRESOLVED'),
                      dict(modern_stage_mask=list('AB')),dict(modern_keyword_flags={'A':2})]:
            v=variants()
            v[1].update(patch)
            with self.assertRaises(VariantError):project(v)
        v=variants()
        v.append(dict(v[1],bindings={'conflict':True}))
        with self.assertRaises(VariantError):project(v)

    def test_lost_keyword(self):
        v=variants()
        del v[3]
        with self.assertRaisesRegex(VariantError,'loses active'):partial_stage_domain(v)

    def test_unpaired_default(self):
        v=variants()
        del v[6]
        with self.assertRaises(VariantError):project(v)

    def test_no_intersection(self):
        v=variants()
        v=v[:6]+[dict(row('progFragment','C'),modern_stage_mask=list('ABC'))]
        with self.assertRaises(VariantError):partial_stage_domain(v)


class ForwardAddGroups(unittest.TestCase):
    def setUp(self):
        self.pass_info={'m_State':{'m_Tags':{'tags':{'LIGHTMODE':'FORWARDADD'}}}}
        self.lights='DIRECTIONAL DIRECTIONAL_COOKIE POINT POINT_COOKIE SPOT'.split()
        self.shadows='SHADOWS_SCREEN SHADOWS_SCREEN SHADOWS_CUBE SHADOWS_CUBE SHADOWS_DEPTH'.split()
        self.domain={frozenset([k]) for k in self.lights}
        self.domain.update(frozenset(p) for p in zip(self.lights,self.shadows))

    def test_mandatory_light_and_optional_shadow(self):
        from variant_export import sparse_groups,separate_forward_lights
        f,g,_=sparse_groups(self.domain,{},research_default=True)
        f,new=separate_forward_lights(self.pass_info,self.domain,{},f,g)
        expanded=expanded_domain(f,new)
        self.assertTrue(self.domain<=expanded)
        self.assertTrue(all(len(k&set(self.lights))==1 for k in expanded))
        self.assertNotIn(frozenset(),expanded)
        self.assertEqual(len(expanded),20)
        self.assertEqual(new[0][1][0],frozenset(['DIRECTIONAL']))

    def test_no_guessing_outside_verified_layout(self):
        from variant_export import sparse_groups,separate_forward_lights
        f,g,_=sparse_groups(self.domain,{},research_default=True)
        for pa,d,scopes in [({},self.domain,{}),(self.pass_info,self.domain|{frozenset()},{}),
                            (self.pass_info,self.domain,{'SPOT':'local'})]:
            self.assertEqual(separate_forward_lights(pa,d,scopes,f,g),(f,g))

