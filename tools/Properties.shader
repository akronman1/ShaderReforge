Shader "ShaderReforgeProbe/Properties" {
 Properties {
  [HideInInspector] _Hidden ("Hidden", Float) = 1
  [PerRendererData] _Renderer ("Renderer", Float) = 1
  [NoScaleOffset] _Texture ("Texture", 2D) = "white" {}
  [Normal] _Normal ("Normal", 2D) = "bump" {}
  [HDR] _Color ("Color", Color) = (1,1,1,1)
  [Gamma] _Gamma ("Gamma", Float) = 0.25
  [NonModifiableTextureData] _Immutable ("Immutable", 2D) = "white" {}
  [MainTexture] _Other ("Main texture", 2D) = "white" {}
  [MainColor] _MainColor ("Main color", Color) = (0,0,0,1)
  _Int ("Integer", Integer) = 17
 }
 SubShader { Pass {
 HLSLPROGRAM
 #pragma only_renderers d3d11
 #pragma vertex vert
 #pragma fragment frag
 float4 vert(float4 p:POSITION):SV_POSITION{return p;}
 float4 frag():SV_Target{return 1;}
 ENDHLSL
 } }
}
