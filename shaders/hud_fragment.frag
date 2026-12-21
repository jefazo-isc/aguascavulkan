#version 450

// Pipeline 2D (HUD y Menú): color directo con alpha real (sin luces, texturas ni niebla)
layout(location=0) in vec4 fragColor;

layout(location=0) out vec4 outColor;

void main() {
    outColor = fragColor;
}
