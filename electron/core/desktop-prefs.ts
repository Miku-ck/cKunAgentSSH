/**
 * desktop-prefs.ts — 桌面偏好（开机自启 / 关窗隐藏到托盘 / 桌面通知）的持久化与生效动作。
 *
 * 字段契约与合法值判定来自 shared/desktop-prefs.ts（渲染进程用同一份），这里只管
 * "读盘 → 应用 → 落盘"。三条约束：
 * 1. 内存里始终留一份已生效值：主窗口 close 事件要同步判定是否隐藏，来不及 await 读盘。
 * 2. 写盘走串行队列：SSHStore 的教训是"读全量→改→写全量"并发会丢更新。
 * 3. 关窗隐藏必须伴随可用托盘：没有托盘图标还把窗口隐藏，应用既关不掉也唤不回。
 */
import { app, BrowserWindow, Menu, Notification, Tray, nativeImage } from 'electron'
import { existsSync } from 'fs'
import { mkdir, readFile, rename, unlink, writeFile } from 'fs/promises'
import { dirname, join } from 'path'
import {
  DEFAULT_DESKTOP_PREFS,
  normalizeDesktopPrefs,
  prefsPatchOrNull,
  type DesktopPrefs,
} from '../../shared/desktop-prefs'

let prefs: DesktopPrefs = { ...DEFAULT_DESKTOP_PREFS }
let tray: Tray | null = null
let quitting = false
let resolveWindow: (() => BrowserWindow | null) | null = null

/**
 * Windows 通知归属身份（AppUserModelID）。必须与 electron-builder.yml 的 appId 同值
 * —— 打包版那个值由 electron-builder 写进快捷方式，dev 版只能在这里设；两处漂开
 * 后系统会把通知归到无人认领的身份、Toast 直接被丢弃。漂移由 app-user-model-id.test.ts 拦。
 */
export const APP_USER_MODEL_ID = 'com.ckun.agent-ssh'

function storePath(): string {
  return join(app.getPath('userData'), 'desktop-prefs.json')
}

/**
 * 托盘图标：优先 32×32 派生图 icon-tray.png（随仓库提交的缩小版资产，非构建期生成），
 * 缺失/不可解码时回退 1024 整图 —— 1024 直接进托盘会被系统缩到 16~24px 而发糊。
 * dev 与打包后的 app 根目录都有 resources/（buildResources 未被 files 白名单排除）。
 */
function trayIconCandidates(): string[] {
  const appRoot = app.getAppPath()
  return [
    join(appRoot, 'resources', 'icon-tray.png'),
    join(appRoot, 'resources', 'icon.png'),
  ]
}

/** 首个可用图标路径（存在且能解码）；全部不可用返回 null，调用方按"无托盘"处理 */
function availableTrayIconPath(): string | null {
  for (const p of trayIconCandidates()) {
    if (existsSync(p) && !nativeImage.createFromPath(p).isEmpty()) return p
  }
  return null
}

/**
 * 组装托盘 nativeImage：小尺寸源（≤64px）拆成 16@1x + 32@2x 两个表示位，
 * 100%/200% DPI 点对点、中间档由系统插值；回退的大整图原样交出 —— 对大图做
 * addRepresentation 等于把整张 1024 PNG 驻留托盘内存，得不偿失。
 */
function buildTrayImage(srcPath: string): Electron.NativeImage {
  const src = nativeImage.createFromPath(srcPath)
  if (src.isEmpty() || src.getSize().width > 64) return src
  const img = nativeImage.createEmpty()
  img.addRepresentation({
    scaleFactor: 1,
    width: 16,
    height: 16,
    buffer: src.resize({ width: 16, height: 16 }).toPNG(),
  })
  img.addRepresentation({ scaleFactor: 2, width: 16, height: 16, buffer: src.toPNG() })
  return img
}

/** 关窗时是否应该隐藏而不是退出（无托盘则绝不隐藏，否则窗口唤不回来） */
export function shouldHideOnClose(): boolean {
  return prefs.minimizeToTray && !quitting && tray !== null
}

/** main.ts 的 before-quit 调用：让收尾期间的 close 事件不再走隐藏分支 */
export function markQuitting(): void {
  quitting = true
  destroyTray()
}

export function getDesktopPrefs(): DesktopPrefs {
  return { ...prefs }
}

