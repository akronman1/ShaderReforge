Shader "Test/API" { SubShader { Pass {
HLSLPROGRAM
#pragma vertex vert
#pragma fragment frag
float4 vert(float4 p : POSITION) : SV_POSITION {return p;}
float4 frag() : SV_Target {return float4(1,0,0,1);}
ENDHLSL
} } }
