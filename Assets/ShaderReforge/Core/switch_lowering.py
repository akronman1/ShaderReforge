"""Conservative rewrite of the lifter's structured, non-fallthrough switches.
Never rewrite arbitrary HLSL. Selector is read once before a case can change it.
Retain original switch when a transfer or shape cannot be proven safe.
"""
import re

_SWITCH = re.compile(r'^([ \t]*)switch \((.+)\) \{$')
_CASE = re.compile(r'^case (0x[0-9a-f]{8}u):$')


def lower_terminal_switches(source):
    lines=source.splitlines(keepends=True)
    # Work backwards so nested switches are considered first.
    for i in reversed(range(len(lines))):
        match=_SWITCH.fullmatch(lines[i].rstrip('\r\n'))
        if not match: continue
        indent,expr=match.groups(); j=i+1; groups=[]; labels=[]; valid=True
        while j<len(lines):
            s=lines[j].strip()
            if s=='}': break
            m=_CASE.fullmatch(s)
            if m or s=='default:':
                labels.append(m[1] if m else None);j+=1;continue
            if s!='{' or not labels:
                valid=False;break
            j+=1;start=j;depth=1
            while j<len(lines):
                line=lines[j];depth+=line.count('{')-line.count('}')
                if depth==0:break
                if depth<0:break
                j+=1
            if j>=len(lines) or depth!=0 or lines[j].strip()!='}':valid=False;break
            body=lines[start:j]
            # Only unconditional case-terminating break is removed. Nested
            # breaks, continue, and other exits are left for the native switch.
            if not body or body[-1].strip()!='break;' or any(re.search(r'\b(?:break|continue|goto)\b',x) for x in body[:-1]):
                valid=False;break
            if None in labels and len(labels)>1:valid=False;break
            groups.append((labels,body[:-1]));labels=[];j+=1
        if not valid or j>=len(lines) or lines[j].strip()!='}' or labels or not groups:continue
        cases=[(a,b) for a,b in groups if a!=[None]];defaults=[b for a,b in groups if a==[None]]
        if len(defaults)>1:continue
        name=f'facs_switchSelector{i}'
        result=[f'{indent}{{\n',f'{indent}    uint {name} = {expr};\n']
        for k,(a,b) in enumerate(cases):
            pred=' || '.join(f'{name} == {v}' for v in a)
            result.append(f'{indent}    '+('if' if k==0 else 'else if')+f' ({pred}) {{\n');result+=b;result.append(f'{indent}    }}\n')
        if defaults:
            result.append(f'{indent}    '+('else {' if cases else '{')+'\n');result+=defaults[0];result.append(f'{indent}    }}\n')
        result.append(f'{indent}}}\n');lines[i:j+1]=result
    return ''.join(lines)
