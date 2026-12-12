#if UNITY_EDITOR
using System;
using System.Globalization;
using System.Text;
using UnityEditor;
using UnityEngine;

namespace ShaderReforge.Editor {
    // Inspector-only: preserves the actual serialized float values; no keywords.
    public sealed class FACSLongEnumDrawer : MaterialPropertyDrawer {
        private readonly string[] labels;
        private readonly float[] values;
        public FACSLongEnumDrawer(string payload) {
            if (payload == null || !payload.StartsWith("FACS_", StringComparison.Ordinal) || (payload.Length-5)%2!=0)
                throw new ArgumentException("Invalid FACS enum payload");
            var bytes=new byte[(payload.Length-5)/2];
            for(int i=0;i<bytes.Length;i++)bytes[i]=byte.Parse(payload.Substring(5+i*2,2),NumberStyles.HexNumber,CultureInfo.InvariantCulture);
            string[] parts=new UTF8Encoding(false,true).GetString(bytes).Split('\0');
            if(parts.Length<2||parts.Length%2!=0||parts.Length>128)throw new ArgumentException("Invalid FACS enum pairs");
            labels=new string[parts.Length/2];values=new float[labels.Length];
            for(int i=0;i<labels.Length;i++){labels[i]=parts[i*2];values[i]=float.Parse(parts[i*2+1],NumberStyles.Float,CultureInfo.InvariantCulture);}
        }
        public override void OnGUI(Rect position, MaterialProperty prop, string label, MaterialEditor editor) {
            if(prop.type!=MaterialProperty.PropType.Float && prop.type!=MaterialProperty.PropType.Range) {
                EditorGUI.LabelField(position,label,"FACS enum requires a float property");return;
            }
            int selected=Array.IndexOf(values,prop.floatValue);
            bool mixed=EditorGUI.showMixedValue;
            try {
                EditorGUI.showMixedValue=prop.hasMixedValue;
                EditorGUI.BeginChangeCheck();
                int next=EditorGUI.Popup(position,label,selected,labels);
                if(EditorGUI.EndChangeCheck() && next>=0 && next<values.Length){editor.RegisterPropertyChangeUndo(label);prop.floatValue=values[next];}
            } finally {EditorGUI.showMixedValue=mixed;}
        }
    }
}
#endif
