#version 450
// One big surface with depth, like a wall in a game (flat 2D pictures are left alone by the driver).
layout(location = 0) out vec2 at;
void main()
{
    vec2 p = vec2(gl_VertexIndex & 1, gl_VertexIndex >> 1) * 4.0 - 1.0;
    at = p;
    gl_Position = vec4(p * 2.0, 1.0, 2.0);
}
