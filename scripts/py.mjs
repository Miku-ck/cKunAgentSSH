#!/usr/bin/env node
// py.mjs — 用一个**真的** Python 解释器执行命令。
//
// 为什么需要它：`python` 在 Windows 上可能解析到应用商店的存根（AppExecutionAlias），
// 它对任何参数都 exit 0 且零输出 —— `cd backend && python -m pytest tests/ -q` 于是
// 「全绿」，后端测试实际一次都没跑。门禁假绿比没有门禁更糟。
//
// 判定口径：候选解释器必须真的执行 `-c "print(...)"` 并吐出预期输出，只看退出码会被存根骗过。
//
// 用法: node scripts/py.mjs <工作目录> <python 参数...>
// 环境变量 CKUN_PYTHON 可指定解释器（优先），如 CKUN_PYTHON=D:/Python314/python.exe
import { spawnSync } from 'node:child_process'

const [cwd, ...args] = process.argv.slice(2)
if (!cwd || !args.length) {
  console.error('用法: node scripts/py.mjs <工作目录> <python 参数...>')
  process.exit(2)
}

const PROBE = 'print(__import__("sys").version_info[0])'

function candidates() {
  const list = []
  if (process.env.CKUN_PYTHON) list.push([process.env.CKUN_PYTHON])
  list.push(['python3'], ['python'], ['py', '-3'])
  return list
}

/** 存根会 exit 0 但什么都不打印，所以必须同时校验退出码与输出。 */
function isRealPython(cmd) {
  const r = spawnSync(cmd[0], [...cmd.slice(1), '-c', PROBE], { encoding: 'utf8' })
  return !r.error && r.status === 0 && r.stdout.trim() === '3'
}

const usable = candidates().find(isRealPython)
if (!usable) {
  console.error(
    '找不到可用的 Python 3 解释器（候选：CKUN_PYTHON / python3 / python / py -3）。' +
    '拒绝用存根解释器跑门禁 —— 那会让后端检查假绿。',
  )
  process.exit(1)
}

const r = spawnSync(usable[0], [...usable.slice(1), ...args], { cwd, stdio: 'inherit' })
if (r.error) {
  console.error(`执行 ${usable.join(' ')} 失败：${r.error.message}`)
  process.exit(1)
}
process.exit(r.status ?? 1)
