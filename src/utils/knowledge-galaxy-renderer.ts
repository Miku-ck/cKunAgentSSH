/**
 * 星河视图的 WebGL2 渲染器 —— GPU 已于 2026-12-16 解禁（electron/main.ts 渲染开关已移除），
 * 这是本项目唯一一块 WebGL 渲染面；四档既有视图仍为手写 SVG（守卫钉死）。
 *
 * 管线（全部加法光混合，模拟真实星光叠加）：
 *   1. 银河底纹：启动时离屏烘焙一次，每帧只做纹理采样 + 视差；
 *   2. 星座星云：实例化四边形画进 1/3 分辨率离屏缓冲，再上采样合成（填充率 1/9）；
 *   3. 远景星尘 / 知识恒星 / 主星叠绘：实例化四边形 + 预烘焙精灵图集（一次纹理采样）；
 *   4. 星座连线：实例化发光 Ribbon（一条连线一个实例，贝塞尔与法向在顶点着色器里算）；
 *   5. 沿轨流光：拖尾 Ribbon + 流光头，位置完全由时间推出。
 *
 * 与旧实现最大的差别：**每帧不再上传任何顶点**。相机 / 视差 / 漂移 / 闪烁全在顶点着色器里，
 * JS 每帧只下发 uniform；状态缓冲（明暗 / 尺寸 / 星芒 / 连线透明度）只在交互态变化时重传。
 * 几何与状态缓冲的装配在 knowledge-galaxy-buffers.ts，GLSL 源在 knowledge-galaxy-shaders.ts。
 *
 * WebGL2 不可用时 create 返回 null，组件走空状态降级（不做 Canvas2D 双实现）。
 */
import {
  LINK_STATE_FLOATS,
  LINK_STATIC_FLOATS,
  NEBULA_FLOATS,
  STAR_STATE_FLOATS,
  STAR_STATIC_FLOATS,
  type GalaxyLookBuffers,
  type GalaxySceneBuffers,
} from './knowledge-galaxy-buffers'
import { GALAXY_MAG_SCALE, STAR_SPECTRUM } from './knowledge-galaxy-core'
import type { GalaxyRgb } from './knowledge-galaxy-theme'
import {
  BG_FS,
  FULLSCREEN_VS,
  MILKY_BAKE_FS,
  NEBULA_COMPOSITE_FS,
  NEBULA_FS,
  NEBULA_VS,
  RIBBON_FS,
  RIBBON_VS,
  SPARK_HEAD_VS,
  SPARK_TAIL_VS,
  SPRITE_BAKE_FS,
  SPRITE_FS,
  STAR_VS,
} from './knowledge-galaxy-shaders'

/** 银河底纹烘焙尺寸 */
const BAKE_W = 1024
const BAKE_H = 640
/** 精灵图集边长（设备像素；精灵直径上限 220，256 足够且留出 mipmap 余量） */
const SPRITE_TEX = 256
/** 星云离屏缓冲相对绘制缓冲的缩小倍数 */
const NEBULA_DOWNSCALE = 3
/** 星丝分段数：微弧，3 段与 6 段的屏幕差 < 1px */
const RIBBON_SEGS = 3

interface GalaxyFrameUniforms {
  time: number
  camX: number
  camY: number
  zoom: number
  yaw: number
  pitch: number
  mouseNx: number
  mouseNy: number
  /** 背景星尘整体压暗倍率（有活动星时退成远景） */
  bgDim: number
  /** 页头显示设置：星体大小 / 连线粗细倍率 */
  sizeFactor: number
  weightFactor: number
}

interface GalaxyPaletteUniforms {
  palette: readonly GalaxyRgb[]
  core: readonly GalaxyRgb[]
}

type UniformMap = Record<string, WebGLUniformLocation | null>

const CAMERA_UNIFORMS = ['u_res', 'u_buffer', 'u_dpr', 'u_zoom', 'u_cam', 'u_rot', 'u_time', 'u_parallax']

export class GalaxyRenderer {
  private constructor(private gl: WebGL2RenderingContext, private canvas: HTMLCanvasElement) {}

