#version 450
layout(location = 0) out vec4 color;
void main() {
    if ((int(gl_FragCoord.x) & 1) == 0) discard;
    color = vec4(0.125, 0.75, 0.5, 1.0);
}
