"""Compare both readers on the same already-opened serialized files."""
import sys
import time
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'Assets/ShaderReforge/Core'))
import asset_browser as browser
import unity_reader as reader
from gpu_programs import program_blobs


def check(path):
    native=reader._NATIVE
    if not native:
        raise RuntimeError('Set SHADERREFORGE_NATIVE to the absolute path of the compiled DLL')
    totals=[0.0]*6
    objects=blocks=skipped=0
    original=reader.decompress_lz4_block

    def compare(fn, args, slot):
        results=[]
        try:
            for i,backend in enumerate((None,native)):
                reader._NATIVE=backend
                start=time.perf_counter()
                results.append(fn(*args))
                totals[slot+i]+=time.perf_counter()-start
        finally:
            reader._NATIVE=native
        if results[0]!=results[1]:
            raise AssertionError(f'{path}: {fn.__name__} mismatch')
        return results[1]

    def checked_block(data,size):
        nonlocal blocks
        blocks+=1
        return compare(original,(data,size),4)

    def name(index,key):
        return index.name(key,extended=True)

    with reader.input_files(path) as (_,files):
        for _,flags,data in files:
            if not flags&4:continue
            index=reader.SerializedFile(data)
            for key,(_,_,cl,_) in index.objects.items():
                if cl!=48:continue
                objects+=1
                compare(name,(index,key),0)
                compare(browser.shader_metadata,(index,key),2)
                try:
                    obj=index.read(key)
                except ValueError as exc:
                    if 'budget exceeded' not in str(exc):raise
                    skipped+=1
                    continue
                try:
                    reader.decompress_lz4_block=checked_block
                    for _ in program_blobs(obj,index.unity):
                        pass
                finally:
                    reader.decompress_lz4_block=original
    print(path.name,objects,'shaders,',blocks,'LZ4 blocks,',skipped,'full reads skipped')
    for i,label in enumerate(('names','metadata','LZ4')):
        a,b=totals[2*i:2*i+2]
        print(f'{label}: Python {a:.4f}s, native {b:.4f}s',flush=True)


if __name__=='__main__':
    if len(sys.argv)<2:raise SystemExit('Pass one or more Unity files')
    for arg in sys.argv[1:]:check(Path(arg))
