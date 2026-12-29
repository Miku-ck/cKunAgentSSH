/**
 * SFTP 下载落点与冲突检查目标路径 —— 纯函数辅助。
 *
 * 口径：
 * - 拖拽下载 / 「下载到本地当前目录」：直接落 targetDir（未给则回退本地栏 localCwd），不弹窗；
 * - 「下载到…」（chooseDir=true）：弹系统目录选择器让用户自选文件夹；取消则整批中止（dir=null），
 *   冲突检查与最终下载都必须用选中的同一个目录，不能一边查 localCwd 一边下到别处。
 */

export interface TransferPayload {
  side: 'local' | 'remote'
  paths: string[]
  /** 复制粘贴的目标目录，或已确定的下载目标目录 */
  targetDir?: string
  /** 同侧复制（非跨栏上传/下载） */
  copy?: boolean
  /** 下载时先弹系统目录选择器（仅对远端非复制下载生效） */
  chooseDir?: boolean
}

export interface DownloadDirResolution {
  /** 目标目录；null 表示用户取消了目录选择，调用方必须中止本批 */
  dir: string | null
  /** 本次是否由用户显式在对话框中选定目录（用于同步左侧本地栏导航与落点提示） */
  explicit: boolean
}

export async function resolveDownloadDir(opts: {
  isDownload: boolean
  chooseDir?: boolean
  targetDir?: string
  localCwd: string
  pickDir: (defaultPath: string) => Promise<string | null>
}): Promise<DownloadDirResolution> {
  if (!opts.isDownload) return { dir: opts.targetDir || opts.localCwd, explicit: false }
  if (!opts.chooseDir) {
    return { dir: opts.targetDir || opts.localCwd, explicit: false }
  }
  const picked = await opts.pickDir(opts.localCwd)
  if (!picked) return { dir: null, explicit: true }
  return { dir: picked, explicit: true }
}

/** 冲突检查的目标是否在本地侧：本地上传/远端同侧复制 → false，本侧复制/远端下载 → true。 */
export function isLocalTarget(side: 'local' | 'remote', copy?: boolean): boolean {
  return (side === 'local') === Boolean(copy)
}

export async function resolveConflictTargetPath(opts: {
  name: string
  side: 'local' | 'remote'
  copy?: boolean
  targetDir?: string
  joinLocal: (name: string, dir?: string) => Promise<string>
  joinRemote: (name: string, dir?: string) => string
}): Promise<string> {
  if (isLocalTarget(opts.side, opts.copy)) {
    return opts.joinLocal(opts.name, opts.targetDir)
  }
  return opts.joinRemote(opts.name, opts.targetDir)
}
