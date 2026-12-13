Shader "ShaderReforgeProbe/Scopes" {
 SubShader { Pass {
 HLSLPROGRAM
 #pragma target 5.0
 #pragma only_renderers d3d11
 #pragma vertex vert
 #pragma fragment frag
 #pragma multi_compile _ PROBE_SHARED
 #pragma multi_compile_local_vertex _ PROBE_VERTEX
 #pragma multi_compile_local_fragment _ PROBE_FRAGMENT
 #pragma multi_compile_fragment _ PROBE_GLOBAL
 float4 vert(float4 p:POSITION):SV_POSITION {
 #ifdef PROBE_VERTEX
 p.x+=1;
 #endif
 #ifdef PROBE_SHARED
 p.y+=1;
 #endif
 return p;
 }
 float4 frag(float4 p:SV_POSITION):SV_Target {
 #ifdef PROBE_FRAGMENT
 p.x+=1;
 #endif
 #ifdef PROBE_SHARED
 p.y+=1;
 #endif
 #ifdef PROBE_GLOBAL
 p.z+=1;
 #endif
 return p;
 }
 ENDHLSL
 } }
}
