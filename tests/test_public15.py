"""Mixed keyword scopes must preserve observed branches and reject unknown ones."""
import unittest
from test_public8_dev2 import row
from variant_export import plan, directives, expanded_domain, VariantError
from project_export import emit_variant_blocks


def mixed(default=True):
    return [row(stage, keys, {k: int(k == "LOCAL") for k in keys})
            for stage in ("progVertex", "progFragment")
            for keys in ([()] if default else []) + [("LOCAL",), ("GLOBAL",)]]


class MixedScopes(unittest.TestCase):
    def test_partial_keeps_both_scopes_and_guards_unseen_pair(self):
        domain, fixed, groups = plan({}, mixed(), True, True, experimental_local_flags=True, projection_records=[])
        self.assertEqual(set(directives(fixed, groups)),
                         {"#pragma multi_compile _ GLOBAL", "#pragma multi_compile_local _ LOCAL"})
        self.assertEqual(set(domain), {frozenset(), frozenset(["LOCAL"]), frozenset(["GLOBAL"])})
        self.assertEqual(expanded_domain(fixed, groups)-set(domain), {frozenset(["LOCAL", "GLOBAL"])})
        code = emit_variant_blocks([(k, ["body"]) for k in domain], {"LOCAL","GLOBAL"}, {}, None)
        self.assertIn("#error FACS unexpected keyword combination", code)

    def test_no_default_or_unverified_or_strict(self):
        unknown = mixed()
        unknown[0]["modern_qualification"] = "unknown"
        for variants, sparse in [(mixed(False), True), (unknown, True), (mixed(), False)]:
            with self.assertRaises(VariantError):
                plan({}, variants, sparse, True, experimental_local_flags=True, projection_records=[])

    def test_conflicting_scope_still_fails(self):
        variants = mixed()
        variants[-1]["modern_keyword_flags"]["GLOBAL"] = 1
        with self.assertRaisesRegex(VariantError, "conflicting modern keyword scope"):
            plan({}, variants, True, True, experimental_local_flags=True, projection_records=[])