  /** 创建渲染器；WebGL2 上下文拿不到时返回 null（组件走空状态降级） */
  static create(canvas: HTMLCanvasElement): GalaxyRenderer | null {
    let gl: WebGL2RenderingContext | null = null
    try {
      gl = canvas.getContext('webgl2', {
        alpha: true,
        // 点精灵与星丝的柔边都是着色器做的，MSAA 只白烧填充率与显存
        antialias: false,
        premultipliedAlpha: false,
        powerPreference: 'high-performance',
      })
    } catch {
      gl = null
    }
    if (!gl) return null
    try {
      const r = new GalaxyRenderer(gl, canvas)
      r.init()
      return r
    } catch {
      // 上下文拿到了但管线初始化失败（驱动过旧 / 编译失败）：等同不可用，交回空状态
      return null
    }
  }

  private progBg!: WebGLProgram
  private progComposite!: WebGLProgram
  private progStar!: WebGLProgram
  private progNebula!: WebGLProgram
  private progRibbon!: WebGLProgram
  private progSparkTail!: WebGLProgram
  private progSparkHead!: WebGLProgram
  private milkyTex!: WebGLTexture
  private spriteTex!: WebGLTexture
  private nebulaTex: WebGLTexture | null = null
  private nebulaFbo: WebGLFramebuffer | null = null
  private nebulaW = 0
  private nebulaH = 0
  private vaoQuad!: WebGLVertexArrayObject
  private vaoStarBg!: WebGLVertexArrayObject
  private vaoStarNode!: WebGLVertexArrayObject
  private vaoStarOverlay!: WebGLVertexArrayObject
  private vaoNebula!: WebGLVertexArrayObject
  private vaoRibbon!: WebGLVertexArrayObject
  private vaoSparkTail!: WebGLVertexArrayObject
  private vaoSparkHead!: WebGLVertexArrayObject
  private bufBgStatic!: WebGLBuffer
  private bufBgState!: WebGLBuffer
  private bufNodeStatic!: WebGLBuffer
  private bufNodeState!: WebGLBuffer
  private bufOverlayStatic!: WebGLBuffer
  private bufOverlayState!: WebGLBuffer
  private bufLinkStatic!: WebGLBuffer
  private bufLinkState!: WebGLBuffer
  private bufNebula!: WebGLBuffer
  private bufQuad!: WebGLBuffer
  private bufRibbonTpl!: WebGLBuffer
  private bufTailTpl!: WebGLBuffer
  private readonly uniforms = new Map<WebGLProgram, UniformMap>()
  private bgCount = 0
  private nodeCount = 0
  private overlayCount = 0
  private linkCount = 0
  private nebulaCount = 0
  width = 1
  height = 1
  dpr = 1
  /** 绘制缓冲尺寸（设备像素）：HUD 画布按它对齐，省得组件再算一遍 */
  bufferWidth = 1
  bufferHeight = 1

