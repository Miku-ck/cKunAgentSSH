'use strict'

// 防御性修复：某些 harness / 终端会话会向环境注入 ELECTRON_RUN_AS_NODE=1。
// 该变量被 electron 二进制在 C++ 层用 getenv() 判定——只要变量「存在」（无论值是否为空），
// electron 就退化为纯 Node 进程并静默退出：窗口不弹、无报错、npm run dev 立刻回到提示符。
// 这与「dev server 正常起来、但 electron 启动后马上关闭」的现象完全吻合。
//
// electron-vite 的 startElectron() 以 { stdio: 'inherit' } 拉起 electron，未显式传 env，
// 因此会继承当前进程的 process.env。这里在拉起 electron-vite 之前于 Node 层彻底删除该变量
// （与 shell 语法无关，绝对生效），electron 即可正常以 GUI 模式启动。
const _injectedRunAsNode = process.env.ELECTRON_RUN_AS_NODE
delete process.env.ELECTRON_RUN_AS_NODE
console.log(`[dev.cjs] ${new Date().toISOString()} wrapper active | ELECTRON_RUN_AS_NODE was=${JSON.stringify(_injectedRunAsNode)} now=${JSON.stringify(process.env.ELECTRON_RUN_AS_NODE)}`)

const { spawn, execFileSync } = require('node:child_process')
const path = require('node:path')
const { StringDecoder } = require('node:string_decoder')

// Windows 控制台默认 CP936：本应用（Node 主进程与 Python 后端）按 UTF-8 输出中文，
// 终端按 GBK 解码就得到 "鏈壘鍒..." 这种乱码。启动前切到 UTF-8 代码页；
// 管道/CI 里没有真实控制台时 chcp 会失败，直接忽略——日志仍以 UTF-8 落盘。
if (process.platform === 'win32') {
  try {
    execFileSync('cmd.exe', ['/c', 'chcp 65001 >nul'], { stdio: 'ignore' })
  } catch { /* 无控制台可切换（CI/重定向）：日志仍写文件，仅终端显示可能乱码 */ }
}

// Chromium 在本机 GPU 初始化阶段固定打印这两行：app 已通过 main.ts 的
// --disable-gpu/--use-gl=disabled 走 CPU 渲染，它们是启动噪音而非故障。
// 只过滤这两条精确文本，其他 stderr（含真正的 Python/主进程错误）原样透传。
const GPU_STARTUP_NOISE = [
  'Failed to create GLES3 context, fallback to GLES2.',
  'ContextResult::kFatalFailure: Failed to create shared context for virtualization.',
]

function relayFilteredStderr(child) {
  const decoder = new StringDecoder('utf8')
  let buf = ''
  child.stderr.on('data', (chunk) => {
    buf += decoder.write(chunk)
    let nl
    while ((nl = buf.indexOf('\n')) !== -1) {
      const line = buf.slice(0, nl + 1)
      buf = buf.slice(nl + 1)
      if (!GPU_STARTUP_NOISE.some((noise) => line.includes(noise))) process.stderr.write(line)
    }
  })
  child.stderr.on('end', () => {
    const rest = buf + decoder.end()
    if (rest && !GPU_STARTUP_NOISE.some((noise) => rest.includes(noise))) process.stderr.write(rest)
  })
}

// electron-vite 的 bin 入口（其 package.json 的 exports 未暴露子路径，故直接拼绝对路径）
const bin = path.resolve(__dirname, '..', 'node_modules', 'electron-vite', 'bin', 'electron-vite.js')

// stdout 保持继承（不干扰 Vite 的 TTY/颜色行为），仅接管 stderr 做精确噪音过滤。
const child = spawn(process.execPath, [bin, ...process.argv.slice(2)], {
  stdio: ['inherit', 'inherit', 'pipe'],
})
relayFilteredStderr(child)
child.on('close', (code) => process.exit(code ?? 0))
child.on('error', (err) => {
  console.error('[dev] 无法启动 electron-vite:', err)
  process.exit(1)
})