async function readFromDisk(): Promise<DesktopPrefs> {
  const path = storePath()
  if (!existsSync(path)) return { ...DEFAULT_DESKTOP_PREFS }
  let raw: string
  try {
    raw = await readFile(path, 'utf-8')
  } catch (e) {
    // 读失败不能按"空偏好"继续：随后的写入会把用户三项设置抹平（与 SSHStore E-2 同一形状）
    throw new Error(`读取桌面偏好失败（文件可能被占用）：${e instanceof Error ? e.message : String(e)}`)
  }
  try {
    return normalizeDesktopPrefs(JSON.parse(raw))
  } catch (e) {
    // 损坏才降级：坏文件本就读不出可用值，保留现场交给用户判断
    console.error('[DesktopPrefs] 偏好文件损坏，按默认值处理:', e)
    return { ...DEFAULT_DESKTOP_PREFS }
  }
}

async function writeToDisk(next: DesktopPrefs): Promise<void> {
  const path = storePath()
  await mkdir(dirname(path), { recursive: true })
  const tmp = `${path}.tmp`
  await writeFile(tmp, JSON.stringify(next, null, 2), 'utf-8')
  try {
    await rename(tmp, path)
  } catch (e) {
    // Windows 上杀软/索引短暂占用目标文件时 rename 会 EPERM：等一次再试，仍失败退回直写
    const code = (e as { code?: string })?.code
    if (code !== 'EPERM' && code !== 'EACCES' && code !== 'EBUSY') throw e
    await new Promise(r => setTimeout(r, 200))
    try {
      await rename(tmp, path)
    } catch {
      await writeFile(path, JSON.stringify(next, null, 2), 'utf-8')
      // rename 已失败、目标改为直写：tmp 留在这里就是永不回收的残留，清掉
      try { await unlink(tmp) } catch { /* 清理失败只是留一个 tmp */ }
    }
  }
}

let writeQueue: Promise<unknown> = Promise.resolve()
function enqueue<T>(op: () => Promise<T>): Promise<T> {
  const run = writeQueue.then(op, op)
  writeQueue = run.then(() => undefined, () => undefined)
  return run
}

/** 登录项：Linux 上 setLoginItemSettings 是空操作，开着等于骗人，所以直接拒绝 */
function applyAutoLaunch(enabled: boolean): void {
  if (process.platform === 'linux') {
    throw new Error('当前平台不支持开机自启，请在系统设置里添加启动项')
  }
  app.setLoginItemSettings({ openAtLogin: enabled })
}

function showMainWindow(): void {
  const win = resolveWindow?.() ?? null
  if (!win || win.isDestroyed()) return
  if (win.isMinimized()) win.restore()
  win.show()
  win.focus()
}

function ensureTray(): void {
  if (tray) return
  // 调用方都已预检图标，这里再守一道：图标缺失宁可让设置动作抛错回滚，
  // 也不能拿空图建托盘（菜单/唤起全废还占着一个系统托盘坑位）
  const srcPath = availableTrayIconPath()
  if (!srcPath) throw new Error('托盘图标资源缺失（resources/icon-tray.png 与 icon.png 均不可用）')
  tray = new Tray(buildTrayImage(srcPath))
  tray.setToolTip('cKunAgentSSH')
  tray.setContextMenu(Menu.buildFromTemplate([
    { label: '显示主窗口', click: showMainWindow },
    { type: 'separator' },
    { label: '退出', click: () => { quitting = true; app.quit() } },
  ]))
  // Windows 上双击唤起、macOS 上单击唤起，两边都挂才不留"点了没反应"的死角
  tray.on('click', showMainWindow)
  tray.on('double-click', showMainWindow)
}

function destroyTray(): void {
  if (!tray) return
  tray.destroy()
  tray = null
}

/**
 * 启动时回填：读盘 + 应用自启状态 + 需要时建托盘。
 * 任何一步失败都不该让应用起不来，所以整段容错；托盘缺图标时关掉该项而不是静默半生效。
 */
