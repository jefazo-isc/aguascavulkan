#version 450

// Enum semántico MatId (espejo de include/material_ids.h y tools/material_ids.py)
const uint MAT_CAR = 10u;

// Binding 0: atributos per-vertex (32 B exactos)
layout(location=0) in vec3 inPosition;
layout(location=1) in vec3 inNormal;     // R8G8B8A8_SNORM (.xyz)
layout(location=2) in vec2 inTexCoord;   // R16G16_UNORM
layout(location=3) in vec4 inColor;      // R8G8B8A8_UNORM (RGBA real)
layout(location=4) in float inEmission;  // R32_SFLOAT
layout(location=5) in uint inMatId;      // R8_UINT

// Binding 1: datos per-instance (mat4 model 64B + tint 16B + brake 4B + pad 12B = 96B)
layout(location=6) in mat4 inInstanceModel;   // ocupa locations 6,7,8,9
layout(location=10) in vec4 inInstanceTint;
layout(location=11) in float inInstanceBrake;

layout(push_constant) uniform PushConstants {
    mat4 mvp;
    mat4 model;
} pc;

layout(location=0) out vec2 fragTexCoord;
layout(location=1) out vec4 fragColor;
layout(location=2) out float fragEmission;
layout(location=3) out vec3 fragNormal;
layout(location=4) out vec3 fragWorldPos;
layout(location=5) flat out uint fragMatId;

void main(){
    // tint.a == 0.0 marca geometría estática (dummy buffer en binding 1)
    mat4 worldMat;
    vec4 finalColor;
    float finalEmission = inEmission;
    uint finalMatId;

    if (inInstanceTint.a < 0.5) {
        // Geometría estática: posiciones ya en espacio mundo
        worldMat = mat4(1.0);
        finalColor = inColor;
        finalMatId = inMatId;
    } else {
        // Coche instanciado: aplicar transform del coche y asignar MAT_CAR explícito
        worldMat = inInstanceModel;
        finalMatId = MAT_CAR;

        // Modulación selectiva de color:
        // Mantener ruedas negras, parachoques oscuros, faros y cristales intactos; teñir solo la chapa
        vec3 carCol;
        if (inEmission > 0.4) {
            carCol = inColor.rgb; // Faros y calaveras intactos
        } else if (inColor.r < 0.28 && inColor.g < 0.28 && inColor.b < 0.28) {
            carCol = inColor.rgb; // Ruedas y molduras de goma negra intactas
        } else if (inColor.b > 0.55 && inColor.r < 0.45 && inColor.g > 0.45) {
            carCol = inColor.rgb; // Parabrisas y ventanas celestes intactos
        } else {
            // Chapa / Carrocería principal: modular con el tinte de instancia
            carCol = inColor.rgb * inInstanceTint.rgb * 1.30;
        }

        finalColor = vec4(carCol, inColor.a);

        // Luz de frenos: si brake>0.5 y pixel es taillight (rojo, emission>0.4) aumentar emisión
        if (inInstanceBrake > 0.5 && inEmission > 0.4 && inColor.r > 0.6 && inColor.g < 0.25) {
            finalEmission = 3.0;
        }
    }

    vec4 worldPos = worldMat * vec4(inPosition, 1.0);
    gl_Position = pc.mvp * worldPos;
    fragWorldPos = worldPos.xyz;
    vec3 rawNormal = mat3(worldMat) * inNormal;
    float nLen = length(rawNormal);
    fragNormal = (nLen > 1e-5) ? (rawNormal / nLen) : vec3(0.0, 1.0, 0.0);
    fragTexCoord = inTexCoord;
    fragColor = finalColor;
    fragEmission = finalEmission;
    fragMatId = finalMatId;
}
