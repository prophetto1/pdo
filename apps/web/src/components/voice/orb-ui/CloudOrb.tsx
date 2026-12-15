import { useEffect, useRef, useState } from 'react'

import { cn } from '@/lib/cn'

import type { PassiveOrbThemeProps } from './types'

const VERTEX_SHADER = `
attribute vec2 a_position;
void main() { gl_Position = vec4(a_position, 0.0, 1.0); }
`

const FRAGMENT_SHADER = `
precision mediump float;
uniform vec2 u_resolution;
uniform float u_time;
uniform float u_activity;

float hash(vec2 p) {
  p = fract(p * vec2(123.34, 456.21));
  p += dot(p, p + 45.32);
  return fract(p.x * p.y);
}

float noise(vec2 p) {
  vec2 i = floor(p);
  vec2 f = fract(p);
  vec2 u = f * f * (3.0 - 2.0 * f);
  return mix(mix(hash(i), hash(i + vec2(1.0, 0.0)), u.x),
    mix(hash(i + vec2(0.0, 1.0)), hash(i + vec2(1.0, 1.0)), u.x), u.y);
}

float fbm(vec2 p) {
  float value = 0.0;
  float amplitude = 0.52;
  for (int octave = 0; octave < 4; octave++) {
    value += amplitude * noise(p);
    p = p * 1.92 + vec2(6.7, 2.9);
    amplitude *= 0.5;
  }
  return value;
}

void main() {
  vec2 uv = gl_FragCoord.xy / u_resolution;
  vec2 centered = uv - 0.5;
  float edge = 1.0 - smoothstep(0.47, 0.5, length(centered));
  if (edge <= 0.0) discard;
  vec2 p = centered * (3.0 - u_activity * 0.4);
  float field = fbm(p + vec2(u_time * 0.16, -u_time * 0.12));
  float ribbon = exp(-pow((uv.y - 0.48 - (field - 0.5) * 0.22) * 5.4, 2.0));
  vec3 low = vec3(0.73, 0.78, 0.97);
  vec3 high = vec3(0.37, 0.41, 0.96);
  vec3 milk = vec3(0.91, 0.93, 1.0);
  vec3 color = mix(low, high, smoothstep(0.22, 0.82, uv.y + field * 0.16));
  color = mix(color, milk, clamp(ribbon * (0.5 + field * 0.42), 0.0, 0.86));
  gl_FragColor = vec4(color, edge);
}
`

function compile(gl: WebGLRenderingContext, kind: number, source: string) {
  const shader = gl.createShader(kind)
  if (!shader) return null
  gl.shaderSource(shader, source)
  gl.compileShader(shader)
  if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) {
    gl.deleteShader(shader)
    return null
  }
  return shader
}

export function CloudOrb({ animationEnabled, className, size, state, volume }: PassiveOrbThemeProps) {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const stateRef = useRef(state)
  const volumeRef = useRef(volume)
  const [fallback, setFallback] = useState(false)
  const diameter = size * 0.58
  const visible = state !== 'idle' && state !== 'error'

  stateRef.current = state
  volumeRef.current = volume

  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return
    const gl = canvas.getContext('webgl', { alpha: true, antialias: true })
    if (!gl) {
      setFallback(true)
      return
    }
    const vertex = compile(gl, gl.VERTEX_SHADER, VERTEX_SHADER)
    const fragment = compile(gl, gl.FRAGMENT_SHADER, FRAGMENT_SHADER)
    const program = gl.createProgram()
    const buffer = gl.createBuffer()
    if (!vertex || !fragment || !program || !buffer) {
      if (vertex) gl.deleteShader(vertex)
      if (fragment) gl.deleteShader(fragment)
      if (program) gl.deleteProgram(program)
      if (buffer) gl.deleteBuffer(buffer)
      setFallback(true)
      return
    }
    gl.attachShader(program, vertex)
    gl.attachShader(program, fragment)
    gl.linkProgram(program)
    if (!gl.getProgramParameter(program, gl.LINK_STATUS)) {
      gl.deleteShader(vertex)
      gl.deleteShader(fragment)
      gl.deleteProgram(program)
      gl.deleteBuffer(buffer)
      setFallback(true)
      return
    }
    const position = gl.getAttribLocation(program, 'a_position')
    const resolution = gl.getUniformLocation(program, 'u_resolution')
    const time = gl.getUniformLocation(program, 'u_time')
    const activity = gl.getUniformLocation(program, 'u_activity')
    if (position < 0 || !resolution || !time || !activity) {
      gl.deleteShader(vertex)
      gl.deleteShader(fragment)
      gl.deleteProgram(program)
      gl.deleteBuffer(buffer)
      setFallback(true)
      return
    }

    const pixels = Math.max(1, Math.round(diameter * Math.min(window.devicePixelRatio || 1, 2)))
    canvas.width = pixels
    canvas.height = pixels
    gl.viewport(0, 0, pixels, pixels)
    gl.useProgram(program)
    gl.bindBuffer(gl.ARRAY_BUFFER, buffer)
    gl.bufferData(
      gl.ARRAY_BUFFER,
      new Float32Array([-1, -1, 1, -1, -1, 1, -1, 1, 1, -1, 1, 1]),
      gl.STATIC_DRAW,
    )
    gl.enableVertexAttribArray(position)
    gl.vertexAttribPointer(position, 2, gl.FLOAT, false, 0, 0)
    gl.uniform2f(resolution, pixels, pixels)

    let frame = 0
    const started = performance.now()
    const draw = (now: number) => {
      const currentState = stateRef.current
      const currentVolume = volumeRef.current
      const phaseActivity = currentState === 'speaking'
        ? 0.66 + currentVolume * 0.34
        : currentState === 'listening'
          ? 0.28 + currentVolume * 0.34
          : 0.16
      gl.uniform1f(time, animationEnabled ? (now - started) / 1000 : 0)
      gl.uniform1f(activity, phaseActivity)
      gl.drawArrays(gl.TRIANGLES, 0, 6)
      if (animationEnabled) frame = requestAnimationFrame(draw)
    }
    draw(performance.now())

    return () => {
      cancelAnimationFrame(frame)
      gl.deleteShader(vertex)
      gl.deleteShader(fragment)
      gl.deleteProgram(program)
      gl.deleteBuffer(buffer)
    }
  }, [animationEnabled, diameter])

  const scale = state === 'listening'
    ? 0.92 - volume * 0.12
    : state === 'speaking'
      ? 0.96 + volume * 0.12
      : visible
        ? 1
        : 0.16

  return (
    <span
      aria-hidden="true"
      className={cn('grid place-items-center', className)}
      data-orb-cloud-fallback={fallback ? 'true' : 'false'}
      data-orb-renderer="cloud"
      style={{ height: size, width: size }}
    >
      <span
        className="relative block overflow-hidden rounded-full transition-[opacity,transform] ease-out"
        style={{
          height: diameter,
          opacity: state === 'error' ? 0.34 : 1,
          transform: `scale(${scale})`,
          transitionDuration: animationEnabled ? '180ms' : '0ms',
          width: diameter,
        }}
      >
        {fallback ? (
          <span className="absolute inset-0 bg-[linear-gradient(180deg,#626afb_2%,#8f9dfb_32%,#dde6fd_56%,#c9d3fb_84%)]" />
        ) : null}
        <canvas
          className={cn('absolute inset-0 h-full w-full', fallback && 'invisible')}
          ref={canvasRef}
        />
      </span>
    </span>
  )
}