export async function initDesktopPrefs(
  getWindow: () => BrowserWindow | null,
): Promise<DesktopPrefs> {
  resolveWindow = getWindow
  // Windows 上通知按 AppUserModelID 归属；打包版由 electron-builder 从 appId 写进快捷方式，
  // dev（electron-vite dev 直跑 electron.exe）没有这一步，不设则通知被系统静默丢弃。
  if (process.platform === 'win32') {
    try {
      app.setAppUserModelId(APP_USER_MODEL_ID)
    } catch (e) {
      console.warn('[DesktopPrefs] setAppUserModelId 失败:', e)
    }
  }
  try {
    prefs = await readFromDisk()
  } catch (e) {
    console.error('[DesktopPrefs] 加载失败，使用默认值:', e)
    prefs = { ...DEFAULT_DESKTOP_PREFS }
  }
  if (prefs.autoLaunch && process.platform === 'linux') {
    // applyAutoLaunch 在 Linux 必然抛错（见该函数），启动回填因此跳过它 —— 但跳过不
    // 等于这一项还能用。落盘值与本平台能力不一致时按下面托盘那条同一口径关掉并写回，
    // 否则设置页显示"开机自启 已开"而系统里什么都没有（库文件/换机器带来的陈旧值）。
    await disablePref('autoLaunch', '[DesktopPrefs] 当前平台不支持开机自启，已关闭该项')
  } else if (prefs.autoLaunch) {
    try {
      applyAutoLaunch(true)
    } catch (e) {
      console.error('[DesktopPrefs] 开机自启回填失败:', e)
    }
  }
  if (prefs.minimizeToTray) {
    if (!availableTrayIconPath()) {
      // 落盘值与内存值不一致会永久迷惑：这里把该项关掉并写回，UI 也就显示关
      await disablePref('minimizeToTray', '[DesktopPrefs] 托盘图标缺失，已关闭"关窗隐藏到托盘"')
    } else {
      try {
        ensureTray()
      } catch (e) {
        // 图标在、Tray 仍然起不来：Linux 缺 appindicator 宿主时 `new Tray()` 直接抛。
        // 本函数 docstring 承诺"任何一步失败都不该让应用起不来"，而这一条曾是唯一
        // 没被容错的一步 —— 它会让你在注册 IPC 之前就崩掉。同样关掉该项写回：
        // shouldHideOnClose 还要求 tray !== null，所以不会留下"窗口被藏起来唤不回"。
        await disablePref(
          'minimizeToTray',
          `[DesktopPrefs] 创建托盘失败，已关闭"关窗隐藏到托盘": ${String(e)}`,
        )
      }
    }
  }
  return getDesktopPrefs()
}

/** 落盘值与本机能力不一致时：改内存 → 写回磁盘 → 留一行警告（三处共用同一段处理） */
async function disablePref(
  key: 'autoLaunch' | 'minimizeToTray',
  message: string,
): Promise<void> {
  console.warn(message)
  prefs = { ...prefs, [key]: false }
  await writeToDisk(prefs).catch(() => undefined)
}

/**
 * 渲染进程 patch → 生效动作 → 落盘。
 *
 * 动作失败抛错、由 IPC reject 提示用户，且**值不落盘**——内存里的 prefs 也不动，
 * 所以下一步失败时必须把上一步已经改到系统里的退回去：patch 同时带两项、
 * 第一步（开机自启）成功而第二步（托盘）抛错时，不回滚就会留下"系统里有启动项而
 * 应用自己不知道"的分叉，用户下次看到的是关着的开关，取消也关不掉那个启动项。
 */
export async function setDesktopPrefs(raw: unknown): Promise<DesktopPrefs> {
  const patch = prefsPatchOrNull(raw)
  if (!patch) throw new Error('没有可更新的桌面偏好字段')
  const next = { ...prefs, ...patch }
  if (next.minimizeToTray && !availableTrayIconPath()) {
    throw new Error('托盘图标资源缺失（resources/icon-tray.png / icon.png），无法开启"关窗隐藏到托盘"')
  }
  const message = (e: unknown) => (e instanceof Error ? e.message : String(e))
  let autoLaunchApplied: boolean | null = null
  if ('autoLaunch' in patch && patch.autoLaunch !== prefs.autoLaunch) {
    try {
      applyAutoLaunch(next.autoLaunch)
    } catch (e) {
      throw new Error(`开机自启设置失败：${message(e)}`)
    }
    autoLaunchApplied = next.autoLaunch
  }
  if ('minimizeToTray' in patch && patch.minimizeToTray !== prefs.minimizeToTray) {
    try {
      if (next.minimizeToTray) ensureTray()
      else destroyTray()
    } catch (e) {
      if (autoLaunchApplied !== null) {
        try {
          applyAutoLaunch(prefs.autoLaunch)
        } catch (rollbackError) {
          console.error('[DesktopPrefs] 回滚开机自启失败，系统状态可能与设置页不一致:', rollbackError)
        }
      }
      throw new Error(`"关窗隐藏到托盘"设置失败：${message(e)}`)
    }
  }
  prefs = next
  await enqueue(() => writeToDisk(prefs))
  return getDesktopPrefs()
}

/**
 * 桌面通知：三重闸门 —— 用户开关、窗口是否正在被看、系统是否支持。
 * 聚焦时不弹是给"通知疲劳"留的余地：用户在窗口里，toast 已经看得见，再来一条系统横幅就是噪音。
 */
export function notifyDesktop(title: string, body: string): boolean {
  if (!prefs.desktopNotifications) return false
  const win = resolveWindow?.() ?? null
  if (win && !win.isDestroyed() && win.isFocused() && win.isVisible()) return false
  if (!Notification.isSupported()) return false
  const n = new Notification({
    title: String(title).slice(0, 120),
    body: String(body).slice(0, 240),
  })
  n.on('click', showMainWindow)
  n.show()
  return true
}
