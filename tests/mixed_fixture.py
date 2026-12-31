"""Generate a mixed-scope Editor fixture in a new directory of a disposable project."""
import hashlib
import json
import sys
from pathlib import Path
from test_public15 import mixed
from variant_export import plan, directives
from project_export import emit_variant_blocks


def generate(project):
    root = Path(project)/'Assets/RecoveredShaders/MixedScopeTest'
    folder = root/'Mixed'
    folder.mkdir(parents=True, exist_ok=False)
    name = 'Recovered/Fixture/Mixed'
    domain, fixed, groups = plan({}, mixed(), True, True, experimental_local_flags=True, projection_records=[])
    rows, blocks = [], []
    for i, keywords in enumerate(domain):
        marker = 'facs_validation_branch_%020x' % i
        blocks.append((keywords, ['static const uint '+marker+' = 0u;', 'float4 frag():SV_Target { return float4(%d,0,0,1); }' % i]))
        rows.append(dict(keywords=sorted(keywords), marker=marker, vertexSha256='1'*64, fragmentSha256='2'*64))
    source = '\n'.join(['Shader "'+name+'" { SubShader { Pass {', 'HLSLPROGRAM',
                        '#pragma vertex vert', '#pragma fragment frag',
                        *directives(fixed, groups), 'float4 vert(float4 p:POSITION):SV_POSITION{return p;}',
                        *emit_variant_blocks(blocks, set().union(*domain), {}, None), 'ENDHLSL', '} } }', '']).encode()
    (folder/'Recovered.shader').write_bytes(source)
    validation = dict(version=1, shader=name, sourceSha256=hashlib.sha256(source).hexdigest(),
                      passes=[dict(subshader=0, passIndex=0, passCount=1, variants=rows)])
    (folder/'ValidationPlan.json').write_text(json.dumps(validation))
    report = dict(input_sha256='3'*64, selected=1, shaders=[dict(original='Mixed', folder='Mixed',
                  shader=name, status='OBSERVED_ONLY_CANDIDATE')])
    (root/'ExportReport.json').write_text(json.dumps(report))


if __name__ == '__main__':
    generate(sys.argv[1])