  private compile(type: number, src: string): WebGLShader {
    const gl = this.gl
    const sh = gl.createShader(type)
    if (!sh) throw new Error('shader create failed')
    gl.shaderSource(sh, src)
    gl.compileShader(sh)
    if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) {
      const log = gl.getShaderInfoLog(sh)
      gl.deleteShader(sh)
      throw new Error(`shader compile failed: ${log ?? ''}`)
    }
    return sh
  }

  private link(vs: string, fs: string, uniformNames: string[]): WebGLProgram {
    const gl = this.gl
    const p = gl.createProgram()
    if (!p) throw new Error('program create failed')
    const v = this.compile(gl.VERTEX_SHADER, vs)
    const f = this.compile(gl.FRAGMENT_SHADER, fs)
    gl.attachShader(p, v)
    gl.attachShader(p, f)
    gl.linkProgram(p)
    gl.deleteShader(v)
    gl.deleteShader(f)
    if (!gl.getProgramParameter(p, gl.LINK_STATUS)) {
      const log = gl.getProgramInfoLog(p)
      gl.deleteProgram(p)
      throw new Error(`program link failed: ${log ?? ''}`)
    }
    // 位置全部在 init 时钉死：每帧不再调 getAttribLocation / getUniformLocation
    const map: UniformMap = {}
    for (const name of uniformNames) map[name] = gl.getUniformLocation(p, name)
    this.uniforms.set(p, map)
    return p
  }

  private loc(prog: WebGLProgram, name: string): WebGLUniformLocation | null {
    return this.uniforms.get(prog)?.[name] ?? null
  }

  /** 离屏烘焙一张纹理（银河底纹 / 精灵图集），烘完删掉临时 program 与 FBO */
  private bakeTexture(fs: string, w: number, h: number, mipmap: boolean): WebGLTexture {
    const gl = this.gl
    const prog = this.link(FULLSCREEN_VS, fs, [])
    const tex = gl.createTexture()
    if (!tex) throw new Error('texture create failed')
    gl.bindTexture(gl.TEXTURE_2D, tex)
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, w, h, 0, gl.RGBA, gl.UNSIGNED_BYTE, null)
    const fbo = gl.createFramebuffer()
    if (!fbo) throw new Error('fbo create failed')
    gl.bindFramebuffer(gl.FRAMEBUFFER, fbo)
    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, tex, 0)
    gl.viewport(0, 0, w, h)
    gl.disable(gl.BLEND)
    gl.useProgram(prog)
    gl.bindVertexArray(this.vaoQuad)
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4)
    gl.bindFramebuffer(gl.FRAMEBUFFER, null)
    gl.deleteFramebuffer(fbo)
    gl.deleteProgram(prog)
    this.uniforms.delete(prog)
    gl.bindTexture(gl.TEXTURE_2D, tex)
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE)
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE)
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR)
    // 精灵会缩到几个像素，mipmap 少不得：否则背景星尘一闪一闪
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, mipmap ? gl.LINEAR_MIPMAP_LINEAR : gl.LINEAR)
    if (mipmap) gl.generateMipmap(gl.TEXTURE_2D)
    return tex
  }

  private staticBuffer(data: Float32Array): WebGLBuffer {
    const gl = this.gl
    const buf = gl.createBuffer()
    if (!buf) throw new Error('buffer create failed')
    gl.bindBuffer(gl.ARRAY_BUFFER, buf)
    gl.bufferData(gl.ARRAY_BUFFER, data, gl.STATIC_DRAW)
    return buf
  }

  /** 建一个 VAO：loc 0 绑模板缓冲，实例属性按 divisor=1 逐条钉好 */
  private makeVao(
    template: WebGLBuffer,
    instances: { buf: WebGLBuffer; stride: number; attrs: [number, number, number][] }[],
  ): WebGLVertexArrayObject {
    const gl = this.gl
    const vao = gl.createVertexArray()
    if (!vao) throw new Error('vao create failed')
    gl.bindVertexArray(vao)
    gl.bindBuffer(gl.ARRAY_BUFFER, template)
    gl.enableVertexAttribArray(0)
    gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0)
    for (const inst of instances) {
      gl.bindBuffer(gl.ARRAY_BUFFER, inst.buf)
      for (const [loc, size, offsetFloats] of inst.attrs) {
        gl.enableVertexAttribArray(loc)
        gl.vertexAttribPointer(loc, size, gl.FLOAT, false, inst.stride * 4, offsetFloats * 4)
        gl.vertexAttribDivisor(loc, 1)
      }
    }
    gl.bindVertexArray(null)
    return vao
  }

  private init(): void {
    const gl = this.gl
    this.bufQuad = this.staticBuffer(new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]))
    const quad = this.bufQuad
    this.vaoQuad = gl.createVertexArray() as WebGLVertexArrayObject
    gl.bindVertexArray(this.vaoQuad)
    gl.bindBuffer(gl.ARRAY_BUFFER, quad)
    gl.enableVertexAttribArray(0)
    gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0)
    gl.bindVertexArray(null)

    this.milkyTex = this.bakeTexture(MILKY_BAKE_FS, BAKE_W, BAKE_H, false)
    this.spriteTex = this.bakeTexture(SPRITE_BAKE_FS, SPRITE_TEX, SPRITE_TEX, true)

    this.progBg = this.link(FULLSCREEN_VS, BG_FS, ['u_tex', 'u_cam', 'u_zoom', 'u_mouse'])
    this.progComposite = this.link(FULLSCREEN_VS, NEBULA_COMPOSITE_FS, ['u_tex'])
    this.progStar = this.link(STAR_VS, SPRITE_FS, [
      ...CAMERA_UNIFORMS, 'u_bgMode', 'u_bgDim', 'u_sizeFactor', 'u_palette', 'u_core', 'u_spectrum', 'u_magScale', 'u_sprite',
    ])
    this.progNebula = this.link(NEBULA_VS, NEBULA_FS, [...CAMERA_UNIFORMS, 'u_palette'])
    this.progRibbon = this.link(RIBBON_VS, RIBBON_FS, [...CAMERA_UNIFORMS, 'u_palette', 'u_weightFactor'])
    this.progSparkTail = this.link(SPARK_TAIL_VS, RIBBON_FS, [...CAMERA_UNIFORMS, 'u_palette'])
    this.progSparkHead = this.link(SPARK_HEAD_VS, SPRITE_FS, [...CAMERA_UNIFORMS, 'u_palette', 'u_sprite'])

    // 实例缓冲先建空的，setScene / setLook 时再灌数据
    const empty = (): WebGLBuffer => this.staticBuffer(new Float32Array(0))
    this.bufBgStatic = empty()
    this.bufBgState = empty()
    this.bufNodeStatic = empty()
    this.bufNodeState = empty()
    this.bufOverlayStatic = empty()
    this.bufOverlayState = empty()
    this.bufLinkStatic = empty()
    this.bufLinkState = empty()
    this.bufNebula = empty()

    const starAttrs: [number, number, number][] = [[1, 3, 0], [2, 2, 3], [3, 4, 5], [4, 1, 9]]
    this.vaoStarBg = this.makeVao(quad, [
      { buf: this.bufBgStatic, stride: STAR_STATIC_FLOATS, attrs: starAttrs },
      { buf: this.bufBgState, stride: STAR_STATE_FLOATS, attrs: [[5, 4, 0]] },
    ])
    this.vaoStarNode = this.makeVao(quad, [
      { buf: this.bufNodeStatic, stride: STAR_STATIC_FLOATS, attrs: starAttrs },
      { buf: this.bufNodeState, stride: STAR_STATE_FLOATS, attrs: [[5, 4, 0]] },
    ])
    this.vaoStarOverlay = this.makeVao(quad, [
      { buf: this.bufOverlayStatic, stride: STAR_STATIC_FLOATS, attrs: starAttrs },
      { buf: this.bufOverlayState, stride: STAR_STATE_FLOATS, attrs: [[5, 4, 0]] },
    ])
    this.vaoNebula = this.makeVao(quad, [
      { buf: this.bufNebula, stride: NEBULA_FLOATS, attrs: [[1, 3, 0], [2, 3, 3]] },
    ])

    const linkStatic: [number, number, number][] = [
      [1, 3, 0], [2, 2, 3], [3, 3, 5], [4, 2, 8], [5, 2, 10], [6, 3, 12], [7, 2, 15],
    ]
    const ribbonTpl = new Float32Array((RIBBON_SEGS + 1) * 4)
    for (let i = 0; i <= RIBBON_SEGS; i++) {
      const t = i / RIBBON_SEGS
      ribbonTpl.set([t, -1, t, 1], i * 4)
    }
    this.bufRibbonTpl = this.staticBuffer(ribbonTpl)
    this.vaoRibbon = this.makeVao(this.bufRibbonTpl, [
      { buf: this.bufLinkStatic, stride: LINK_STATIC_FLOATS, attrs: linkStatic },
      { buf: this.bufLinkState, stride: LINK_STATE_FLOATS, attrs: [[8, 4, 0]] },
    ])
    this.bufTailTpl = this.staticBuffer(new Float32Array([0, -1, 0, 1, 1, -1, 1, 1]))
    this.vaoSparkTail = this.makeVao(this.bufTailTpl, [
      { buf: this.bufLinkStatic, stride: LINK_STATIC_FLOATS, attrs: linkStatic },
      { buf: this.bufLinkState, stride: LINK_STATE_FLOATS, attrs: [[8, 4, 0]] },
    ])
    this.vaoSparkHead = this.makeVao(quad, [
      { buf: this.bufLinkStatic, stride: LINK_STATIC_FLOATS, attrs: linkStatic },
      { buf: this.bufLinkState, stride: LINK_STATE_FLOATS, attrs: [[8, 4, 0]] },
    ])
  }

  private upload(buf: WebGLBuffer, data: Float32Array, usage: number): void {
    const gl = this.gl
    gl.bindBuffer(gl.ARRAY_BUFFER, buf)
    gl.bufferData(gl.ARRAY_BUFFER, data, usage)
  }

  /** 静态几何：宇宙重建时调用一次 */
  setScene(scene: GalaxySceneBuffers): void {
    const gl = this.gl
    this.upload(this.bufBgStatic, scene.bgStatic, gl.STATIC_DRAW)
    this.upload(this.bufBgState, scene.bgState, gl.STATIC_DRAW)
    this.upload(this.bufNodeStatic, scene.nodeStatic, gl.STATIC_DRAW)
    this.upload(this.bufLinkStatic, scene.linkStatic, gl.STATIC_DRAW)
    this.bgCount = scene.bgCount
    this.nodeCount = scene.nodeCount
    this.linkCount = scene.linkCount
    this.overlayCount = 0
    this.nebulaCount = 0
  }

  /** 状态缓冲：交互态变化时调用一次（与帧率无关） */
  setLook(look: GalaxyLookBuffers): void {
    const gl = this.gl
    this.upload(this.bufNodeState, look.nodeState, gl.DYNAMIC_DRAW)
    this.upload(this.bufOverlayStatic, look.overlayStatic, gl.DYNAMIC_DRAW)
    this.upload(this.bufOverlayState, look.overlayState, gl.DYNAMIC_DRAW)
    this.upload(this.bufLinkState, look.linkState, gl.DYNAMIC_DRAW)
    this.upload(this.bufNebula, look.nebula, gl.DYNAMIC_DRAW)
    this.overlayCount = look.overlayCount
    this.nebulaCount = look.nebulaCount
  }

  /** 调色板（主题切换 / 强调色变化时调用）：星体、光晕、连线颜色全走 uniform */
  setPalette(p: GalaxyPaletteUniforms): void {
    const gl = this.gl
    const flat = (list: readonly GalaxyRgb[], size: number): Float32Array => {
      const out = new Float32Array(size * 3)
      for (let i = 0; i < size; i++) {
        const c = list[i] ?? list[0]
        out[i * 3] = c.r
        out[i * 3 + 1] = c.g
        out[i * 3 + 2] = c.b
      }
      return out
    }
    const palette = flat(p.palette, 9)
    const core = flat(p.core, 9)
    const spectrum = new Float32Array(STAR_SPECTRUM.length * 3)
    STAR_SPECTRUM.forEach((c, i) => {
      spectrum[i * 3] = c[0]
      spectrum[i * 3 + 1] = c[1]
      spectrum[i * 3 + 2] = c[2]
    })
    const mag = new Float32Array(GALAXY_MAG_SCALE)
    for (const prog of [this.progStar, this.progNebula, this.progRibbon, this.progSparkTail, this.progSparkHead]) {
      gl.useProgram(prog)
      gl.uniform3fv(this.loc(prog, 'u_palette'), palette)
    }
    gl.useProgram(this.progStar)
    gl.uniform3fv(this.loc(this.progStar, 'u_core'), core)
    gl.uniform3fv(this.loc(this.progStar, 'u_spectrum'), spectrum)
    gl.uniform1fv(this.loc(this.progStar, 'u_magScale'), mag)
  }

  /** 画布尺寸同步（CSS 像素进，内部按 dpr ≤ 1.5 扩成绘制缓冲） */
  resize(w: number, h: number): void {
    this.width = w
    this.height = h
    this.dpr = Math.min(window.devicePixelRatio || 1, 1.5)
    const bw = Math.max(1, Math.floor(w * this.dpr))
    const bh = Math.max(1, Math.floor(h * this.dpr))
    this.bufferWidth = bw
    this.bufferHeight = bh
    if (this.canvas.width !== bw || this.canvas.height !== bh) {
      this.canvas.width = bw
      this.canvas.height = bh
    }
    this.ensureNebulaTarget(bw, bh)
  }

  private ensureNebulaTarget(bw: number, bh: number): void {
    const gl = this.gl
    const w = Math.max(1, Math.ceil(bw / NEBULA_DOWNSCALE))
    const h = Math.max(1, Math.ceil(bh / NEBULA_DOWNSCALE))
    if (this.nebulaTex && this.nebulaFbo && this.nebulaW === w && this.nebulaH === h) return
    if (this.nebulaTex) gl.deleteTexture(this.nebulaTex)
    if (this.nebulaFbo) gl.deleteFramebuffer(this.nebulaFbo)
    const tex = gl.createTexture()
    const fbo = gl.createFramebuffer()
    // 建不出来就退回「不画星云」，别让整条渲染管线挂掉
    if (!tex || !fbo) {
      if (tex) gl.deleteTexture(tex)
      if (fbo) gl.deleteFramebuffer(fbo)
      this.nebulaTex = null
      this.nebulaFbo = null
      this.nebulaW = 0
      this.nebulaH = 0
      return
    }
    gl.bindTexture(gl.TEXTURE_2D, tex)
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, w, h, 0, gl.RGBA, gl.UNSIGNED_BYTE, null)
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR)
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR)
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE)
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE)
    gl.bindFramebuffer(gl.FRAMEBUFFER, fbo)
    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, tex, 0)
    gl.bindFramebuffer(gl.FRAMEBUFFER, null)
    this.nebulaTex = tex
    this.nebulaFbo = fbo
    this.nebulaW = w
    this.nebulaH = h
  }

  private setCamera(prog: WebGLProgram, f: GalaxyFrameUniforms, parallaxX: number, parallaxY: number): void {
    const gl = this.gl
    gl.uniform2f(this.loc(prog, 'u_res'), this.width, this.height)
    gl.uniform2f(this.loc(prog, 'u_buffer'), this.bufferWidth, this.bufferHeight)
    gl.uniform1f(this.loc(prog, 'u_dpr'), this.dpr)
    gl.uniform1f(this.loc(prog, 'u_zoom'), f.zoom)
    gl.uniform2f(this.loc(prog, 'u_cam'), f.camX, f.camY)
    gl.uniform4f(this.loc(prog, 'u_rot'), Math.cos(f.yaw), Math.sin(f.yaw), Math.cos(f.pitch), Math.sin(f.pitch))
    gl.uniform1f(this.loc(prog, 'u_time'), f.time)
    gl.uniform2f(this.loc(prog, 'u_parallax'), parallaxX, parallaxY)
  }

  render(f: GalaxyFrameUniforms): void {
    const gl = this.gl
    gl.bindFramebuffer(gl.FRAMEBUFFER, null)
    gl.viewport(0, 0, this.bufferWidth, this.bufferHeight)
    gl.disable(gl.DEPTH_TEST)
    gl.clearColor(0.004, 0.006, 0.016, 1)
    gl.clear(gl.COLOR_BUFFER_BIT)

    // 1. 银河底纹
    gl.disable(gl.BLEND)
    gl.useProgram(this.progBg)
    gl.activeTexture(gl.TEXTURE0)
    gl.bindTexture(gl.TEXTURE_2D, this.milkyTex)
    gl.uniform1i(this.loc(this.progBg, 'u_tex'), 0)
    gl.uniform2f(this.loc(this.progBg, 'u_cam'), f.camX, f.camY)
    gl.uniform1f(this.loc(this.progBg, 'u_zoom'), f.zoom)
    gl.uniform2f(this.loc(this.progBg, 'u_mouse'), f.mouseNx, f.mouseNy)
    gl.bindVertexArray(this.vaoQuad)
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4)

    // 2. 星座星云：低分辨率离屏累积，再上采样
    if (this.nebulaCount > 0 && this.nebulaFbo && this.nebulaTex) {
      gl.bindFramebuffer(gl.FRAMEBUFFER, this.nebulaFbo)
      gl.viewport(0, 0, this.nebulaW, this.nebulaH)
      gl.clearColor(0, 0, 0, 0)
      gl.clear(gl.COLOR_BUFFER_BIT)
      gl.enable(gl.BLEND)
      gl.blendFunc(gl.ONE, gl.ONE)
      gl.useProgram(this.progNebula)
      this.setCamera(this.progNebula, f, 0, 0)
      gl.bindVertexArray(this.vaoNebula)
      gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, 4, this.nebulaCount)
      gl.bindFramebuffer(gl.FRAMEBUFFER, null)
      gl.viewport(0, 0, this.bufferWidth, this.bufferHeight)
      gl.useProgram(this.progComposite)
      gl.bindTexture(gl.TEXTURE_2D, this.nebulaTex)
      gl.uniform1i(this.loc(this.progComposite, 'u_tex'), 0)
      gl.bindVertexArray(this.vaoQuad)
      gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4)
    }

    // 3. 之后全是加法光
    gl.enable(gl.BLEND)
    gl.blendFunc(gl.SRC_ALPHA, gl.ONE)

    // 4. 远景星尘（带视差）
    if (this.bgCount > 0) {
      gl.useProgram(this.progStar)
      this.setCamera(this.progStar, f, f.mouseNx * -22, f.mouseNy * -16)
      gl.uniform1f(this.loc(this.progStar, 'u_bgMode'), 1)
      gl.uniform1f(this.loc(this.progStar, 'u_bgDim'), f.bgDim)
      gl.uniform1f(this.loc(this.progStar, 'u_sizeFactor'), f.sizeFactor)
      gl.activeTexture(gl.TEXTURE0)
      gl.bindTexture(gl.TEXTURE_2D, this.spriteTex)
      gl.uniform1i(this.loc(this.progStar, 'u_sprite'), 0)
      gl.bindVertexArray(this.vaoStarBg)
      gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, 4, this.bgCount)
    }

    // 5. 星座连线
    if (this.linkCount > 0) {
      gl.useProgram(this.progRibbon)
      this.setCamera(this.progRibbon, f, 0, 0)
      gl.uniform1f(this.loc(this.progRibbon, 'u_weightFactor'), f.weightFactor)
      gl.bindVertexArray(this.vaoRibbon)
      gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, (RIBBON_SEGS + 1) * 2, this.linkCount)
    }

    // 6. 知识恒星 + 主星叠绘
    if (this.nodeCount > 0) {
      gl.useProgram(this.progStar)
      this.setCamera(this.progStar, f, 0, 0)
      gl.uniform1f(this.loc(this.progStar, 'u_bgMode'), 0)
      gl.uniform1f(this.loc(this.progStar, 'u_bgDim'), 1)
      gl.uniform1f(this.loc(this.progStar, 'u_sizeFactor'), f.sizeFactor)
      gl.bindTexture(gl.TEXTURE_2D, this.spriteTex)
      gl.uniform1i(this.loc(this.progStar, 'u_sprite'), 0)
      gl.bindVertexArray(this.vaoStarNode)
      gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, 4, this.nodeCount)
      if (this.overlayCount > 0) {
        gl.bindVertexArray(this.vaoStarOverlay)
        gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, 4, this.overlayCount)
      }
    }

    // 7. 沿轨流光：拖尾 + 流光头
    if (this.linkCount > 0) {
      gl.useProgram(this.progSparkTail)
      this.setCamera(this.progSparkTail, f, 0, 0)
      gl.bindVertexArray(this.vaoSparkTail)
      gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, 4, this.linkCount)
      gl.useProgram(this.progSparkHead)
      this.setCamera(this.progSparkHead, f, 0, 0)
      gl.bindTexture(gl.TEXTURE_2D, this.spriteTex)
      gl.uniform1i(this.loc(this.progSparkHead, 'u_sprite'), 0)
      gl.bindVertexArray(this.vaoSparkHead)
      gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, 4, this.linkCount)
    }
    gl.bindVertexArray(null)
  }

  /** 显式释放 GPU 资源（组件卸载时调用；上下文本身随画布销毁回收） */
  dispose(): void {
    const gl = this.gl
    gl.deleteTexture(this.milkyTex)
    gl.deleteTexture(this.spriteTex)
    if (this.nebulaTex) gl.deleteTexture(this.nebulaTex)
    if (this.nebulaFbo) gl.deleteFramebuffer(this.nebulaFbo)
    for (const buf of [
      this.bufBgStatic, this.bufBgState, this.bufNodeStatic, this.bufNodeState,
      this.bufOverlayStatic, this.bufOverlayState, this.bufLinkStatic, this.bufLinkState, this.bufNebula,
      this.bufQuad, this.bufRibbonTpl, this.bufTailTpl,
    ]) gl.deleteBuffer(buf)
    for (const prog of [
      this.progBg, this.progComposite, this.progStar, this.progNebula,
      this.progRibbon, this.progSparkTail, this.progSparkHead,
    ]) gl.deleteProgram(prog)
    for (const vao of [
      this.vaoQuad, this.vaoStarBg, this.vaoStarNode, this.vaoStarOverlay,
      this.vaoNebula, this.vaoRibbon, this.vaoSparkTail, this.vaoSparkHead,
    ]) gl.deleteVertexArray(vao)
  }
}
