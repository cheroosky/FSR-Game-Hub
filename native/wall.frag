#version 450
// Costly on purpose, so that the time tells how many pixels were really worked out.
layout(location = 0) in vec2 at;
layout(location = 0) out vec4 color;
void main()
{
    vec4 v = vec4(at, at.yx * 1.3);
    for (int i = 0; i < 300; i++)
        v = sin(v.yzwx * 1.7 + v * 0.3 + 0.1);
    color = v * 0.5 + 0.5;
}
